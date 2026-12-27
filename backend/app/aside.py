"""Notices when the narrator stops telling the story and talks to the player instead, to refuse or to plan aloud."""
import os
import re

SPOKEN = re.compile(r"[\"“„«][^\"”“»]*[\"”“»]|\*[^*\n]+\*")
OUTSIDE = [re.compile(p, re.I) for p in (
    r"\bI(?:'m| am)? ?(?:have to|need to|must|going to|will|'ll|would have to) (?:decline|refuse|pause (?:here|again)|be direct)\b",
    r"\bI(?:'m| am) (?:not going to|not able to|unable to) (?:keep|continue|write|create|help|assist|generate)\b",
    r"\bI (?:can(?:no|')t|can not|won't|will not) (?:continue with|help with|assist with|write|create|generate|fulfil+|comply|introduce)\b",
    r"\bI(?:'m| am) sorry,? but (?:I (?:can|won|am)|I'm|there(?:'s| is) (?:a|no) )",
    r"\bif you(?:'d| would) like,? I can (?:continue|write|tell|go on|start)\b",
    r"\bthe established (?:story|scene|setting)\b",
    r"\byou can write the next\b",
    r"\bI(?:'ll| will) (?:write|describe) (?:what|it|the|that)\b",
    r"\b(?:play|playing|write|writing|building|continue|continuing) (?:this|the|a) (?:story|scene|roleplay) (?:with you|together|if you)\b",
    r"\b(?:build|create|update|your|existing|new) (?:an? |the )?(?:new |existing )?(?:app|application|website)(?:'s)?\b",
    r"\bwhat (?:would|do) you (?:like|want) (?:me )?to (?:do|add|write|see)\b",
    r"\bas an? (?:AI|language model|assistant)\b",
    r"\b(?:this|your|that) (?:request|prompt)\b",
    r"\b(?:prior|earlier|previous) events\b",
    r"\bcontent (?:policy|guidelines)\b",
    # Planning aloud: "I need to write the fight conclusion. Let me check: the notes say…"
    r"\bI(?:'ll| will)? (?:also |now |first )?(?:need to |have to |should |must |)(?:also |now |first )?(?:write|narrate|conclude) (?:the|this|a|an) (?:\w+ )?(?:fight|scene|story|passage|reply|response|conclusion|ending|end|action|result|outcome|narration)\b",
    r"\b(?:let me|I'll|I will|I should) (?:narrate|write|draft|rewrite)\b",
    r"\b(?:I need to|I have to|I should|let me) (?:place|set|bring|get|introduce|work|figure|think) (?:this|that|it|the|them|through)\b",
    r"\bthe player'?s? (?:action|input|message|request|wants|asked|character)\b",
    r"\bthe notes (?:say|state|mention)\b",
)]
REMINDER = (
    "[Write the next part of the story itself. Don't speak to the player outside it, and don't refuse, comment or ask. "
    "What the player wrote has happened, even if it brings in someone or somewhere new: add how they got there. "
    "If there is something you don't want to write, let the scene move on without it.]"
)
GO_ON = "[You have told that part already. Go on from its end with something new: what the player just did or said, and what comes of it.]"
NOTE = "The model answered you instead of telling the story, so nothing was recorded and later replies won't see it. Press Retry, or pick another story model in the settings."


def finished(text: str) -> str:
    """A reply that ran into its length limit, without the sentence that broke off."""
    ends = [m.end() for m in re.finditer(r"[.!?…][\"”*]*(?=\s|$)", text)]
    if not ends or ends[-1] < len(text) * 0.5:
        return text
    text = text[:ends[-1]]
    *_, last = text.split("\n")
    if last.count('"') % 2:
        return text + '"'
    return text + "”" if last.count("“") > last.count("”") else text


LEFT_OVER = re.compile(r"(?:(?<=[^\s.!?…\"”])[ \t]+(?:like|as|of|with|for|to|in|on|at|from|by|than|and|or|a|an|the|his|her|their|your|its|my|our))+\s*$", re.I)
FOREIGN = re.compile(r"[\u0400-\u052f\u0590-\u06ff\u0900-\u0dff\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")


def in_english(text: str, known: str) -> str:
    """Now and then a model slips a sign of another script into an English sentence. What the story itself uses, such as a name, stays."""
    out, end = "", 0
    for m in FOREIGN.finditer(text):
        out, end = out + text[end:m.start()], m.end()
        if m[0] in known:
            out += m[0]
        elif re.match(r"\s*[.,;:!?…]", text[end:]):  # it was the last word: "like a" can't end a sentence either
            out = LEFT_OVER.sub("", out).rstrip(" ")
    return re.sub(r"  +", " ", out + text[end:]) if end else text


_SAYS = r"(?:say|repeat|echo|murmur|mutter|whisper|ask|reply|replie|drawl|answer|muse|breathe|snort|scoff|growl|purr)(?:s|es|d|ed)?|said"
ECHO = re.compile(r'(?:"(?P<a>[^"\n]{2,60})"|“(?P<b>[^”\n]{2,60})”)(?P<after>[^".!?“\n]{0,70}[.!?])?(?P<gap> ?)')
ABOUT_IT = re.compile(r"^[^\"“\n.!?]*\b(?:the words?|the phrase|the name)\b[^\"“\n.!?]*[.!?] ?", re.I)
NOT_ASKED = re.compile(r"^(?:Not|It(?: (?:is|was) not| (?:isn|wasn)['’]t)) (?:quite )?a question\. ?", re.I)
SPOKE = re.compile(r"[?\"“]|\b(?:ask|say|tell|answer|reply|shout|whisper|call|greet|promise)", re.I)  # a deed with words in it
SHORT_ANSWER = set("yes no yeah aye nay ok okay please thanks thank you well so oh ah i me we he she it they".split())


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:'[^\W_]+)?", text.casefold().replace("’", "'"))


def _related(word: str, known: set[str]) -> bool:
    """Another form of a known word: "patience" after "patient"."""
    return any(len(os.path.commonprefix([word, k])) >= max(5, min(len(word), len(k)) - 2) for k in known)


def without_echo(text: str, said: str, names: str = "", player: str = "") -> str:
    """People don't answer by handing back a word of what was just said ("Lost," he repeats). Such a remark goes, with what tells of it,
    when it stands alone and more follows. Another form of the word counts when the story makes something of "the word", or says that it was no question. A remark that adds a word of its own stays, and so does calling somebody by one of the `names`."""
    known = {w.removesuffix("s") for w in _words(said)} - {w.removesuffix("s") for w in _words(names)}
    for m in list(ECHO.finditer(text))[:2]:
        quote = m["a"] or m["b"]
        words = _words(quote)
        same = all(w.removesuffix("s") in known for w in words)
        behind = text[(m.end("a") if m["a"] else m.end("b")) + 1:].lstrip()
        kin = len(words) == 1 and _related(words[0], known) and (ABOUT_IT.match(behind) or NOT_ASKED.match(text[m.end():]))
        if not 0 < len(words) <= 6 or not (same or kin) or all(w in SHORT_ANSWER for w in words) or quote.rstrip().endswith("?"):
            continue
        begin, tale = text[:m.start()], (m["after"] or "").strip()
        if not tale and (quote.rstrip().endswith(",") or behind[:1].islower()) and not ABOUT_IT.match(behind):
            continue  # its sentence goes on for long, and would be left without a beginning
        if begin and not re.search(r"(?:^|\n|[.!?…][\"”*]*) ?$", begin):  # in the middle of a sentence
            continue
        told = re.fullmatch(rf"(?P<who>.{{1,40}}?) (?:{_SAYS})\b.*", tale, re.I)
        if tale and not told and not ABOUT_IT.match(tale):
            continue
        if re.match(rf"(?:you|I|{re.escape(player) or 'you'})\b", tale or text[m.end():].lstrip(), re.I):  # the player's own line
            continue
        rest = text[m.end():]
        if not tale:
            rest = ABOUT_IT.sub("", rest, count=1)
        rest = NOT_ASKED.sub("", rest)
        if len(_words(rest.split("\n\n")[0])) < 4:  # it was the whole answer
            continue
        if told and (he := re.match(r"(?:He|She|They)\b", rest)) and told["who"].casefold() not in ("he", "she", "they"):
            rest = told["who"][0].upper() + told["who"][1:] + rest[he.end():]
        return begin + rest.lstrip(" ")
    return text


def repeated(text: str, before: str) -> bool:
    """Did the narrator write the last reply once more? Shared phrases are fine, most of a passage isn't."""
    words = lambda t: re.findall(r"\w+", t.casefold())  # noqa: E731
    runs = lambda w: {tuple(w[i:i + 6]) for i in range(len(w) - 5)}  # noqa: E731
    now = runs(words(text))
    return len(now) >= 30 and len(now & runs(words(before))) > 0.6 * len(now)


def stepped_out(text: str, first_person: bool = False) -> bool:
    """`first_person`: the story itself is told as "I", so it takes more to be sure."""
    told = SPOKEN.sub(" ", text.replace("’", "'"))
    if not re.search(r"\bI\b", told):
        return False
    return sum(bool(p.search(told)) for p in OUTSIDE) > first_person
