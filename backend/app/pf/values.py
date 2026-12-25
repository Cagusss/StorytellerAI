"""The small language in the rules data: numbers such as "ternary(gte(@actor.level,5),2,1)" and conditions such as
{"or": ["item:trait:agile", {"gte": ["self:level", 5]}]}. What isn't known counts as zero, or as not so."""
import re
from collections.abc import Callable
from functools import lru_cache
from math import ceil, floor

TOKEN = re.compile(r"\s*(?:(@[A-Za-z_][\w.\-|]*)|(\d+d\d+)|(\d+(?:\.\d+)?)|([A-Za-z_][\w.\-:]*)|(\S))")
FUNCTIONS = {
    "ternary": lambda a, b, c: b if a else c, "gte": lambda a, b: a >= b, "gt": lambda a, b: a > b, "lte": lambda a, b: a <= b, "lt": lambda a, b: a < b, "eq": lambda a, b: a == b, "ne": lambda a, b: a != b,
    "floor": floor, "ceil": ceil, "min": min, "max": max, "abs": abs, "btwn": lambda a, b, c: b <= a <= c, "clamp": lambda a, b, c: sorted((a, b, c))[1], "and": lambda *a: all(a), "or": lambda *a: any(a), "not": lambda a: not a, "round": round,
}


@lru_cache(maxsize=8192)
def _tokens(text: str) -> tuple:
    return tuple((m.lastindex, m[m.lastindex]) for m in TOKEN.finditer(text))


def number(formula, look: Callable[[str], object], dice: Callable[[int, int], int] | None = None):
    """`look` answers what an @path stands for. Without `dice`, dice give their average."""
    if isinstance(formula, (int, float)) and not isinstance(formula, bool):
        return formula
    if not isinstance(formula, str):
        return 0
    tokens, at = _tokens(formula), 0

    def take(expected: str = ""):
        nonlocal at
        token = tokens[at] if at < len(tokens) else (0, "")
        if expected and token[1] != expected:
            raise ValueError(f"Bad formula: {formula}")
        at += 1
        return token

    def peek() -> str:
        return tokens[at][1] if at < len(tokens) else ""

    def num(x):
        return x if isinstance(x, (int, float)) else 0

    def throw(n, sides):
        n, sides = int(num(n)), int(num(sides))
        return 0 if n <= 0 or sides <= 0 else dice(n, sides) if dice else n * (sides + 1) / 2

    def total():
        x = product()
        while peek() in ("+", "-"):
            x = num(x) + num(product()) if take()[1] == "+" else num(x) - num(product())
        return x

    def product():
        x = one()
        while peek() in ("*", "/"):
            if take()[1] == "*":
                x = num(x) * num(one())
            else:
                x = num(x) / (num(one()) or 1)
        return x

    def one():
        kind, text = take()
        if text == "-":
            return -num(one())
        if text == "+":
            return one()
        if text in ("(", "{"):
            x = total()
            take(")" if text == "(" else "}")
        elif kind == 1:
            x = look(text[1:])
        elif kind == 2:
            n, sides = text.split("d")
            return throw(int(n), int(sides))
        elif kind == 3:
            x = float(text) if "." in text else int(text)
        elif kind == 4 and peek() == "(":
            take("(")
            args = []
            while peek() != ")":
                args.append(total())
                if peek() == ",":
                    take()
            take(")")
            if text == "when":
                return ("when", args[0], args[1])
            if text == "match":
                return next((a[2] if isinstance(a, tuple) else a for a in args if not isinstance(a, tuple) or a[1]), 0)
            if text not in FUNCTIONS:
                raise ValueError(f"Bad formula: {formula}")
            x = FUNCTIONS[text](*(a if text in ("eq", "ne", "ternary") else num(a) if not isinstance(a, bool) else a for a in args))
        elif kind == 4:
            x = text
        else:
            raise ValueError(f"Bad formula: {formula}")
        if m := re.fullmatch(r"d(\d*)", peek()):  # (1 + level)d6
            take()
            return throw(x, int(m[1]) if m[1] else one())
        return x

    result = total()
    if at < len(tokens):
        raise ValueError(f"Bad formula: {formula}")
    return result


def show(formula, look) -> str:
    """The dice of a formula with the numbers filled in, such as 3d6+4."""
    thrown: list[str] = []
    rest = number(formula, look, lambda n, s: thrown.append(f"{n}d{s}") or 0)
    flat = int(rest) if isinstance(rest, (int, float)) else 0
    return "+".join(thrown) + (f"{flat:+d}" if flat and thrown else "" if thrown else str(flat))


COMPARE = {"gte": lambda a, b: a >= b, "gt": lambda a, b: a > b, "lte": lambda a, b: a <= b, "lt": lambda a, b: a < b, "eq": lambda a, b: a == b}


def holds(rule, facts: set[str]) -> bool:
    """Whether a condition is met. `facts` are strings such as "item:trait:agile" and "self:level:5"."""
    if rule is None or rule == []:
        return True
    if isinstance(rule, str):
        return rule in facts
    if isinstance(rule, list):
        return all(holds(r, facts) for r in rule)
    for name, inner in rule.items():
        if name in COMPARE:
            if name == "eq" and str(inner[0]) == str(inner[1]):
                continue
            left, right = (_amount(x, facts) for x in inner)
            if left is None or right is None or not COMPARE[name](left, right):
                return False
        elif not {"and": lambda: all(holds(r, facts) for r in inner), "or": lambda: any(holds(r, facts) for r in inner), "not": lambda: not holds(inner, facts),
                  "nor": lambda: not any(holds(r, facts) for r in inner), "nand": lambda: not all(holds(r, facts) for r in inner), "xor": lambda: sum(holds(r, facts) for r in inner) == 1,
                  "if": lambda: True, "then": lambda: not holds(rule.get("if"), facts) or holds(inner, facts)}.get(name, lambda: False)():
            return False
    return True


def _amount(x, facts: set[str]):
    if isinstance(x, (int, float)):
        return x
    if str(x).lstrip("-").isdigit():
        return int(x)
    start = f"{x}:"
    found = [int(f[len(start):]) for f in facts if f.startswith(start) and f[len(start):].lstrip("-").isdigit()]
    return max(found, default=0)
