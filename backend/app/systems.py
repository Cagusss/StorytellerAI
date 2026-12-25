"""The rule sets that play a whole round by themselves, once a character is built by them. Each is a module with the same
functions (five/play.py, pf/play.py, d6/play.py, cwn/play.py); the rest of the app asks here instead of naming one."""
from types import ModuleType

from .cwn import draft as cwn_drafts
from .cwn import play as cwn
from .d6 import draft as d6_drafts
from .d6 import play as d6
from .five import draft as five_drafts
from .five import play as five
from .pf import draft as pf_drafts
from .pf import play as pf

ENGINES: dict[str, ModuleType] = {"dnd5e": five, "pf2e": pf, "opend6": d6, "cwn": cwn}
DRAFTS: dict[str, ModuleType] = {"dnd5e": five_drafts, "pf2e": pf_drafts, "opend6": d6_drafts, "cwn": cwn_drafts}  # making and changing characters


def engine(world) -> ModuleType:
    return ENGINES[world.rules_mode]


def built(world) -> bool:
    """Is the player's character made by rules that the app plays?"""
    return world.rules_mode in ENGINES and engine(world).known(world.current_sheet)
