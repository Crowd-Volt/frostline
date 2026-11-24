"""Declaration and handler for frostline up."""

from .host import Host
from .schema import Result
from .specs import UP as COMMAND
from .specs import UpArgs as UpArgs

__all__ = ["COMMAND", "UpArgs", "run"]


def run(args: UpArgs, host: Host) -> Result:
    from argparse import Namespace
    from dataclasses import fields

    values = {item.name: getattr(args, item.name) for item in fields(args)}
    from . import up_effects

    return up_effects.execute(
        Namespace(
            **{
                name: list(value) if isinstance(value, tuple) else value
                for name, value in values.items()
            }
        ),
        host,
    )
