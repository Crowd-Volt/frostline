"""The declarations that own their CLI handlers and reference metadata."""

from . import specs

COMMANDS = (
    specs.STATUS,
    specs.TAP,
    specs.UP,
    specs.LIVE,
    specs.SCENE,
    *specs.HOST_READS_COMMANDS,
    *specs.OBSERVATION_COMMANDS,
    *specs.INPUT_COMMANDS,
    *specs.CONDITIONS_COMMANDS,
    *specs.LOGS_COMMANDS,
    *specs.REPORT_COMMANDS,
    *specs.AUTOPSY_COMMANDS,
    *specs.LIFECYCLE_COMMANDS,
    *specs.CAPTURE_COMMANDS,
    *specs.FLOWS_COMMANDS,
)
