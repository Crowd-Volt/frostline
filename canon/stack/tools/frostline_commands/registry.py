"""The declarations that own their CLI handlers and reference metadata."""

from .capture import COMMANDS as CAPTURE
from .conditions import COMMANDS as CONDITIONS
from .flows import COMMANDS as FLOWS
from .host_reads import COMMANDS as HOST_READS
from .input import COMMANDS as INPUT
from .lifecycle import COMMANDS as LIFECYCLE
from .logs import COMMANDS as LOGS
from .observation import COMMANDS as OBSERVATION
from .status import COMMAND as STATUS
from .tap import COMMAND as TAP
from .up import COMMAND as UP

COMMANDS = (
    STATUS,
    TAP,
    UP,
    *HOST_READS,
    *OBSERVATION,
    *INPUT,
    *CONDITIONS,
    *LOGS,
    *LIFECYCLE,
    *CAPTURE,
    *FLOWS,
)
