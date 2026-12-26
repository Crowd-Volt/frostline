"""A stand-in for the namespace service's forward lease, for the agent's unit tests: a plain listener on the device's own address (the
real one is on a high port behind a DNAT rule, which a test cannot make without root) and a control
channel that answers the agent's `R` (activate) with `{}` and any unit line with `{}`. The real lease (root, SO_MARK, nft) is proved on a
lab and by test_fwlease.py."""

import os
import socket
import threading
from types import ModuleType


def install(module: ModuleType) -> None:
    """Replace `module.lease` (frostline_forward.lease) with the stand-in. It listens on 127.200.x.y for the device's own 127.100.x.y:
    where Frostline is installed its guard (frostline_forward_lease.DEV_RANGE) refuses every connection into 127.100 to 127.199 that no
    real lease admitted, so six tests failed on every contributor's machine that also runs phones (12-23)."""

    def lease(spec: dict, device: str | None) -> tuple[socket.socket, socket.socket]:
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        own = module.device_address(0, os.getuid(), device)
        listener.bind((own.replace("127.100.", "127.200.", 1), int(spec["port"])))
        listener.listen(64)
        agent_end, service_end = socket.socketpair()

        def service() -> None:
            try:
                if service_end.recv(1) == b"R":
                    service_end.sendall(b"{}\n")
                while service_end.recv(256):
                    service_end.sendall(b"{}\n")
            except OSError:
                pass

        threading.Thread(target=service, daemon=True).start()
        return listener, agent_end

    vars(module)["lease"] = lease
