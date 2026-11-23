"""The declarations that own their CLI handlers and reference metadata."""

from .status import COMMAND as STATUS
from .tap import COMMAND as TAP
from .up import COMMAND as UP

COMMANDS = (STATUS, TAP, UP)
