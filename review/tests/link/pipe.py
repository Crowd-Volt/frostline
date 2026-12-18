#!/usr/bin/env python3
"""pipe.py FROM TO: a plain forward, as `ssh -L` is: it takes what one side sends whatever the other has taken. FROM and TO are
HOST:PORT or a unix socket's path"""
import os
import socket
import sys
import threading


def copy(a, b):
    try:
        while d := a.recv(1 << 16):
            b.sendall(d)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def place(at):
    """(family, address)"""
    return (socket.AF_UNIX, at) if '/' in at else (socket.AF_INET, (at.rsplit(':', 1)[0], int(at.rsplit(':', 1)[1])))


family, address = place(sys.argv[1])
srv = socket.socket(family)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
if family == socket.AF_UNIX and os.path.exists(address):
    os.unlink(address)
srv.bind(address)
srv.listen(64)
while True:
    c, _ = srv.accept()
    family, address = place(sys.argv[2])
    u = socket.socket(family)
    try:
        u.connect(address)
    except OSError:
        c.close()
        continue
    for s in (c, u):
        if s.family == socket.AF_INET:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    threading.Thread(target=copy, args=(c, u), daemon=True).start()
    threading.Thread(target=copy, args=(u, c), daemon=True).start()
