"""Runs one narrator reply at a time per story.

The reply runs in its own task, so closing or reloading the page doesn't lose it.
"""
import asyncio
import logging
from contextlib import aclosing
from typing import Awaitable, Callable

from . import calls, chance, matter, offers, party, referee, speech
from .ahead import Ahead
from .aside import GO_ON, NOTE, REMINDER, SPOKE, finished, in_english, repeated, stepped_out, without_echo
from .cards import CardMaker
from .game import Game, tell
from .llm import ChatRequest, LLMClient, LLMError
from .plan import THREADS, Thread
from .prompts import SetupTooLong, build_prompt
from .roles import THINKING_ALLOWANCE, Roles, waiting
from .settings import Values
from .store import Invalid, NotFound, Store
from .systems import built
from .thinkfilter import ThinkFilter
from .world import Situation, World, change, new_id, keep_edited, take_to_heart, world_of

log = logging.getLogger("storyteller")

# Tokens kept free for the dice result added to the last message.
RESULT_ROOM = 200
ROUND_ROOM = 900  # a whole round of a fight, under 5e
WORTH_READING = 3000  # a shorter prompt is read in a third of a second anyway


class Busy(Exception):
    pass


class Generation:
    def __init__(self) -> None:
        self.events: asyncio.Queue[dict | None] = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self.stopping = False
        self.cards: list[dict] = []  # sent to the narrator for this reply
        self.first = 0  # id of the first turn it was shown
        self.estimated = 0  # tokens of its prompt, as the app counts them
        self.context: dict = {}  # how its context was shared out, for the meter


def counted_tokens(estimated: int, real: int | None, request: ChatRequest) -> list[int] | None:
    """[estimated, real] of one prompt, for prompts.measured. Small ones say little."""
    if not real or estimated < 1500:
        return None
    room = request.options.get("num_ctx") or 0
    if room and real > room - request.max_tokens:  # Ollama may have cut it, and then the count says nothing
        real = max(real, estimated)
    return [estimated, real]


def as_counted(context: dict, real: int | None) -> dict:
    """The shares, so that together they are what the model itself counted."""
    total = sum(context["parts"].values())
    if not real or not total or real < total / 3:  # some versions tell only what they read anew
        return context
    return {**context, "parts": {k: round(n * real / total) for k, n in context["parts"].items()}, "counted": True}


def matter_ready(world: World, event) -> bool:
    """What has consequences is told only once it is settled what is behind it. Small things need nothing."""
    return event.size == "small" or event.ready or not matter.in_use(world)


class Generator:
    def __init__(self, store: Store, client: LLMClient, roles: Roles, game: Game, cards: CardMaker):
        self.store = store
        self.client = client
        self.roles = roles
        self.game = game
        self.cards = cards
        self.ahead = cards.ahead = Ahead(store, roles)
        cards.on_done = self.read_again
        self._ready: asyncio.Task | None = None  # loads the story model again after a picture
        self._running: dict[str, Generation] = {}
        # Set by the image queue: makes a running image give the graphics card back to the story.
        self.before_reply: Callable[[], Awaitable[None]] | None = None
        self.after_reply: Callable[[str], None] | None = None
        self.before_start: Callable[[str], Awaitable] | None = None  # ends a question about the rules: the story comes first
        self.sizing = lambda: False  # is fit.py loading a model with one size after another?
        self.idle = asyncio.Event()
        self.idle.set()

    @property
    def running(self) -> bool:
        return bool(self._running)

    def is_running(self, story_id: str) -> bool:
        return story_id in self._running

    def _finish(self, story_id: str) -> bool:
        found = self._running.pop(story_id, None) is not None
        if not self._running:
            self.idle.set()
        return found

    def require_idle(self, story_id: str) -> None:
        if self.is_running(story_id):
            raise Busy("The narrator is still writing. Press Stop first.")

    async def start(self, story_id: str, action: str, text: str, uses: list[dict] | None = None, lines: list[dict] | None = None, reply_to: dict | None = None) -> Generation:
        self.require_idle(story_id)
        if self.sizing():
            raise Busy("The app is just finding the best context size for a model. Wait until it is done, or stop it in the settings.")
        generation = Generation()
        self._running[story_id] = generation  # reserved before the first await
        self.idle.clear()
        try:
            story = self.store.get_story(story_id)
            now_known = story["state"]
            if self.before_start:
                await self.before_start(story_id)
            await self.cards.pause(story_id)
            # Checked before saving anything, so a failed start leaves the player's text in the input box.
            model, profile = await self.roles.pick("narrator", story_id)
            think = profile.think and "thinking" in model.capabilities
            reply_limit = profile.max_tokens + (THINKING_ALLOWANCE if think else 0)

            values = self.roles.values(story_id)
            turns, target, addressed = story["turns"], None, None
            if action == "retry":
                if not turns or turns[-1]["kind"] == "opening":
                    raise Invalid("There is no reply to retry yet.")
                if turns[-1]["kind"] == "narrator":
                    target = turns[-1]
                    turns = turns[:-1]
                    story["state"] = keep_edited(now_known, self.store.state_before(story_id, target["seq"]))
                else:  # there was no reply, so nothing is settled yet: what was picked in the actions window counts again
                    uses = uses or (turns[-1]["versions"][turns[-1]["active_version"]]["meta"] or {}).get("uses")
            elif action != "continue":
                world = World(**now_known)
                if uses and not text:
                    shown = referee.view(world, story["player"]["name"])
                    text = referee.describe_uses(shown, uses, referee.everyone(world, story["player"]["name"], []))
                if lines and (addressed := speech.addressed(lines, world)):
                    text = "\n".join(speech.row(x) for x in addressed)
                turns = [*turns, {"kind": action, "text": text, "lines": addressed}]
                if reply_to:  # saved with the player's turn, so undoing that takes it back
                    story["state"] = offers.answer(story["state"], reply_to["quest"], reply_to["yes"])
            if (now := world_of(story)).dead:
                raise Invalid(f"Your character is dead. Undo the last turn, or {'bring them back' if now.rules_mode == 'none' else 'give them hit points'} on the character card.")
            story["turns"] = turns
            story["memories"] = self.store.memories(story_id)
            if turns and turns[-1]["kind"] in ("do", "say", "story"):
                story["near"], story["fits"] = await self.cards.memory.near(story, turns[-1]["text"], turns[-1]["kind"])
            prompt = build_prompt(story, values, turns, profile.num_ctx, reply_limit + self._room(story, values), model.name)

            if target:
                self.store.rewind(story_id, before_seq=target["seq"])
            elif action not in ("retry", "continue"):
                self.store.add_turn(story_id, action, text, meta={k: v for k, v in (("lines", addressed), ("uses", uses)) if v} or None, state=story["state"] if reply_to else None)
        except BaseException:
            self._finish(story_id)
            raise
        generation.cards, generation.first, generation.estimated = prompt.cards, prompt.first, prompt.estimated_tokens
        generation.context = {"parts": {k: round(n * prompt.ratio) for k, n in prompt.parts.items()}, "size": profile.num_ctx, "reply": reply_limit, "left_out": prompt.turns_dropped}
        generation.events.put_nowait(
            {
                "type": "start",
                "context": {
                    "estimated_tokens": prompt.estimated_tokens,
                    "turns_included": prompt.turns_included,
                    "turns_dropped": prompt.turns_dropped,
                },
            }
        )
        request = ChatRequest(
            model.name, prompt.messages, reply_limit, profile.options(), think, profile.keep_alive
        )
        generation.task = asyncio.create_task(
            self._run(story, values, generation, request, target, uses)
        )
        return generation

    async def _run(
        self, story: dict, values: Values, generation: Generation, request: ChatRequest, target: dict | None, uses: list[dict] | None = None,
    ) -> None:
        story_id = story["id"]
        emit = generation.events.put_nowait
        text, stats, error, stopped, recorded = "", {}, None, False, False
        world, roll, note, changes = world_of(story), None, "", []
        world.fix = []  # the prompt has it by now
        keep = values["interface.keep_prompts"]
        sent = calls.Calls(self.store, story_id, None if keep == "all" else int(keep)) if keep != "none" else None
        calls.current.set(sent)  # everything this reply starts, even after it is done, is written down there
        asked, held = "", False  # who may ask for help with this reply; could someone, but the moment was wrong?
        aside = False  # did the narrator talk to the player instead of telling the story?
        first_person = values["writing.person"] == "first"
        before = next((t["text"] for t in reversed(story["turns"]) if t["kind"] == "narrator"), "")
        minds: dict = {}  # party members who take the player's deed badly
        chanced = None  # what happens by chance with this reply
        calm = False  # did the referee find that the fight is over?
        last = story["turns"][-1] if story["turns"] else None
        action = last if last and last["kind"] in ("do", "say", "story") else None
        try:
            try:
                if self.before_reply:
                    await self.before_reply()
                if self.cards.unready(story):
                    emit({"type": "stage", "stage": "working_out"})
                    await self.cards.make_ready(story_id, world)
                    story["state"] = world.model_dump()
                    try:
                        request.messages[:] = build_prompt(story, values, story["turns"], generation.context["size"], generation.context["reply"] + self._room(story, values), request.model).messages
                    except SetupTooLong:
                        pass  # better a reply that doesn't know them than none
                waiting.set(True)  # not before: the facts of a new story are the helper's work, and go on by themselves
                fighting = world.fight_round
                minds = await self._weigh(story, world, values, action, target, emit, uses)
                hearts = [] if minds is None else take_to_heart(world, minds)
                minds = minds or {}
                roll, note, changes = await self._settle(story, world, values, action, target, emit, uses, minds)
                changes = hearts + changes
                calm = bool(fighting) and not roll and not world.fight_round
                if roll:
                    request.messages[-1]["content"] += "\n\n" + tell(roll, story["player"]["name"])
                    if action and (action["kind"] == "say" or speech.QUOTE.search(action["text"])):
                        request.messages[-1]["content"] += "\n[What the player says is said and heard first, word for word as they wrote it, and whoever it is meant for answers it. Then comes what the dice decided.]"
                if (event := world.random_event) and event.what and matter_ready(world, event) and not (world.fight_round or world.fight or world.dead) and not (action and action["kind"] == "story"):
                    if values["world.random_events"]:
                        chanced = event
                        request.messages[-1]["content"] += "\n\n" + chance.note(event, story["player"]["name"])
                    else:
                        world.random_event = None
                if roll or chanced:
                    pass
                elif not fighting and not minds and values["world.update"] and not (action and action["kind"] == "story"):
                    asked, held = await self._may_ask(story, world, values, target)
                    if asked:
                        request.messages[-1]["content"] += "\n\n" + offers.hint(world, asked, story["player"]["name"])
                if told := party.tell_minds(world, minds):
                    request.messages[-1]["content"] += "\n\n" + told
                emit({"type": "stage", "stage": "writing"})
                for attempt in (1, 2):
                    checked = attempt == 2  # the first time, a reply that goes wrong needn't be written to its end
                    async with aclosing(self._stream(request, emit)) as stream:
                        async for text, stats in stream:
                            if not checked and len(text) > 400:
                                checked = True
                                if stepped_out(text, first_person) or repeated(text, before):
                                    break
                    aside = stepped_out(text, first_person)
                    again = not aside and repeated(text, before)
                    if not (aside or again) or attempt == 2:
                        break
                    text = ""
                    emit({"type": "reset"})
                    request.messages[-1]["content"] += "\n\n" + (GO_ON if again else REMINDER)
            except asyncio.CancelledError:
                stopped = True
            except LLMError as exc:
                error = exc
            except Exception as exc:  # a bug or odd reply must not leave the page waiting
                log.exception("Generation failed")
                error = LLMError(f"Something went wrong while writing: {exc}")
            waiting.set(False)
            text = text.strip()
            whole = in_english(text, "".join(m["content"] for m in request.messages))
            if action and not aside and (action["kind"] == "say" or SPOKE.search(action["text"])):
                whole = without_echo(whole, action["text"], " ".join([story["player"]["name"], *(p.name for p in world.characters.values())]), story["player"]["name"])
            if not stopped and not error and stats.get("finish") == "length":
                whole = finished(whole)
            if whole != text:
                text = whole
                emit({"type": "reset"})
                emit({"type": "token", "text": text})
            self.cards.finish(story_id, world)
            if text and not aside:
                matter.hear(world, "\n".join([*(t["text"] for t in story["turns"][:2] if t["kind"] == "opening"), text]))
            happened = None
            if text and chanced and not aside:
                before = [t["text"] for t in story["turns"] if t["kind"] in ("narrator", "opening") and not (target and t.get("seq") == target["seq"])][-1:]
                names = [n for group in (world.characters, world.locations, world.factions) for n in (x.name for x in group.values())]
                if chance.was_told(chanced, text, " ".join([*before, action["text"] if action else "", story["player"]["name"], *names])):
                    happened, world.random_event = chanced.model_dump(include={"id", "kind", "name", "size", "what"}), None
                    changes = [*changes, change(f"Random event: {chanced.name}")]
                    if chanced.kind == "world" and chanced.id not in world.happened:
                        world.happened.append(chanced.id)
                    if chanced.matter:
                        matter.add_thread(world, Situation(id=new_id(), kind="event", name=chanced.name, matter=chanced.matter, truth=chanced.truth, at=sum(t["kind"] == "narrator" for t in story["turns"])))
                    elif chanced.size != "small" and world.plan and len(world.plan.open) < THREADS:
                        world.plan.threads.append(Thread(setup=chanced.what))
                else:
                    world.random_event = chanced.model_copy(update={"tries": chanced.tries + 1}) if chanced.tries + 1 < chance.TRIES else None
            if text:
                cut = stopped or error is not None
                saved = {
                    "model": request.model, "stopped": cut, "state": world.model_dump(),
                    "meta": {k: v for k, v in (("roll", roll), ("note", " ".join(x for x in (note, aside and NOTE) if x)), ("changes", changes), ("calm", calm), ("random", happened), ("asked", asked), ("held", held), ("aside", aside), ("minds", minds), ("cards", generation.cards), ("first", generation.first)) if v},
                }
                saved["meta"]["context"] = as_counted(generation.context, stats.get("prompt_tokens"))
                if counted := counted_tokens(generation.estimated, stats.get("prompt_tokens"), request):
                    saved["meta"]["tokens"] = counted
                if target:
                    self.store.add_version(story_id, target["id"], text, **saved)
                    entry = (target["id"], len(target["versions"]))
                else:
                    entry = (self.store.add_turn(story_id, "narrator", text, **saved), 0)
                if sent:
                    sent.belongs_to(*entry)
                unstopped = True
                if not cut and not aside and values["world.update"] and self.roles.two_models(story_id):
                    emit({"type": "stage", "stage": "recording"})
                    try:
                        if ways := await self.ahead.ways_first(story_id):
                            saved["meta"]["ways"] = ways
                            emit({"type": "ways", "ways": ways})  # the page needn't wait for the records
                    except asyncio.CancelledError:
                        unstopped = False  # as when the player stops the bookkeeping
                if not cut and values["world.update"] and unstopped:
                    if not aside:
                        emit({"type": "stage", "stage": "recording"})
                        recorded = await self._record(story, world, values, text, action, roll, saved["meta"], entry[0])
                    elif action and action["kind"] == "story":  # the reply isn't story, but what the player told is
                        emit({"type": "stage", "stage": "recording"})
                        await self._record(story, world, values, "", action, roll, saved["meta"], entry[0])
                if target:
                    self.store.carry_own(story_id, target["active_version"])
            else:
                self.store.rewind(story_id)
                if not stopped and not error:
                    error = LLMError(
                        "The model returned no story text. Press Retry, or turn off thinking or pick "
                        "another model in the settings."
                    )
        except Exception as exc:
            log.exception("Saving the reply failed")
            error = LLMError(f"The reply could not be saved: {exc}")
        finally:
            self._finish(story_id)
            self._work_ahead(story_id, recorded and not error, bool(text) and not stopped and not error)
            self.resume_cards(story_id)
            if self.after_reply and not error:
                self.after_reply(story_id)
            if error:
                emit({"type": "error", "code": error.code, "message": str(error)})
            else:
                emit({"type": "done", "stopped": stopped, "stats": stats})
            emit(None)

    async def _may_ask(self, story, world: World, values: Values, target) -> tuple[str, bool]:
        """(who may ask the player for help with this reply, whether the moment was wrong). A retry keeps what was found."""
        meta = (target["versions"][target["active_version"]]["meta"] or {}) if target else {}
        if isinstance(meta.get("asked"), str) or meta.get("held"):
            return meta.get("asked") or "", bool(meta.get("held"))
        if not (people := offers.may_ask(world, story["turns"], values["world.offers"])):
            return "", False
        if self.ahead.no_moment(story["id"], story["turns"]):
            return "", True
        if matter.in_use(world):  # nobody asks for something before it is settled what it is and why
            people = [p for p in people if world.coming and p.name == world.coming.giver]
            if not people:
                return "", False
        who = await offers.right_moment(self.game.roles, story, world, people)
        return who, not who

    async def _weigh(self, story, world: World, values: Values, action, target, emit, uses) -> dict | None:
        """What party members think of the player's newest deed or order; None when nobody was asked. A retry keeps their mind."""
        if target:
            return (target["versions"][target["active_version"]]["meta"] or {}).get("minds") or {}
        if not action or uses or not values["party.conscience"] or not party.members(world, here=True):
            return None
        emit({"type": "stage", "stage": "judging"})
        return await party.weigh(self.game.roles, story, world, action["kind"], action["text"])

    async def _settle(self, story, world: World, values: Values, action, target, emit, uses=None, minds=None) -> tuple[dict | None, str, list[dict]]:
        """Dice first. A retry tells the same result again, so retrying can't be used to reroll."""
        note, changes = "", []
        if world.rules_mode == "none":
            return None, "", []
        meta = (target["versions"][target["active_version"]]["meta"] or {}) if target else {}
        roll, fighting = meta.get("roll"), world.fight_round
        # After a switch to other rules the old roll doesn't fit any more, so the action is judged again.
        if target and not (roll and (roll["kind"] == "turn") != built(world)):
            if roll:
                world.pending_roll = None  # it was used for this very turn
            if meta.get("calm"):
                world.fight_round = 0
        elif action:
            emit({"type": "stage", "stage": "judging"})
            roll, note = await self.game.decide(story, world, values, action["kind"], action["text"], uses, minds)
        else:
            roll = None
        if roll:
            changes = self.game.apply_roll(world, roll, values, story["player"]["name"])
            emit({"type": "roll", "roll": roll})
        elif fighting and not world.fight_round:
            changes = self.game.fight_over(world)
        return roll, note, changes

    async def _stream(self, request: ChatRequest, emit):
        """Yields (all story text so far, final stats)."""
        thoughts, text, stats, announced = ThinkFilter(), "", {}, False
        async for chunk in self.client.chat(request):
            reset, piece = thoughts.feed(chunk.text)
            if (chunk.thinking or thoughts.thinking) and not announced:
                announced = True
                emit({"type": "thinking"})
            if reset:
                text = ""
                emit({"type": "reset"})
            if not text:
                piece = piece.lstrip()
            if piece:
                text += piece
                emit({"type": "token", "text": piece})
            if chunk.done:
                stats = chunk.stats
            yield text, stats
        yield text + thoughts.finish(), stats

    async def _record(self, story, world: World, values: Values, text: str, action, roll, meta: dict, entry: int = 0) -> bool:
        """The reply is already saved, so stopping or failing here only skips the bookkeeping. Returns whether it was done."""
        hurt = bool(roll) and (bool(roll.get("damage_taken")) or "failure" in roll.get("outcome", "") or "cost" in roll.get("outcome", ""))
        try:
            against = (roll or {}).get("against") or {}
            struck = tuple((roll or {}).get("struck") or ([against["id"]] if against.get("hp") else []) + [p["id"] for p in (roll or {}).get("party", [])])
            told = action["text"] if action and action["kind"] == "story" else ""
            recorded = await self.game.record(story, world, text, action["text"] if action else "", values, hurt, struck, roll, told, bool(meta.get("asked")), meta.get("minds"), entry)
        except asyncio.CancelledError:
            return False
        except Exception:  # the story text is safe, so a bug here must not look like a lost reply
            log.exception("Recording failed")
            world = World(**self.store.get_story(story["id"])["state"])
            recorded = {"note": "What changed couldn't be recorded, so the world stays as it was."}
        self.cards.finish(story["id"], world)
        if world.coming:
            matter.hand_over(world)
            matter.hear(world, text)
        recorded["changes"] = meta.get("changes", []) + recorded.get("changes", [])
        self.store.save_state(story["id"], world.model_dump(), {**meta, **recorded})
        self.cards.share(story["id"])
        return True

    @staticmethod
    def _room(story: dict, values: Values) -> int:
        """Kept free for what is added to the last message after the prompt was built."""
        return (ROUND_ROOM if built(world_of(story)) else RESULT_ROOM) + max(offers.ROOM if values["world.offers"] != "off" else 0, chance.ROOM if values["world.random_events"] else 0) + matter.room(story["state"])

    def _work_ahead(self, story_id: str, recorded: bool, told: bool) -> None:
        try:
            if told:
                self.ahead.ask_ways(story_id)
            self.ahead.follow_up(story_id, recorded)
        except NotFound:
            pass
        except Exception:
            log.exception("Preparing the next reply failed")

    def get_ready(self, story_id: str) -> None:
        """A picture had the graphics card: load the story model again and have it read the story, so that the next reply starts at once.

        A reply that begins meanwhile doesn't stop this, because it needs the same model with the same text."""
        if not self.cards.resting and (not self._ready or self._ready.done()):
            self._ready = asyncio.create_task(self._load(story_id))

    async def read_again(self, story_id: str) -> None:
        """The last job while the player reads: the story model takes the helper's place, if they are two, and reads the story with its newest reply. In a long story that is a second or two
        the next reply needn't wait for. Models such as Qwen can't go on from the middle of a text they read before, so without this they start over."""
        await self._load(story_id, again=True)
        if self.roles.two_models(story_id):
            await self._load(story_id)  # only if it isn't loaded

    async def _load(self, story_id: str, again: bool = False) -> None:
        """Without `again`, only a model that isn't loaded gets the story to read; with it, only one that is."""
        try:
            if not self.idle.is_set():
                return
            story, values = self.store.get_story(story_id), self.roles.values(story_id)
            model, profile = await self.roles.pick("narrator", story_id)
            loaded = model.name in await self.client.loaded()
            if loaded != again:
                return
            think = profile.think and "thinking" in model.capabilities
            story["memories"] = self.store.memories(story_id)
            prompt = build_prompt(story, values, story["turns"], profile.num_ctx, profile.max_tokens + (THINKING_ALLOWANCE if think else 0) + self._room(story, values), model.name)
            if again and prompt.estimated_tokens < WORTH_READING:
                return
            # What comes last changes with the player's next words. Everything before it is the same then.
            messages = prompt.messages[:-1] if len(prompt.messages) > 2 else prompt.messages
            async for _ in self.client.chat(ChatRequest(model.name, messages, 1, profile.options(), think, profile.keep_alive, purpose="ready")):
                pass
        except Exception as exc:  # it only saves time
            log.warning("Loading the story model ahead failed: %s", exc)

    def resume_cards(self, story_id: str) -> None:
        try:
            if not self.is_running(story_id):
                self.cards.start(self.store.get_story(story_id))
        except NotFound:
            pass

    async def stop(self, story_id: str) -> bool:
        generation = self._running.get(story_id)
        if not generation or not generation.task:
            return False
        # Cancel once only: a second cancel could interrupt saving the partial reply.
        if not generation.stopping:
            generation.stopping = True
            generation.task.cancel()
        await asyncio.wait({generation.task})
        # A task cancelled before its first step never reaches its own cleanup.
        if self._finish(story_id):
            self.store.rewind(story_id)
            generation.events.put_nowait({"type": "done", "stopped": True, "stats": {}})
            generation.events.put_nowait(None)
        return True

    async def stop_all(self) -> None:
        if self._ready:
            self._ready.cancel()
            await asyncio.wait({self._ready})
        for story_id in list(self._running):
            await self.stop(story_id)
        await self.cards.pause()
