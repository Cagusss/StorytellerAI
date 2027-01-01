"""Every user setting, defined once. The definitions validate input and describe the form to the interface.

A value comes from the story's override, else the global value, else the default here.
"""
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from . import chance, picture_styles, restrictions
from .styles import READY

GROUPS = {
    "models": "Models",
    "writing": "Writing",
    "rules": "Rules",
    "party": "Party",
    "bonds": "Relationships and everyday life",
    "world": "World tracking",
    "memory": "Memory",
    "images": "Images",
    "videos": "Videos",
    "voices": "Voices",
    "style": "Style",
    "interface": "Interface",
}


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    type: str  # bool, int, float, choice, style (one of the options, or one of the player's own), picture_style (one of the list), picture_styles (that list), many (several of the options), text, line, key, live (one name from a live list), live_list
    default: Any
    help: str = ""
    options: tuple[tuple[str, str], ...] = ()
    min: float | None = None
    max: float | None = None
    step: float | None = None
    source: str = ""  # which live list fills the menu
    empty: str = ""  # what "not set" means; only settings with this text may be null
    per_story: bool = True
    only_story: bool = False  # means nothing as a default for all stories
    page: str = ""  # where it is shown, when the key doesn't say it
    heading: str = ""  # stands above it, when a new part of the page begins
    system: bool = False  # means nothing in a story without a game system
    added: tuple[str, ...] = ()  # options that came later: a list saved before shows them too
    was: dict | None = field(default=None, hash=False)  # it was a switch once: what the saved on and off count as now

    @property
    def group(self) -> str:
        return self.page or self.key.split(".")[0]

    def check(self, value: Any) -> Any:
        if value is None:
            if self.empty:
                return None
            raise ValueError(f"{self.label} can't be empty.")
        if self.type == "bool" and isinstance(value, bool):
            return value
        if self.type in ("int", "float") and isinstance(value, (int, float)) and not isinstance(value, bool):
            if self.type == "int" and value != int(value):
                raise ValueError(f"{self.label} must be a whole number.")
            if (self.min is not None and value < self.min) or (self.max is not None and value > self.max):
                raise ValueError(f"{self.label} must be between {self.min:g} and {self.max:g}.")
            return int(value) if self.type == "int" else float(value)
        if self.type in ("choice", "style") and value in [v for v, _ in self.options]:
            return value
        if self.type == "style" and isinstance(value, str) and re.fullmatch(r"own-[0-9a-f]{8}", value):
            return value  # whether it exists is for the caller to look up
        if self.type in ("text", "line", "live", "voice") and isinstance(value, str) and len(value) <= (self.max or 20000):
            return value.strip()
        if self.type == "many" and isinstance(value, list) and set(value) <= {v for v, _ in self.options} | {f"no-{v}" for v in self.added}:
            return [v for v, _ in self.options if v in value] + [f"no-{v}" for v in self.added if v not in value]
        if self.type == "picture_style" and isinstance(value, str) and re.fullmatch(r"[a-z0-9-]{1,40}", value):
            return value  # one that no longer exists counts as Basic
        if self.type == "picture_styles":
            return picture_styles.check(value)
        if self.type == "live_list" and isinstance(value, list) and all(isinstance(v, str) for v in value):
            return value
        if self.type == "key" and isinstance(value, str) and re.fullmatch(r"alt\+(shift\+)?(Key[A-Z]|Digit\d|[A-Z]\w{2,20})|End|Home|PageUp|PageDown|Insert|F([2-46-9]|10)", value):
            return value  # the key's position, not its letter; without Alt only keys that never type anything
        raise ValueError(f"{self.label} has a value that isn't allowed.")


S = Setting
PANELS = (("scene", "Scene"), ("actions", "Actions"), ("choices", "Ideas"), ("character", "Character"), ("quests", "Quests"), ("world", "World"),
          ("log", "Log"), ("pictures", "Media"))
ALL = (
    # --- models ---
    S("models.narrator", "Narrator", "live", None, "Writes the story.", source="models", empty="Not chosen yet"),
    S("models.helper", "Helper", "live", None,
      "Does the background work while you read: updating the world, planning, image prompts. While you wait for a reply only the narrator works, "
      "which also judges your actions, so that no time is lost to loading the other model.",
      source="models", empty="Same as narrator"),
    S("models.ollama", "Which Ollama", "choice", "auto", options=(
        ("auto", "The one of this PC, else the app's own"), ("pc", "The one of this PC"), ("own", "The app's own, from the Install page")), per_story=False),
    S("models.embedding", "Embedding", "live", None, "A small model that finds old passages and cards of the world by what they mean. It runs on the processor, not on the graphics card. The switch for it is under Memory.",
      source="embedding_models", empty="The smallest one installed", per_story=False),
    # --- writing ---
    S("writing.person", "Narration", "choice", "second", options=(
        ("second", "Second person (“You open the door”)"), ("third", "Third person (“Mira opens the door”)"),
        ("first", "First person (“I open the door”)"))),
    S("writing.tense", "Tense", "choice", "present", options=(("present", "Present"), ("past", "Past"))),
    S("writing.reply_length", "Reply length", "choice", "medium", options=(
        ("short", "Short: one paragraph"), ("medium", "Medium: one to three paragraphs"),
        ("long", "Long: three to five paragraphs"))),
    S("writing.instructions", "Extra instructions for the narrator", "text", "",
      "Style, themes, things to always or never do."),
    S("writing.now", "Note for right now", "text", "",
      "For this part of the story only, such as “keep this scene slow and tense”. It goes to the narrator beside your newest words and stays until you clear it.", max=500, only_story=True),
    S("writing.romance", "Romance", "choice", restrictions.ROMANCE_USUAL, options=restrictions.options(restrictions.ROMANCE)),
    S("writing.explicitness", "Intimate scenes", "choice", restrictions.EXPLICITNESS_USUAL, options=restrictions.options(restrictions.EXPLICITNESS), help=restrictions.EXPLICITNESS_HELP),
    S("writing.violence", "Violence", "choice", restrictions.VIOLENCE_USUAL, options=restrictions.options(restrictions.VIOLENCE)),
    S("writing.sense", "Keep the story moving and logical", "bool", True,
      "Tells the narrator that each reply has to change something, that every event needs a cause, and to give clear answers instead of vague hints."),
    S("writing.fresh", "Avoid details used too often", "bool", True,
      "The app counts what came up in most of the last replies, such as mist or an aching hand, and asks the narrator to leave it out."),
    S("writing.choices", "How many ideas", "int", 3, "The button Ideas suggests what you could do next. Ten take longer to make than three.", min=1, max=10),
    S("writing.auto_options", "Get ideas after every reply", "bool", False,
      "They are ready by the time you have read the reply, as if you had pressed Ideas. They stop at once when you go on. The checkbox beside Ideas is the same setting."),
    S("writing.avoid", "Topics to avoid", "text", "", restrictions.AVOID_HELP),
    # --- rules ---
    S("rules.default_mode", "Rules for new stories", "choice", "simple_d20",
      options=(("simple_d20", "Simple d20"), ("dnd5e", "D&D 5e"), ("pf2e", "Pathfinder 2e"), ("opend6", "OpenD6 (Star Wars)"), ("cwn", "Cities Without Number (cyberpunk)"), ("none", "Story only, without a game system")), per_story=False),
    S("rules.rolls", "Dice rolls", "choice", "important", options=(
        ("important", "When failing would matter"), ("often", "Whenever the outcome is uncertain"),
        ("off", "Off: the narrator decides")),
      help="The helper model judges what to roll, which adds a moment before each reply. The app rolls and "
      "decides; the narrator only tells the result.", system=True),
    S("rules.difficulty", "Danger and defeat", "choice", "normal", options=(
        ("relaxed", "Relaxed: half damage, defeat costs nothing"),
        ("normal", "Normal: defeat costs money or freedom"), ("deadly", "Deadly: defeat is death")),
      help="Undo always works, even after death. In a story without a game system the narrator keeps to this, and wounds are told in words."),
    S("rules.leveling", "Gaining levels", "choice", "experience", options=(
        ("experience", "By experience points"), ("milestone", "By finished quests")),
      help="Defeated enemies give experience, and a finished quest a quarter of what the next level takes. By finished quests: "
      "each one earns a level. Cities Without Number gives experience only for finished quests, 3 for each. The simple rules always use finished quests. You can also take a level whenever you like.", system=True),
    S("rules.d6_damage", "Injuries under OpenD6", "choice", "wounds", options=(
        ("wounds", "Wound levels: stunned, wounded, down"), ("body", "Body points, counted like hit points")),
      help="Wound levels are quick and dangerous. You can change it during a story; everyone stays about as hurt as they are.", system=True),
    S("rules.d6_unskilled", "Untrained skills under OpenD6", "choice", "3", options=(("0", "No penalty"), ("3", "3 less"), ("5", "5 less"), ("8", "8 less")),
      help="Taken from rolls of a skill your character never put dice into. Dodging and withstanding damage never suffer from it.", system=True),
    S("rules.cwn_injuries", "Injuries under Cities Without Number", "choice", "kind", options=(
        ("kind", "Lasting injuries, but no sudden death"), ("book", "As in the book: a terrible wound can kill at once"), ("off", "No lasting injuries")),
      help="Someone brought down after a terrible wound may lose an arm or their sight until cyberware replaces it. As in the book, falling again before a doctor has seen to them kills them too.", system=True),
    # --- party ---
    S("party.join_at", "Relationship needed to join your party", "int", 50, min=-100, max=100, step=5, help=
      "From this value on, people come along when you ask, or offer it themselves. A card can have its own value."),
    S("party.size", "Most party members besides you", "int", 4, min=1, max=8),
    S("party.control", "What members do in a fight", "choice", "own", options=(
        ("own", "They decide, and follow your orders"), ("simple", "They follow your orders with simple tactics"), ("manual", "You choose every move")),
      help="When they decide themselves, the helper model picks for each member by character and order, which adds a few seconds "
      "to each round. The rules still roll and count everything.", system=True),
    S("party.conscience", "Members judge what you do", "bool", True, "Before each reply, the helper model checks your deed or order against "
      "who each member is. They refuse what goes against it, lose loyalty, and leave over what they can't forgive. Adds a few seconds to a turn when someone is with you."),
    # --- bonds and everyday life ---
    S("bonds.on", "Play with relationships", "bool", False,
      "For friendship and romance, beside any rules. Everyone you deal with has trust, tension, a mood and things they like or won't forgive. "
      "The helper model names what happened between you, and the app works out what it changes. Best switched on for a single story."),
    S("bonds.pace", "How fast people grow close", "choice", "steady", options=(("slow", "Slowly"), ("steady", "Steadily"), ("quick", "Quickly"))),
    S("bonds.romance", "Romance", "choice", restrictions.BOND_ROMANCE_USUAL, options=restrictions.options(restrictions.BOND_ROMANCE), help=restrictions.BOND_ROMANCE_HELP),
    S("bonds.everyday", "Everyday life", "bool", True, "Works only together with relationships. Days have so much energy, there are things to do such as going to work, "
      "projects of your own, and small events. Switch it off for an adventure in which only the relationships count."),
    S("bonds.events", "Small everyday events", "choice", "few", options=(("off", "None"), ("few", "Now and then"), ("many", "Often")), help="Only with everyday life."),
    S("bonds.show", "Feelings on the card", "choice", "words", options=(("words", "In words"), ("numbers", "With numbers")), system=True),
    S("bonds.quiet", "A quiet story without fights", "bool", False, restrictions.QUIET_HELP),
    # --- world tracking ---
    S("world.update", "Keep track of people, places, items and quests", "bool", True,
      "The helper model reads each reply and records what changed, which adds a few seconds after it."),
    S("world.cards", "Make character cards by themselves", "bool", True,
      "Anyone who talks, trades or fights with your character gets a card, filled in between turns. Bystanders "
      "don't. Off: only the cards you make yourself."),
    S("world.cards_grow", "Cards follow the story", "bool", True,
      "After every few dealings with someone, the helper brings their role, personality, goals and looks up to date, between turns. "
      "Race, sex and age stay, and so does everything you wrote yourself."),
    S("world.speech", "Everyone gets a way of speaking", "bool", True,
      "The helper notes once, between turns, how each person you meet talks, with a sample line, so that they don't all sound like the narrator. "
      "What a world or you have written on a card stays. Off: only what is written there counts."),
    S("world.matter", "Work out what is going on", "bool", True,
      "Before the first reply, the helper settles the facts behind the story: what happened, who wants what, why, and why it concerns your character. Then it reads them like a stranger and puts right what doesn't add up. "
      "It does the same for each new quest while you read. Everyone in the story goes by these facts, so that they don't make up a new reason each time you ask. The first reply may take up to a minute longer. "
      "What a world brings along is used as it is. You find what your character knows of it under Quests."),
    S("world.matter_positive", "Facts say how things are, not how they aren't", "bool", False,
      "When the helper settles facts, it writes “all eleven are alive, and the reports are false” instead of “nobody was executed”, because models lose the “not”. Still being tried out, so it is off at first. Texts a world brings along stay as they are."),
    S("world.matter_beside", "Remind the narrator of what is easily mixed up", "bool", False,
      "The helper picks the two or three facts that are most easily told wrong, and they stand right beside your words in every reply. One short question more for each matter. Still being tried out, so it is off at first."),
    S("world.offers", "People ask you for help", "choice", "sometimes", options=(
        ("off", "Never by themselves"), ("seldom", "Seldom"), ("sometimes", "Sometimes"), ("often", "Often")),
      help="When it has been quiet for a while, someone in the scene may offer you a quest, if it fits what they want and what "
      "is happening. You say yes or no in the story or in the Quests panel."),
    S("world.random_events", "Random events", "int", 4,
      "How often something unplanned happens, and how much it may change. It gets likelier the longer nothing moves. The app rolls while you read, the helper model picks "
      "what fits, and the narrator tells it with a later reply. At 0 nothing happens by chance, not even small everyday events. You can move it at any time.",
      min=0, max=10, step=1, options=chance.LEVELS),
    S("world.plan", "Plan ahead while you read", "choice", "full", options=(
        ("off", "No"), ("scenes", "The scene: what is at stake and what may happen next"), ("full", "The scene and what lies behind the story")),
      help="After a reply, the helper model prepares what other people want and what may happen next, and keeps the open questions of the story. "
      "It never decides what your character does. You can read and change the plan under Log, but it gives things away."),
    S("world.check", "Check each reply while you read", "bool", True,
      "The helper model compares the newest reply with what is on record, such as who is dead or who has what. A mistake is put right in the next reply."),
    S("world.card_budget", "Room for cards (tokens)", "int", 3000, min=500, max=20000, step=250, help=
      "How much of the model's context may go to the cards of the people and places that matter right now. More "
      "keeps more detail in a crowded scene and leaves less room for old story text."),
    S("world.lore_budget", "Room for world knowledge (tokens)", "int", 1500, min=300, max=20000, step=100, help=
      "For stories in a world of the world editor: laws, races, groups, nearby places and whatever the text names. "
      "The people and the place in the scene have their own room above."),
    S("memory.summaries", "Remember long stories", "bool", True,
      "Once a story is too long for the model to read at once, the helper writes a few lines about each earlier part, between turns. "
      "You can read and change them under Log, Memory."),
    S("memory.budget", "Room for what happened earlier (tokens)", "int", 2500, min=200, max=10000, step=100, help=
      "For the summaries of the earlier parts. When they need more, the oldest are drawn together."),
    S("memory.recall", "Room for memories that fit what you write (tokens)", "int", 600, min=0, max=4000, step=50, help=
      "Mention something from long ago, and the app looks up old meetings, places and passages with the same words, or similar ones, for the narrator. 0 turns it off."),
    S("memory.meaning", "Also find memories by meaning", "bool", True,
      "When you ask about something in other words than the story used, or mean something of the world without its name, such as “the old smugglers' hideout”. It needs a small embedding model in Ollama, which takes about 1 GB of normal memory. Without one, only the words count."),
    S("memory.facts", "Keep lasting facts", "bool", True,
      "Promises, debts, passwords, hiding places, who is whose brother: written down from the story as they come up, crossed off when they are settled, and given to the narrator when they matter. "
      "You find them under Log, Memory, where you can change, pin or remove them."),
    S("memory.facts_room", "Room for lasting facts (tokens)", "int", 400, min=100, max=2000, step=50, help=
      "Pinned ones come first, then open promises and debts of the people in the scene, then what fits your words."),
    S("memory.knowers", "Keep track of who knows what", "bool", True,
      "The narrator is told who in the scene knows a lasting fact, and which ones only your character knows, so that people don't talk about what they never learned. "
      "Whoever was there when it came up knows it, and whoever is told later. What reached only you, such as a message, a letter or a whisper, is written down too, and those who were just near don't know it."),
    S("memory.share", "Share out the context by itself", "bool", True,
      "The rooms for cards, world knowledge and memories are starting points. In a crowded scene the cards get more when there is space, and what isn't used goes to the story. "
      "When space is short, world knowledge gives way first, then looked-up memories, details of people who aren't there, and old summaries. "
      "The rules, your words, the last reply and lasting facts always stay. Off: the rooms are fixed. Info shows how the context was used."),
    S("memory.measure", "Use all of the model's context", "bool", True,
      "The app learns from each reply how much of the context a text really takes, so more of the story fits. Off: a cautious guess, which leaves about a quarter empty."),
    S("world.grow", "What the story finds becomes part of the world", "choice", "auto", options=(
        ("auto", "By itself"), ("ask", "Only when I say so"), ("off", "Never")),
      help="New places, groups and laws, and people your character deals with. Later stories in the same world know them too. "
      "What happens in one story, such as a death or today's weather, always stays in that story."),
    # --- images ---
    S("images.mode", "Where images are made", "choice", "cpu", options=(
        ("cpu", "In the background, on the processor and in RAM"),
        ("turns", "Take turns on the graphics card"),
        ("shared", "Share the graphics card (experimental)")),
      help="Background: slow, but you keep playing at almost full speed. Take turns: fast, but the story model "
      "is unloaded for each image and needs a few seconds to come back. Sharing needs several GB of free "
      "graphics memory and can crash the graphics driver when the card is full.", per_story=False),
    S("images.review_prompt", "Show me the prompt before making an image", "bool", False),
    S("images.checkpoint", "Image model", "live", None,
      "Automatic picks a fast installed model that suits where images are made.",
      source="checkpoints", empty="Automatic"),
    S("images.modules", "VAE and text encoders", "live_list", None,
      "Automatic picks the files that belong to the image model.", source="modules", empty="Automatic"),
    S("images.sampler", "Sampler", "live", None, source="samplers", empty="Automatic"),
    S("images.scheduler", "Scheduler", "live", None, source="schedulers", empty="Automatic"),
    S("images.steps", "Steps", "int", None, "More steps take proportionally longer.", min=1, max=100, step=1,
      empty="Automatic"),
    S("images.cfg", "CFG scale", "float", None,
      "Above 1 the negative prompt works, but each step takes twice as long.", min=1, max=20, step=0.1,
      empty="Automatic"),
    S("images.width", "Width", "int", 832, min=256, max=2048, step=64),
    S("images.height", "Height", "int", 832, min=256, max=2048, step=64),
    S("images.style", "Style of pictures and videos", "picture_style", picture_styles.BASIC,
      "Its words go with every picture and video prompt. Basic adds none. Each story can have its own style. "
      "Pictures made before keep their look. Make new portraits too, because they guide the pictures of a scene."),
    S("images.styles", "All styles", "picture_styles", None, empty="As they come with the app", per_story=False),
    S("images.style_extra", "Extra style words", "line", "", "Added to every image prompt."),
    S("images.negative", "Negative prompt", "text", "text, watermark, signature, blurry, deformed, " + restrictions.PICTURE_NEGATIVE),
    S("images.cpu_threads", "Processor threads for images", "int", 8,
      "More is faster but leaves less for everything else. Applies when the image maker next starts.",
      min=1, max=64, step=1, per_story=False),
    S("images.forge_folder", "Forge Neo folder", "line", "",
      "Settings, Install gets one and fills this in, or give the folder of yours. The app starts its own copy from here with separate settings. Your Forge setup isn't changed.",
      per_story=False),
    S("images.extra_model_folder", "Extra image model folder", "line", "",
      "Only if you keep image models in another folder than Forge Neo's.", per_story=False),
    S("images.forge_url", "Use a Forge that is already running", "line", "",
      "Its address on this PC, such as http://127.0.0.1:7860. While nothing answers there, or if this is empty, the app starts its own copy.",
      per_story=False),
    S("images.auto_location", "New background for every new place", "bool", True,
      "The first time you are at a place, a picture of it is made for the background and its card. With “take turns” on the "
      "graphics card, the story model leaves it for that long, so a reply you ask for right then starts later."),
    S("images.auto_portrait", "Portrait for every new character", "bool", True,
      "Made in the background when a new character card is finished, or when someone from your world first turns up in the story, after pictures of places and those you asked for. "
      "Others get one only when you ask. If images “take turns” on the graphics card, “Let automatic portraits use the graphics card” has to be on too."),
    S("images.portrait_framing", "What a portrait shows", "choice", "shoulders", options=(
        ("face", "The face only"), ("shoulders", "Head and shoulders"), ("three_quarter", "Three-quarter: down to the thighs"), ("whole", "The whole character")),
      help="For portraits made by themselves, and what the button on a card begins with."),
    S("images.scene_references", "Use portraits to keep faces the same", "bool", True,
      "Scene pictures are guided by the portraits of the people in them, as long as the image model can keep that many people apart: two with Krea 2, three with Qwen-Image 2.1, four with FLUX.2 Klein. Works with FLUX.2 Klein, with Qwen-Image 2.1, and with Krea 2 when the LoRA “Krea 2 Identity Edit” is installed. "
      "Other models, larger groups, and pictures made on the processor, follow the text only. Pictures take about half as long again."),
    S("images.auto_in_turns", "Let automatic portraits use the graphics card", "bool", False,
      "Only for “take turns”: the story model is unloaded for each picture, so the next reply starts later. "
      "Off: in that mode only your own character gets one by itself, others when you ask."),
    S("images.location_size", "Size of place pictures", "choice", "1216x704", options=(
        ("1024x576", "1024 × 576 (fastest)"), ("1216x704", "1216 × 704"), ("1344x768", "1344 × 768"),
        ("1536x896", "1536 × 896 (slowest)"))),
    # --- videos ---
    S("videos.seconds", "Length in seconds", "int", 10, "Longer videos can tell more, and take longer to make.", min=5, max=15, step=1),
    S("videos.size", "Size", "choice", "0.6", options=(
        ("0.4", "Small"), ("0.6", "Medium"), ("0.9", "Large"), ("max", "Largest")), help="Larger takes longer."),
    S("videos.shape", "Shape", "choice", "auto", options=(
        ("auto", "Same as the picture"), ("16:9", "16:9, wide"), ("3:2", "3:2"), ("1:1", "1:1, square"), ("2:3", "2:3"), ("9:16", "9:16, upright"), ("custom", "Own width and height")),
      help="A picture of another shape loses its edges."),
    S("videos.width", "Own width", "int", 1024, "Only for “own width and height”, in steps of 32. H3 makes at most as many pixels as 1344 × 768.", min=256, max=2048, step=32),
    S("videos.height", "Own height", "int", 576, min=256, max=2048, step=32),
    S("videos.action", "How much happens", "choice", "eventful", options=(
        ("calm", "Calm: fewer, slower steps"), ("eventful", "Eventful"), ("dramatic", "Dramatic: more steps, quickly after each other")),
      heading="What happens", help="The video acts out what happens in the passage. With more steps, each one gets less time."),
    S("videos.sound", "Sound", "bool", True, "H3 makes the sound together with the video."),
    S("videos.speech", "People speak", "choice", "lines", options=(
        ("none", "No, only sounds"), ("quote", "One line from the passage"), ("lines", "The lines of the scene")),
      help="Word for word from the passage, as many as fit into the length. Always in English. Needs sound."),
    S("videos.cuts", "Cuts to another view", "choice", "auto", options=(
        ("auto", "Automatic: none from a picture, else one or two in longer videos"), ("none", "None: one unbroken shot"), ("several", "Several")),
      help="After a cut, H3 has to make up what the first picture doesn't show."),
    S("videos.camera", "Camera", "choice", "auto", options=(
        ("auto", "Automatic: what suits the scene"), ("follow", "Follows the action"), ("still", "Stays still"), ("handheld", "Held by hand, close to the people"))),
    S("videos.music", "Music", "choice", "none", options=(("none", "None"), ("mood", "To fit the mood")), help="Needs sound."),
    S("videos.extra", "Always add to the prompt", "text", "", "For example a look or a mood. It stands after the style. " + restrictions.VIDEO_EXTRA_HELP),
    S("videos.scene_from", "A video of the scene starts from", "choice", "picture", options=(
        ("picture", "A picture of the scene"), ("portraits", "The portraits of the people there"), ("text", "The text only")),
      heading="Where it starts", help="With a picture, the video looks like your other pictures."),
    S("videos.first_picture", "The first picture of a scene video", "choice", "existing", options=(
        ("existing", "The scene's picture if there is one"), ("new", "Always a new one, made for the video")),
      help="One made for the video shows the moment just before something happens, with room to move. It is made first and stays in the gallery."),
    S("videos.quality", "Quality", "choice", "turbo", options=(
        ("turbo", "Fast (turbo)"), ("full", "Best (about five times slower)")), heading="Quality and speed",
      help="Videos are made with MiniMax H3 in ComfyUI. They always take the graphics card, so the story model is unloaded meanwhile."),
    S("videos.steps", "Steps", "int", None, "More steps take proportionally longer.", min=1, max=60, step=1, empty="Automatic"),
    S("videos.smooth", "Smooth to 48 pictures a second", "bool", False, "Otherwise 24."),
    S("videos.seed", "Seed", "int", None, "The same number with the same prompt and options makes the same video again. The number of a video stands under it.", min=0, max=2**48 - 1, step=1, empty="Random"),
    S("videos.when_busy", "When I act while a video is being made", "choice", "reply", options=(
        ("reply", "Reply first: the video starts over afterwards"), ("finish", "Finish the video first")),
      help="A video can't go on where it was stopped. After two stops it waits until you say so."),
    S("videos.review", "Show me the prompt and options first", "bool", True),
    S("videos.model", "Video model", "live", None, "For videos that start on a picture or on text only.", source="models", empty="Automatic", heading="Model files"),
    S("videos.reference_model", "Model for videos guided by portraits", "live", None, source="models", empty="Automatic"),
    S("videos.turbo_lora", "Turbo LoRA", "live", None,
      "For the video model above, at “Fast”. Choose None for a model with turbo built in. Videos guided by portraits use the one made for them.", source="turbo", empty="Automatic"),
    S("videos.turbo_strength", "Strength of the turbo LoRA", "float", 1.0, "Less can move more freely, but looks rougher.", min=0.3, max=1.2, step=0.05),
    S("videos.lora", "Another LoRA", "live", None, "For example one for more detail. " + restrictions.VIDEO_LORA_HELP, source="extra_loras", empty="None"),
    S("videos.lora_strength", "Strength of the other LoRA", "float", 0.7, min=0, max=1.5, step=0.05),
    S("videos.sampler", "Sampler", "live", None, source="samplers", empty="Automatic"),
    S("videos.scheduler", "Scheduler", "live", None, source="schedulers", empty="Automatic"),
    S("videos.text_encoder", "Text encoder", "live", None, source="text_encoders", empty="Automatic"),
    S("videos.video_vae", "Video VAE", "live", None, source="vaes", empty="Automatic"),
    S("videos.audio_vae", "Audio VAE", "live", None, source="vaes", empty="Automatic"),
    S("videos.smooth_model", "Model for smoothing", "live", None, source="smoothers", empty="Automatic"),
    S("videos.comfy_folder", "ComfyUI folder for videos", "line", "",
      "Settings, Install gets one and fills this in, or give the folder of yours. The app starts its own copy from here with separate settings, for the first video. It ends after 10 minutes without one. Your ComfyUI isn't changed.", per_story=False, heading="ComfyUI"),
    S("videos.comfy_url", "Use a ComfyUI that is already running", "line", "",
      "Its address on this PC, such as http://127.0.0.1:8189. Leave empty to let the app start its own copy.", per_story=False),
    # --- interface ---
    S("interface.theme", "Style", "style", "dark", "Colors, fonts and shapes. A story can have a style of its own, in its settings.",
      options=(*((s["id"], s["name"]) for s in READY if s.get("plain")), ("system", "Same as Windows"), *((s["id"], s["name"]) for s in READY if not s.get("plain"))), page="style"),
    S("interface.font", "Story font", "choice", "style", options=(
        ("style", "From the style"), ("book", "Book"), ("clean", "Clean"), ("typewriter", "Typewriter")), per_story=False, page="style"),
    S("interface.text_size", "Story text", "int", 19, "In pixels.", min=14, max=32, step=1, page="style", heading="Text sizes"),
    S("interface.own_size", "Your own words in the story", "int", 16, "In pixels.", min=10, max=32, step=1, page="style"),
    S("interface.panel_size", "Panels beside the story", "int", 15, "In pixels.", min=10, max=26, step=1, page="style"),
    S("interface.app_size", "Everything else", "int", 15, "In pixels. Buttons, menus, the message box, settings and the other pages.", min=10, max=26, step=1, page="style"),
    S("interface.heading_size", "Headings", "int", 100, "In percent of their usual size.", min=60, max=180, step=5, page="style"),
    S("interface.width", "Story column", "choice", "medium", heading="Story text", options=(
        ("narrow", "Narrow"), ("medium", "Medium"), ("wide", "Wide"), ("full", "Full: all the room between the panels"), ("exact", "An exact width")),
      help="The width of the middle section. It gets narrower when the panels leave too little room.", page="style"),
    S("interface.width_px", "Exact width", "int", 720, "In pixels.", min=300, max=4000, step=10, page="style"),
    S("interface.justify", "Align the story text on both sides", "bool", True, "Justified text. Long words are hyphenated where the browser can, so that no wide gaps open.", page="style"),
    S("interface.indent", "Indent paragraphs", "bool", True, "Every paragraph of the story starts with a small space.", page="style"),
    S("interface.portraits", "Portraits in the story text", "choice", "card", heading="Cards and portraits", options=(
        ("card", "One card in the text"), ("strip", "Beside every speaker"), ("off", "Off")), was={True: "card", False: "off"},
      help="A reply in which somebody speaks shows the card of the speaker in the text, or a small portrait left of the paragraph wherever the speaker changes.", page="style"),
    S("interface.card_size", "Size of the cards in the Scene panel", "int", 116, "Their width in pixels. The height follows. They are never wider than the panel.", min=70, max=400, step=4, page="style"),
    S("interface.portrait_side", "Side of the card", "choice", "left", options=(
        ("left", "Left"), ("random", "Random"), ("right", "Right"), ("alternating", "Alternating")), page="style"),
    S("interface.portrait_wrap", "Text around the card", "choice", "wraps", options=(
        ("wraps", "Wraps around it"), ("beside", "Stays beside it")), page="style"),
    S("interface.portrait_width", "Size of the card in the text", "int", 116, "Its width in pixels. The height follows. The card gets smaller where little room would be left for the text.", min=80, max=320, step=4, page="style"),
    S("interface.portrait_count", "How many cards", "choice", "one", options=(
        ("one", "One in each reply"), ("each", "Each speaker once in a reply")), page="style"),
    S("interface.portrait_opens", "A click on the card opens it", "bool", True, page="style"),
    S("interface.portrait_caption", "Show name and hit points on the card", "bool", True, page="style"),
    S("interface.portrait_size", "Size of the portraits beside speakers", "int", 52, "In pixels.", min=28, max=120, step=4, page="style"),
    S("interface.background", "Show the current place as the background", "bool", True, heading="Background", per_story=False, page="style"),
    S("interface.background_dim", "Dim the background", "int", 40, "In percent.", min=0, max=90, step=5, per_story=False, page="style"),
    S("interface.panel_opacity", "Shade behind the text", "int", 25,
      "In percent. 0 shows the background fully. From 94 on, text is easy to read over any picture. Buttons and fields you write in are always solid.",
      min=0, max=100, step=1, per_story=False, page="style"),
    S("interface.background_blur", "Blur behind the text", "int", 0, "0 turns it off.", min=0, max=30, step=1, per_story=False, page="style"),
    S("interface.daily_backup", "Back up everything once a day", "bool", True,
      "All stories, characters, worlds and settings, in a quiet moment while the app runs. The last 7 days and 4 weeks are kept. Pictures and videos aren't in it.", per_story=False, page="storage"),
    S("interface.speech_colors", "Color each character's speech", "bool", True,
      "Quoted words take the color of whoever says them, the same as the border of their card.", per_story=False, page="style"),
    S("interface.key_do", "Shortcut for Do", "key", "alt+KeyZ", per_story=False),
    S("interface.key_say", "Shortcut for Say", "key", "alt+KeyX", per_story=False),
    S("interface.key_story", "Shortcut for Story", "key", "alt+KeyC", per_story=False),
    S("interface.key_continue", "Shortcut for Continue", "key", "alt+Space", "The narrator goes on by itself. What you have typed stays in the box.", per_story=False),
    S("interface.key_options", "Shortcut for Ideas", "key", "alt+KeyS", "Suggestions for what to do next.", per_story=False),
    S("interface.key_speak", "Shortcut for Speak to @", "key", "alt+KeyA", "Offers the people in the scene to speak to.", per_story=False),
    S("interface.key_retry", "Shortcut for Retry", "key", "alt+KeyQ", per_story=False),
    S("interface.key_undo", "Shortcut for Undo", "key", "alt+KeyW", per_story=False),
    S("interface.key_redo", "Shortcut for Redo", "key", "alt+KeyE", per_story=False),
    S("interface.key_picture", "Shortcut for Picture this scene", "key", "alt+KeyR", per_story=False),
    S("interface.key_video", "Shortcut for Video of this scene", "key", "alt+KeyT", per_story=False),
    S("interface.key_end", "Go to the end of the story", "key", "End",
      "While you type, it moves the cursor first and the story once the cursor is at the end.", per_story=False),
    S("interface.key_previous", "Go to the previous reply", "key", "PageUp", per_story=False),
    S("interface.key_next", "Go to the next reply", "key", "PageDown", "With Shift, both scroll by one screen.", per_story=False),
    S("interface.show_shortcuts", "Show the shortcut keys on the buttons", "bool", True, per_story=False),
    S("interface.bar_buttons", "Buttons in the top bar", "many", [v for v, _ in PANELS],
      "A panel without a button stays closed.", options=PANELS, per_story=False, added=("choices",)),
    S("interface.resources", "Button for the resources of this PC", "bool", True, "In the top bar, or under Info when there is no room. It shows the loaded models, the processor, the graphics card and the memory, and asks for them only while it is open.", per_story=False),
    S("interface.bar_info", "Show rules and model in the top bar", "bool", False, "They are always behind the Info button.", per_story=False),
    S("interface.so_far", "Show the story so far when you come back", "bool", True, "After six hours or more without a new reply. The Info button shows it at any time.", per_story=False),
    # --- voices --- (the keys of the older ones begin with "interface")
    S("voices.engine", "Read with", "choice", "windows", options=(("windows", "The voices of Windows: at once, without feeling"), ("natural", "Natural voices (IndexTTS-2): every character has their own")),
      help="Nothing leaves this PC. Natural voices need a ComfyUI with TTS-Audio-Suite; its folder is set below."),
    S("interface.read_new", "Read new replies aloud", "bool", False, "Every reply also has a button for it.", page="voices"),
    S("voices.what", "What is read", "choice", "all", options=(("all", "Everything"), ("speech", "Only what people say"), ("narration", "Only the narration"))),
    S("interface.read_speed", "Reading speed", "int", 100, "How fast the voices speak, in percent. Their pitch stays the same. Above 130 they can sound artificial, and natural voices may have to pause for the next sentence.", min=50, max=200, step=5, page="voices",
      options=(("50", "Very slow"), ("70", "Slow"), ("90", "A little slow"), ("100", "Usual"), ("105", "A little faster"), ("120", "Fast"), ("150", "Very fast"))),
    S("interface.read_volume", "Reading volume", "int", 100, "In percent.", min=5, max=100, step=5, page="voices"),
    S("interface.read_voice", "Narrator", "voice", "", "Reads everything that nobody says.", page="voices", heading="Who reads"),
    S("voices.narrator", "Narrator", "voice", "", "Reads everything that nobody says.", heading="Who reads"),
    S("interface.read_people", "Characters speak with their own voices", "bool", True, "Direct speech is read in the voice of whoever says it, and it stays theirs. You can choose another when you edit their card. Switched off, the narrator reads everything.", page="voices"),
    S("voices.make", "Make voices for new characters", "bool", True, "From what their card says, once they have spoken and nothing is being read. Until then they borrow a ready voice. Only while new replies are read aloud."),
    S("voices.emotion", "Speak with feeling", "bool", True, "The helper model notes for each quote whether it is said happily, angrily, sadly and so on."),
    S("voices.strength", "How strong the feelings are", "float", 0.8, "Above 0.8 a voice can sound distorted.", min=0, max=1, step=0.1),
    S("voices.care", "How sentences are made", "choice", "quick", heading="How they are made", options=(("quick", "Quickly"), ("careful", "Carefully: takes about three times as long"))),
    S("voices.card", "Voice model and story model", "choice", "turns", options=(("turns", "Take turns on the graphics card"), ("both", "Keep both loaded"))
      , help="Taking turns, both run at full speed, but the story model needs 12 to 14 seconds to come back after reading. Kept loaded, nothing switches, but part of the story model works in RAM: on an RTX 4090, replies took about three times as long.", per_story=False, heading="The graphics card"),
    S("voices.two", "Make two sentences at a time", "bool", True, "Only for careful reading while they take turns, and only with 16 GB of the card free. One at a time, careful reading has pauses between sentences; quick reading has none on an RTX 4090.", per_story=False),
    S("voices.comfy_folder", "ComfyUI folder for voices", "line", "",
      "One with TTS-Audio-Suite and the model IndexTTS-2. The app starts its own copy from here with separate settings and changes nothing in it. It ends after 30 minutes without reading.", per_story=False, heading="ComfyUI"),
    S("voices.comfy_url", "Use a ComfyUI that is already running", "line", "", "Its address on this PC, such as http://127.0.0.1:8190. Leave empty to let the app start its own copy.", per_story=False),
    S("interface.one_panel", "Only one panel in each column", "bool", False, "A panel you open with its button takes the place of the others in its column.", per_story=False),
    S("interface.scene_cards", "People in the scene", "choice", "tall", options=(
        ("tall", "Cards with portraits"), ("compact", "Compact list")), per_story=False),
    S("interface.mark_changes", "Mark what just changed on the cards", "bool", True, "Clothes, looks and conditions that changed in the newest reply.", per_story=False),
    S("interface.card_opens", "Open characters in the scene in", "choice", "bar", options=(
        ("bar", "The left bar"), ("window", "A window")), help="In the left bar, a click on the portrait opens the window.", per_story=False),
    S("interface.hp_numbers", "Show hit points as numbers on the cards", "bool", True, per_story=False),
    S("interface.place", "Show the current place", "choice", "bar", options=(
        ("bar", "In the top bar"), ("above", "Above the story"), ("hidden", "Not at all")), per_story=False),
    S("interface.place_conditions", "Show weather and time with the place", "bool", True, per_story=False),
    # Took the place of interface.changes, whose saved values are left behind on purpose: the log is the new default for everyone.
    S("interface.state_lines", "What changed and which cards were used", "choice", "log", options=(
        ("log", "Only in the log"), ("line", "One line under each reply that opens"), ("buttons", "Under each reply, with a button to undo each"),
        ("text", "Under each reply, as plain text")), help="The log keeps all of it either way. Problems always show under the reply.", per_story=False),
    S("interface.keep_prompts", "Keep what was sent to the model", "choice", "100", options=(
        ("20", "For the last 20 replies"), ("100", "For the last 100 replies"), ("all", "For every reply"), ("none", "Don't keep it")),
      help="Each reply in the log can show it word for word. It isn't part of an exported story.", per_story=False),
    S("interface.follow", "While a reply is written, scroll", "choice", "start", options=(
        ("start", "Until its beginning is at the top"), ("end", "To the end"), ("off", "Not at all")), was={True: "start", False: "off"},
      help="The key for the end of the story follows the text of that reply from then on.", per_story=False),
    S("interface.send_key", "Send with", "choice", "enter", options=(
        ("enter", "Enter (Shift+Enter for a new line)"), ("ctrl_enter", "Ctrl+Enter")), per_story=False),
    S("interface.inline_images", "Show images next to their entry", "bool", True, per_story=False),
)
BY_KEY = {s.key: s for s in ALL}

HOUSE = ("bonds.on", "bonds.pace", "bonds.romance", "bonds.events", "bonds.show", "writing.romance", "rules.d6_damage", "rules.d6_unskilled", "rules.cwn_injuries")  # settings a rule set itself works with


def describe() -> dict:
    return {
        "groups": [{"id": k, "label": v} for k, v in GROUPS.items() if any(s.group == k for s in ALL)],
        "settings": [{**{k: v for k, v in asdict(s).items() if k not in ("was", "added")}, "group": s.group} for s in ALL],
    }


def renewed(values: dict[str, Any]) -> dict[str, Any]:
    """Saved values, where a switch from an older version has become a choice, and a list from before a new option has it too."""
    out = {}
    for key, value in values.items():
        setting = BY_KEY.get(key)
        if setting and setting.was and isinstance(value, bool):
            value = setting.was[value]
        elif setting and setting.added and isinstance(value, list):
            value = [v for v, _ in setting.options if v in value or (v in setting.added and f"no-{v}" not in value)]
        out[key] = value
    return out


def check_changes(changes: dict[str, Any], for_story: bool) -> dict[str, Any]:
    """Validate {key: value}. For removing an override, callers use a separate list of keys."""
    out = {}
    for key, value in changes.items():
        setting = BY_KEY.get(key)
        if setting is None:
            raise ValueError(f"Unknown setting: {key}")
        if for_story and not setting.per_story:
            raise ValueError(f"{setting.label} can't be set per story.")
        if not for_story and setting.only_story:
            raise ValueError(f"{setting.label} can only be set in a story.")
        out[key] = setting.check(value)
    return out


class Values:
    """Effective settings for one story, or global ones."""

    def __init__(self, global_values: dict, story_values: dict | None = None):
        # Saved keys that no longer exist are ignored, so removing a setting can't break old data.
        self._values = {s.key: s.default for s in ALL}
        for layer in (global_values, story_values or {}):
            self._values.update({k: v for k, v in layer.items() if k in BY_KEY})

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def but(self, changes: dict[str, Any]) -> "Values":
        """The same, with a few chosen for one time."""
        return Values(self._values, changes)
