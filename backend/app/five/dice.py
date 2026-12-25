"""Dice, and the small formulas used in rules packs, such as "(1+slot)d8+spell" or "2 if level<10 else 4"."""
import ast
import operator
import random
import re
from functools import lru_cache


class Tape:
    """Dice that remember. Playing the same tape again gives the same result, which is what Retry needs."""

    def __init__(self, rng: random.Random, recorded: list[list[int]] | None = None):
        self.rng = rng
        self.old = list(recorded or [])
        self.rolled: list[list[int]] = []

    def d(self, sides: int) -> int:
        sides = max(1, int(sides))
        # Something changed by hand since: the rest of the old tape no longer fits.
        if self.old and self.old[0][0] != sides:
            self.old.clear()
        value = self.old.pop(0)[1] if self.old else self.rng.randint(1, sides)
        self.rolled.append([sides, value])
        return value


class Roll(list):
    """The single dice behind a total, for showing."""


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.FloorDiv: operator.floordiv, ast.Div: operator.truediv,
        ast.USub: operator.neg, ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Lt: operator.lt, ast.LtE: operator.le, ast.Eq: operator.eq, ast.NotEq: operator.ne,
        ast.In: lambda a, b: a in b}


def _close(text: str, start: int) -> int:
    depth = 0
    for i in range(start, len(text)):
        depth += (text[i] == "(") - (text[i] == ")")
        if depth == 0:
            return i
    raise ValueError(f"Unbalanced formula: {text}")


@lru_cache(maxsize=4096)
def parse(formula: str) -> ast.Expression:
    """Turns "XdY" into D(X, Y), where X and Y are numbers or brackets, and checks that nothing else is in there."""
    text, i = str(formula).strip(), 0
    while m := re.compile(r"(?<![A-Za-z_0-9])(\d+|\()").search(text, i):
        start = m.start()
        end = _close(text, start) + 1 if text[start] == "(" else m.end()
        after = re.match(r"d(\d+|\()", text[end:])
        if not after:
            i = start + 1 if text[start] == "(" else end
            continue
        side = end + 1
        last = _close(text, side) + 1 if text[side] == "(" else end + after.end()
        text = f"{text[:start]}D({text[start:end]},{text[side:last]}){text[last:]}"
        i = start + 2
    tree = ast.parse(text, mode="eval")
    for n in ast.walk(tree):
        if not isinstance(n, (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Compare, ast.BoolOp, ast.IfExp, ast.Call, ast.Name, ast.Constant, ast.Tuple,
                              ast.Load, ast.operator, ast.unaryop, ast.cmpop, ast.boolop)) or (isinstance(n, ast.Call) and not (isinstance(n.func, ast.Name) and n.func.id in ("D", "max", "min"))):
            raise ValueError(f"Not allowed in a formula: {formula}")
    return tree


def names(formula: str) -> set[str]:
    return {n.id for n in ast.walk(parse(formula)) if isinstance(n, ast.Name)} - {"D", "max", "min"}


def value(formula, env: dict, dice=None) -> int:
    """`dice(count, sides)` returns the sum of a throw; without it, formulas with dice give their average."""
    if isinstance(formula, (int, float)):
        return int(formula)

    def go(n):
        match n:
            case ast.Expression():
                return go(n.body)
            case ast.Constant():
                return n.value
            case ast.Name():
                return env[n.id]
            case ast.Tuple():
                return tuple(go(x) for x in n.elts)
            case ast.UnaryOp():
                return _OPS[type(n.op)](go(n.operand))
            case ast.BinOp():
                return _OPS[type(n.op)](go(n.left), go(n.right))
            case ast.BoolOp():
                parts = [go(x) for x in n.values]
                return all(parts) if isinstance(n.op, ast.And) else any(parts)
            case ast.Compare():
                return _OPS[type(n.ops[0])](go(n.left), go(n.comparators[0]))
            case ast.IfExp():
                return go(n.body) if go(n.test) else go(n.orelse)
            case ast.Call():
                args = [go(a) for a in n.args]
                if n.func.id != "D":
                    return {"max": max, "min": min}[n.func.id](args)
                count, sides = int(args[0]), int(args[1])
                if count <= 0 or sides <= 0:
                    return 0
                return dice(count, sides) if dice else count * (sides + 1) / 2
        raise ValueError(f"Bad formula: {formula}")

    result = go(parse(str(formula)))
    return result if isinstance(result, float) and 0 < result < 1 else int(result)


def most(formula, env: dict) -> int:
    """The highest it can come to."""
    return value(formula, env, lambda n, s: n * s)


def show(formula, env: dict) -> str:
    """Readable, with the numbers filled in: "(1+slot)d8+spell" becomes "3d8+4"."""
    thrown: list[str] = []

    def note(n, s):
        thrown.append(f"{n}d{s}")
        return 0

    flat = value(formula, env, note)
    return "+".join(thrown) + (f"{flat:+d}" if flat and thrown else "" if thrown else str(flat))
