"""The declarations that own their CLI handlers and reference metadata."""

from .host_reads import COMMANDS as HOST_READS
from .input import COMMANDS as INPUT
from .observation import COMMANDS as OBSERVATION
from .status import COMMAND as STATUS
from .tap import COMMAND as TAP
from .up import COMMAND as UP

COMMANDS = (STATUS, TAP, UP, *HOST_READS, *OBSERVATION, *INPUT)
