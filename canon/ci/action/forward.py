#!/usr/bin/env python3
"""Let the preview's app reach servers on this runner: PORT at the device's end, carried to 127.0.0.1:PORT here.

    forward.py --device NAME --ready FILE PORT [PORT ...]

A device has its own loopback, so an app that asks for http://localhost:3000 does not find the backend the job started.
The kit's `_forward-agent` is the device's end of a forward (what `frostline net forward` and `rn up --forward` use); this
is the other end, for a job that has no laptop client: one agent per port, each connection dialled to 127.0.0.1:PORT.
The app reaches a port at the device's own address (`frostline --device NAME net status`), and at its localhost where the kit
can map that: kit 0.2.0's agent ends as soon as it mapped it, and is then started once more for the address alone.

Start it once the device is up: a forward serves one session of the device, which a flow's `launchApp` keeps. FILE gets one JSON
line when every port is up: ok, address, localhost, message. Then it runs until SIGTERM, or ends with status 1 when a forward
does."""
import argparse
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

HELLO, OPEN, OPENED, FAIL, DATA, EOF, CLOSE, PING, PONG, EVENT, BYE = range(1, 12)   # frostline_forward.py's frames
HDR = struct.Struct('>BII')
CHUNK = 64 * 1024
MAX_PAYLOAD = 256 * 1024
PING_S = 15
LIVES_S = 1   # an agent that has mapped its port and is still there after this long stays


class Forward:
    """one agent of one port: its frames on its stdin and stdout, and a socket per connection the app opens"""

    def __init__(self, port, argv):
        self.localhost, self.address = '--localhost' in argv, None
        self.port, self.socks, self.half, self.lock = port, {}, set(), threading.Lock()
        self.mapped, self.why, self.settled, self.ended = False, None, threading.Event(), threading.Event()
        self.bye = 'ended'
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        threading.Thread(target=self.read, daemon=True).start()
        threading.Thread(target=self.ping, daemon=True).start()

    def send(self, typ, conn=0, payload=b''):
        with self.lock:
            self.process.stdin.write(HDR.pack(typ, conn, len(payload)) + payload)
            self.process.stdin.flush()

    def ping(self):
        while self.process.poll() is None:
            time.sleep(PING_S)
            try:
                self.send(PING)
            except (OSError, ValueError):
                return

    def settle(self, mapped, why):
        self.mapped, self.why = mapped, why
        self.settled.set()

    def read(self):
        out = self.process.stdout
        while len(head := out.read(HDR.size)) == HDR.size:
            typ, conn, size = HDR.unpack(head)
            if size > MAX_PAYLOAD:
                break
            payload = out.read(size) if size else b''
            if typ in (HELLO, EVENT, BYE):
                self.word(typ, json.loads(payload or b'{}'))
            elif typ == OPEN:
                threading.Thread(target=self.carry, args=(conn,), daemon=True).start()
            elif typ in (DATA, EOF, CLOSE):
                self.deliver(typ, conn, payload)
        if not self.settled.is_set():
            self.settle(False, 'the forward agent ended')
        for conn in list(self.socks):
            self.drop(conn)
        self.ended.set()

    def word(self, typ, said):
        if typ == BYE:
            self.bye = said.get('message') or said.get('reason') or 'ended'
            if not self.settled.is_set():
                self.settle(False, self.bye)
            return
        if typ == HELLO:
            self.address = said.get('address')
            if not self.localhost:
                self.settle(True, None)
                return
        if typ == HELLO or said.get('event') == 'localhost':
            mapped = said.get('localhost_mapped') if typ == HELLO else said.get('mapped')
            why = said.get('localhost_why') if typ == HELLO else said.get('why')
            if mapped or why:
                self.settle(bool(mapped), why)

    def carry(self, conn):
        try:
            sock = socket.create_connection(('127.0.0.1', self.port), timeout=10)
        except OSError:
            self.send(FAIL, conn)
            return
        sock.settimeout(None)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.socks[conn] = sock
        try:
            self.send(OPENED, conn)
            while data := sock.recv(CHUNK):
                self.send(DATA, conn, data)
            self.send(EOF, conn)
            self.end_half(conn)
        except (OSError, ValueError):
            self.drop(conn)

    def deliver(self, typ, conn, payload):
        sock = self.socks.get(conn)
        if sock is None:
            return
        try:
            if typ == DATA:
                sock.sendall(payload)
            elif typ == EOF:
                sock.shutdown(socket.SHUT_WR)
                self.end_half(conn)
            else:
                self.drop(conn)
        except OSError:
            self.drop(conn)

    def end_half(self, conn):
        """one side has finished sending; when both have, the connection is over"""
        with self.lock:
            over = conn in self.half
            self.half.add(conn)
        if over:
            self.drop(conn)

    def drop(self, conn):
        sock = self.socks.pop(conn, None)
        self.half.discard(conn)
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)   # close alone leaves the connection up while carry() waits in recv
        except OSError:
            pass
        sock.close()

    def stop(self):
        try:
            self.send(BYE)
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def start(a, localhost):
    """one agent per port, once each is up or refused"""
    forwards = [Forward(p, [a.frostline, '--device', a.device, '_forward-agent', '--id', 'preview-%d' % p, '--port', str(p),
                            *(['--localhost'] if localhost else [])]) for p in dict.fromkeys(a.ports)]
    deadline = time.monotonic() + a.timeout
    for f in forwards:
        f.settled.wait(max(0, deadline - time.monotonic()))
    return forwards


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--device', required=True)
    ap.add_argument('--ready', required=True)
    ap.add_argument('--timeout', type=float, default=60)
    ap.add_argument('--frostline', default='frostline')
    ap.add_argument('ports', nargs='+', type=int)
    a = ap.parse_args()
    ending = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: ending.set())
    localhost, forwards = True, start(a, True)
    if all(f.mapped for f in forwards):
        ending.wait(LIVES_S)
        if any(f.ended.is_set() and f.bye == 'stopped' for f in forwards):   # kit 0.2.0
            for f in forwards:
                f.stop()
            localhost, forwards = False, start(a, False)
    bad = ['port %d: %s' % (f.port, f.why or 'no answer in %g s' % a.timeout) for f in forwards if not f.mapped]
    line = json.dumps({'ok': not bad, 'ports': a.ports, 'address': next((f.address for f in forwards if f.address), None),
                       'localhost': localhost and not bad, 'message': '; '.join(bad)})
    with open(a.ready + '.part', 'w') as out:
        out.write(line + '\n')
    os.replace(a.ready + '.part', a.ready)
    print(line, flush=True)
    while not bad and not ending.wait(0.2):
        bad = ['port %d: %s' % (f.port, f.bye) for f in forwards if f.ended.is_set()]
        if bad:
            print('the forward ended: ' + '; '.join(bad), flush=True)
    for f in forwards:
        f.stop()
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
