"""The player's party: who joins, how loyal they are, and what each of them does in a fight.

A model picks for the members from what the rules allow; code checks the pick, rolls and applies it. Without a
usable answer a simple tactic takes over. Nothing in here belongs to one rule set: the rules bring the options.
"""
import asyncio
import logging
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .llm import LLMError
from .rules import ask_for_everything

log = logging.getLogger("storyteller.party")

JOINING = 80  # loyalty of someone who has just joined
STAGES = (("loyal", 60), ("uneasy", 35), ("leaving", 15), ("gone", 0))  # name, lowest loyalty
STAGE_WORDS = {"loyal": "Loyal", "uneasy": "Uneasy", "leaving": "Thinks about leaving", "gone": "Gone"}
MOST_LOST, MOST_WON = 20, 10  # in one turn
PATIENCE = 25  # seconds for the model to pick
AGAINST = -15  # loyalty lost by a deed against who they are

OrderKind = Literal["", "attack", "protect", "hold", "fall_back", "wait", "act", "other"]


class Terms(BaseModel):
    """What someone wants from a leader. World files can set these."""

    can_join: bool | None = None  # None: like anyone else
    join_at: Annotated[int, Field(ge=-100, le=100)] | None = None  # None: the setting
    objects_to: list[str] = []
    leaves_over: str = ""
    known: list[str] = []  # what of the two above the player has found out


class Order(BaseModel):
    """Stands until it is done or replaced."""

    kind: OrderKind = ""
    target: str = ""  # id of who it is about
    act: str = ""  # kind "act": the exact action, when the player commands every move
    text: str = ""  # kind "other": in the player's words
    weighed: bool = False  # has the member already made up their mind about these words?


def loyalty(person) -> int:
    return JOINING if person.loyalty is None else person.loyalty


def stage(person) -> str:
    return next(name for name, low in STAGES if loyalty(person) >= low)


def members(world, *, here=False) -> dict:
    return {k: p for k, p in world.characters.items() if p.companion and p.alive and (p.here or not here)}


def join_level(person, join_at: int) -> int:
    return join_at if person.party.join_at is None else person.party.join_at


def willing(person, join_at: int) -> bool:
    return person.alive and not person.companion and person.party.can_join is not False and person.relationship >= join_level(person, join_at)


def join(person) -> None:
    person.companion, person.loyalty, person.loyalty_reasons, person.order = True, JOINING, "", Order()
    if not person.party.objects_to and not person.card and not person.edited:
        person.card = "pending"  # the background writer adds what they would object to


COMMON = {"with", "from", "they", "them", "their", "that", "this", "have", "when", "someone", "anyone", "people", "others", "player", "leader", "your", "without", "about", "over", "into", "being"}


def telling(text: str) -> set[str]:
    """The starts of the words that say what it is about, to see whether two short texts mean the same."""
    return {w[:5] for w in text.split() if len(w) > 3 and w not in COMMON}


def leave(person) -> None:
    person.companion, person.order = False, Order()


def shift(person, amount: int, crossed: bool) -> int:
    """Change someone's loyalty by what the player did. One turn costs at most one stage, unless they did the unforgivable."""
    now, before = loyalty(person), stage(person)
    if crossed and person.party.leaves_over:
        new = 0
    else:
        new = max(0, min(100, now + max(-MOST_LOST, min(MOST_WON, amount))))
        lows = [low for _, low in STAGES]
        at = [name for name, _ in STAGES].index(before)
        new = max(new, lows[min(at + 1 + crossed, len(lows) - 1)])
    person.loyalty = new
    return new - now


# --- what the narrator is told ---

PLAYING = ("Party members act on their own and in character: they speak up, help, disagree and have plans of their own. The player leads them, "
           "so they follow the player's orders unless an order goes against who they are.")
MOOD = {"loyal": "loyal", "uneasy": "uneasy: objects aloud to what troubles them, still follows",
        "leaving": "thinks about leaving and says so; an honest talk or making amends can change that"}
ORDERS = {"attack": "attack {}", "protect": "protect {}", "hold": "hold back", "fall_back": "stay out of the fight", "wait": "wait here"}


def order_words(world, person, player: str) -> str:
    order = person.order
    if order.kind == "other" or order.kind == "wait" and order.text:
        return order.text
    if order.kind == "act" or order.kind not in ORDERS:
        return ""
    who = player if order.target == "player" else getattr(world.characters.get(order.target), "name", "") or next(
        (f["name"] for f in world.fight.get("foes", []) if f["id"] == order.target), "the enemy")
    return ORDERS[order.kind].format(who)


def standing(world, person, player: str, limits: tuple[int, int]) -> str:
    """One or two sentences about their place in the party, for the card the models get."""
    if person.companion:
        line = f"In the player's party, {MOOD.get(stage(person), 'loyal')}."
        if order := order_words(world, person, player):
            line += f" Standing order from the player: {order}."
        if person.party.objects_to:
            line += f" Objects to: {'; '.join(person.party.objects_to[:4])}."
        if person.party.leaves_over:
            line += f" Would leave at once over: {person.party.leaves_over} (never say this outright)."
        return line
    if person.loyalty is not None and stage(person) == "gone" and person.here:
        why = person.loyalty_reasons.splitlines()[-1:] or ["what the player did"]
        return f"Has broken with the player over this: {why[0]}. No longer in the party: says so and goes their own way, if that hasn't been told yet."
    if not person.here or not person.alive:
        return ""
    if person.party.can_join is False:
        return "Will not join the player's party."
    if willing(person, limits[0]):
        return "Would join the player's party if asked, or may offer it." if len(members(world)) < limits[1] else ""
    return "Would not join the player's party yet."


# --- what they think of the player's deeds and orders ---

CONSCIENCE = """You judge how the members of a party take what their leader just did or told them to do. Judge each member by who they are, as written on their card, and by nobody else's values. They are real people with a conscience, not only a list of dislikes: someone gentle, kind or honest is against cruelty and murder even when no list says so; someone cold may not mind.

- told: did the leader tell this member, or the whole party, to do something? A sentence that starts with a member's name, such as "Bram, open the door", is an order to that member.
- deed: what the leader does or orders, whoever shall do it. "unforgivable" when it is the thing this member would leave over, or plainly just as bad. "against" when it is something they object to or goes against who they are. "fine" for everything else, also for ordinary fighting against enemies, tricks, rudeness, and hard, risky or unpleasant orders.
- Threats, jokes, questions and tales about such things are "fine". So is taking an order back, and telling someone to protect a person, hold back, wait or stay away.
- Judge only the leader's newest words, not what happened before; the story so far only explains them. A deed planned for later counts as done."""


class Verdict(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    member: str = Field(description="Their name")
    told: bool = False
    why: str = Field("", description="The deed or order, and how it sits with who they are, at most 15 words")
    deed: Literal["fine", "against", "unforgivable"] = "fine"


class Verdicts(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    members: list[Verdict] = []


async def weigh(roles, story: dict, world, kind: str, text: str) -> dict[str, dict]:
    """What the members who are here hold against the player's newest deed or order: {id: {told, deed, why}}. Usually nothing."""
    there, name = members(world, here=True), story["player"]["name"]
    if not there or not text.strip():
        return {}
    cards = []
    for person in there.values():
        about = [f"- {person.name}{', ' + person.role[:80] if person.role else ''}. {person.personality[:300]}{f' Speaks: {person.speech[:240]}' if person.speech else ''}".rstrip()]
        if person.party.objects_to:
            about.append(f"Objects to: {'; '.join(person.party.objects_to[:4])}.")
        if person.party.leaves_over:
            about.append(f"Would leave at once over: {person.party.leaves_over}.")
        cards.append(" ".join(about))
    recent = "\n".join(t["text"] for t in story["turns"][-3:-1])[-1000:]
    said = f'{name}, their leader, {"says" if kind == "say" else "does or says"}: "{text}"'
    for person in there.values():
        if person.order.kind == "other" and not person.order.weighed:
            said += f'\n{name} also gave this order: "{person.name}, {person.order.text}"'
    try:
        answer = await asyncio.wait_for(roles.ask(story["id"], CONSCIENCE, "The party:\n" + "\n".join(cards) + f"\n\nStory so far:\n{recent}\n\n{said}", Verdicts, 250 + 120 * len(there)), PATIENCE)
    except (LLMError, TimeoutError) as exc:
        log.warning("Weighing the player's deed failed: %s", exc)
        return {}
    out = {}
    for v in answer.members:
        who = v.member.strip().casefold()
        key = next((k for k, p in there.items() if who in (p.name.casefold(), k.casefold())), None) or next((k for k, p in there.items() if who and who.split()[0].strip(",") == p.name.casefold().split()[0]), None)
        if key and key not in out and v.deed != "fine":
            out[key] = {"told": v.told, "deed": v.deed, "why": " ".join(v.why.split())[:120].rstrip(".")}
    return out


def tell_minds(world, minds: dict) -> str:
    """The same for the narrator, after code has settled what follows from it."""
    parts = []
    for key, mind in minds.items():
        if not (person := world.characters.get(key)):
            continue
        name, why = person.name, f" ({mind['why']})" if mind["why"] else ""
        if not person.companion:
            parts.append(f"{name} can't forgive this{why}: {name} doesn't take part in it, breaks with the player and leaves the party.")
        elif mind["told"]:
            parts.append(f"{name} refuses to do what the player asks{why}, says so, and does not do it.")
        else:
            parts.append(f"{name} is against what the player does{why} and says so, but stays for now.")
    return f"[Already decided about the party: {' '.join(parts)} Tell this as part of the story.]" if parts else ""


# --- choosing what they do ---

class Option(BaseModel):
    id: str
    name: str
    target: Literal["", "enemy", "ally"] = ""


class Fighter(BaseModel):
    id: str
    name: str
    share: float = 1  # of their hit points
    options: list[Option] = []  # empty: not a member who can act


class Scene(BaseModel):
    members: list[Fighter]
    allies: list[Fighter]  # everyone on the player's side, members included
    foes: list[Fighter]


class Pick(BaseModel):
    act: str
    target: str = ""
    refuses: str = ""  # why they don't do as told


CHOOSER = """You decide for the members of the player's party in a fight. Choose what each one does on their next turn, in character.

- Give one entry for every member listed under "Members who act now". Use the ids exactly as they are listed.
- Take their personality, their wounds and the state of the fight into account. A healer heals, a coward stays back, a friend protects.
- They do what the player orders. refuses is true only when the order goes against who they are, asks for something they object to, or would almost surely kill them; then pick what they do instead, and say why. Someone kind never harms the innocent, whoever orders it. A risky or unpleasant order alone is no reason.
- Someone who is uneasy or thinks about leaving grumbles, but still helps in a fight.
- order: only when the player's newest words tell this member what to do. It then stands for the coming rounds. Otherwise keep."""


class Turn(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    member: str = Field(description="Id of the member")
    order: Literal["keep", "none", "attack", "protect", "hold", "fall_back", "other"] = Field("keep", description="What the player's newest words order; none cancels an order")
    order_target: str = Field("", description="Id of who the order is about")
    order_text: str = Field("", description="For other: the order in a few words")
    refuses: bool = Field(False, description="Does the order that stands now go against who they are or what they object to, so that they won't do it?")
    why: str = Field("", description="Only when they refuse: the reason, at most 12 words")
    action: str = Field("", description="Id of one action of this member")
    target: str = Field("", description="Id of who it is aimed at")


class Turns(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    turns: list[Turn] = []


def _state(share: float) -> str:
    return "down" if share <= 0 else "unhurt" if share >= 1 else "hurt" if share > 0.5 else "badly hurt" if share > 0.2 else "nearly down"


def tactic(member: Fighter, scene: Scene, order: Order, focus: str = "") -> Pick:
    """What a sensible companion does without anybody thinking for them."""
    has = {o.id for o in member.options}
    foes, allies = {f.id for f in scene.foes}, {a.id for a in scene.allies}
    if order.kind == "act" and order.act in has:
        needs = next(o.target for o in member.options if o.id == order.act)
        up = order.act == "tend" and any(a.id == order.target and a.share > 0 for a in scene.allies)  # nobody to bring back
        if not up and (not needs or order.target in (foes if needs == "enemy" else allies)):
            return Pick(act=order.act, target=order.target)
    if order.kind == "fall_back" and "fall_back" in has:
        return Pick(act="fall_back")
    fallen = next((a for a in scene.allies if a.share <= 0), None)
    if fallen and "tend" in has:
        return Pick(act="tend", target=fallen.id)
    if order.kind == "hold" and "dodge" in has:
        return Pick(act="dodge")
    if order.kind == "protect" and "protect" in has and order.target in allies - {member.id}:
        return Pick(act="protect", target=order.target)
    if not foes or "attack" not in has:
        return Pick(act="dodge" if "dodge" in has else "")
    target = order.target if order.kind == "attack" and order.target in foes else focus if focus in foes else min(scene.foes, key=lambda f: f.share).id
    return Pick(act="attack", target=target)


def checked(turn: Turn, member: Fighter, scene: Scene, order: Order, person) -> Pick | None:
    """The model's pick, if the rules allow it."""
    option = next((o for o in member.options if o.id == turn.action), None)
    if not option:
        return None
    group = scene.foes if option.target == "enemy" else [a for a in scene.allies if a.id != member.id or option.id not in ("protect", "help")]
    target = turn.target
    if option.target and target not in {f.id for f in group}:
        if option.target == "ally" or not group:
            return None
        target = tactic(member, scene, order).target
    if option.id == "tend" and next(a.share for a in scene.allies if a.id == target) > 0:
        return None
    refuses = " ".join(turn.why.split())[:120].rstrip(".") if turn.refuses and order.kind else ""
    pick = Pick(act=option.id, target=target if option.target else "", refuses=refuses)
    return pick if refuses else obeying(pick, member, scene, order)


def obeying(pick: Pick, member: Fighter, scene: Scene, order: Order) -> Pick:
    """Someone who doesn't refuse does as told, whatever the model picked."""
    told = tactic(member, scene, order)
    if order.kind in ("fall_back", "hold", "protect", "act"):
        fits = {"hold": ("dodge", "help", "tend"), "protect": ("protect", "tend"), "fall_back": ("fall_back",), "act": ()}[order.kind]
        return pick if pick.act in fits and (pick.act != "protect" or pick.target == order.target) else told
    foes = {f.id for f in scene.foes}
    if order.kind == "attack" and order.target in foes and pick.target in foes:
        return pick.model_copy(update={"target": order.target})
    return pick


async def choose(roles, story: dict, world, scene: Scene, text: str, control: str, focus: str = "", minds: dict | None = None) -> tuple[dict[str, Pick], dict[str, Order]]:
    """(what each member does this round, orders that changed). `focus`: whom the player attacks. `minds`: from `weigh`."""
    if not scene.members or not scene.foes:
        return {}, {}
    turns, orders = {}, {}
    if control == "own":
        try:
            answer = await asyncio.wait_for(roles.ask(story["id"], CHOOSER, _describe(story, world, scene, text), Turns, 200 + 130 * len(scene.members)), PATIENCE)
            ids = {f.name.casefold(): f.id for f in [*scene.foes, *scene.allies]}  # some models answer with names
            for t in answer.turns:
                t.member, t.target, t.order_target = (ids.get(x.strip().casefold(), x) for x in (t.member, t.target, t.order_target))
            turns = {t.member: t for t in reversed(answer.turns)}
        except (LLMError, TimeoutError) as exc:
            log.warning("Choosing for the party failed: %s", exc)
    picks = {}
    everyone = {f.id for f in [*scene.foes, *scene.allies]}
    for member in scene.members:
        person, turn = world.characters[member.id], turns.get(member.id)
        order, mind = person.order, (minds or {}).get(member.id)
        if mind and mind["told"]:  # the new order isn't taken; an older one goes on
            turn = turn and turn.model_copy(update={"order": "keep", "refuses": False})
            pick = turn and checked(turn, member, scene, order, person) or tactic(member, scene, order, focus)
            picks[member.id] = pick.model_copy(update={"refuses": mind["why"] or "it goes against who they are"})
            continue
        if turn and turn.order != "keep" and text.strip():
            new = Order() if turn.order == "none" else Order(kind=turn.order, target=turn.order_target if turn.order_target in everyone else "", text=turn.order_text[:120] if turn.order == "other" else "", weighed=True)
            if new.kind == "other" and not new.text or new.kind in ("attack", "protect") and not new.target:
                new = order
            if new != order:
                orders[member.id] = order = new
        picks[member.id] = turn and checked(turn, member, scene, order, person) or tactic(member, scene, order, focus)
        if picks[member.id].refuses:  # said once; it doesn't stand
            orders[member.id] = Order()
    return picks, orders


def _describe(story: dict, world, scene: Scene, text: str) -> str:
    name = story["player"]["name"]
    lines = ["Enemies:", *(f"- {f.id}: {f.name}, {_state(f.share)}" for f in scene.foes),
             "The player's side:", *(f"- {a.id}: {a.name}{', the player' if a.id == 'player' else ''}, {_state(a.share)}" for a in scene.allies), "", "Members who act now:"]
    for m in scene.members:
        person = world.characters[m.id]
        lines.append(f"- {m.id}: {m.name}, {_state(m.share)}. {person.personality[:240]} {('Goals: ' + person.goals[:120]) if person.goals else ''}".rstrip())
        lines.append(f"  {standing(world, person, name, (0, 99))}")
        lines.append("  Actions: " + "; ".join(f"{o.id} = {o.name}" + (f" (at one {'enemy' if o.target == 'enemy' else 'ally'})" if o.target else "") for o in m.options))
    recent = "\n".join(t["text"] for t in story["turns"][-3:-1])[-1200:]
    return f"{chr(10).join(lines)}\n\nStory so far:\n{recent}\n\nThe player's newest words: {text or '(none)'}"


def tidy_orders(world) -> None:
    """After a fight: orders about it are done. Without a game system nobody says when a fight ends, so they count for one reply."""
    for person in world.characters.values():
        if person.order.kind in ("attack", "hold", "fall_back", "act"):
            person.order = Order()
