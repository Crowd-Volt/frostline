"""Declaration and handler for frostline up."""

from .host import Host
from .launch_specs import UP as COMMAND
from .launch_specs import UpArgs as UpArgs
from .schema import Result

__all__ = ["COMMAND", "UpArgs", "run"]


def run(args: UpArgs, host: Host) -> Result:
    from argparse import Namespace
    from dataclasses import fields

    if getattr(host, "INSTALLED", False) and getattr(args, "dev_overlay", None) is None:
        # the installed `up` is the Go core's; this is the lab route's (the checkout's own launcher, until run.py is Go) and
        # the developer's `--dev-overlay` launch, which the overlay's own admission holds to a direct local foreground one
        from .host_reads import served_by_core

        return served_by_core(args, host)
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
