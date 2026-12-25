"""Dice codes such as 3D+1, kept as pips: three pips are one die. One die of every roll is wild."""
import re

from ..five.dice import Tape

CODE = re.compile(r"(\d+)\s*D(?!\w)(?:\s*\+\s*(\d))?", re.I)


def pips(text) -> int:
    """ "3D+1" is 10. Numbers are pips already."""
    if isinstance(text, (int, float)):
        return int(text)
    m = CODE.search(str(text or ""))
    return int(m[1]) * 3 + int(m[2] or 0) if m else 0


def code(n: int) -> str:
    n = max(0, n)
    return f"{n // 3}D" + (f"+{n % 3}" if n % 3 else "")


def passive(n: int) -> int:
    """What someone gets who doesn't roll: twice the dice, and the pips."""
    return n // 3 * 2 + n % 3


def throw(tape: Tape, n: int, extra: int = 0) -> dict:
    """Rolls `n` pips. `extra`: further wild dice bought with Character Points, on which a 1 is only a 1."""
    count, rest = n // 3, max(0, n) % 3
    if count < 1 and not extra:
        return {"dice": [], "wild": [], "total": rest, "slip": False, "code": code(n)}
    plain = [tape.d(6) for _ in range(count - 1)]
    wild = explode(tape) if count else []
    bought = [explode(tape) for _ in range(extra)]
    slip = bool(wild) and wild[0] == 1
    total = sum(plain) + sum(wild) + sum(map(sum, bought)) + rest
    if slip:  # the wild die and the best other one don't count
        total -= 1 + max(plain, default=0)
    return {"dice": plain, "wild": wild, "bought": [sum(b) for b in bought], "total": max(0, total), "slip": slip, "code": code(n)}


def explode(tape: Tape) -> list[int]:
    out = [tape.d(6)]
    while out[-1] == 6 and len(out) < 12:
        out.append(tape.d(6))
    return out
