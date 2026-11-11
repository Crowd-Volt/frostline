#!/usr/bin/env python3
"""lab 4 L4-0144: a byte-level TLS front for a loopback fixture server (generic: HTTP, keep-alive and websockets pass through).

  tlsfront.py WORK UPSTREAM_PORT (--port N | --fd 3)

Terminates TLS with the fixture's lab certificate (WORK/server.pem + WORK/server.key, from labca.make) on 127.0.0.1:N, or on an
already-listening socket passed as fd 3 (bindlow, for port 443), and relays each connection's bytes to 127.0.0.1:UPSTREAM_PORT.
Nothing is logged except connection counts (WORK/front.json, rewritten every 5 s)."""
import argparse
import asyncio
import json
import socket
import ssl
import time

STATS = {'connections': 0, 'open': 0, 'tls_errors': 0, 'upstream_errors': 0}


async def pump(r, w):
    try:
        while True:
            b = await r.read(65536)
            if not b:
                break
            w.write(b)
            await w.drain()
    except (ConnectionError, OSError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            w.close()
        except (ConnectionError, OSError):
            pass


async def handle(cr, cw, upstream):
    STATS['connections'] += 1
    STATS['open'] += 1
    try:
        try:
            ur, uw = await asyncio.open_connection('127.0.0.1', upstream)
        except OSError:
            STATS['upstream_errors'] += 1
            cw.close()
            return
        await asyncio.gather(pump(cr, uw), pump(ur, cw))
    finally:
        STATS['open'] -= 1


async def stats(work):
    while True:
        try:
            with open(work + '/front.json', 'w') as f:
                json.dump(dict(STATS, t=time.time()), f)
        except OSError:
            pass
        await asyncio.sleep(5)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('work')
    ap.add_argument('upstream', type=int)
    ap.add_argument('--port', type=int)
    ap.add_argument('--fd', type=int)
    a = ap.parse_args()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(a.work + '/server.pem', a.work + '/server.key')
    ctx.set_alpn_protocols(['http/1.1'])
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda l, c: STATS.__setitem__('tls_errors', STATS['tls_errors'] + 1))
    if a.fd is not None:
        sock = socket.socket(fileno=a.fd)
        server = await asyncio.start_server(lambda r, w: handle(r, w, a.upstream), sock=sock, ssl=ctx)
    else:
        server = await asyncio.start_server(lambda r, w: handle(r, w, a.upstream), '127.0.0.1', a.port, ssl=ctx)
    asyncio.ensure_future(stats(a.work))
    async with server:
        await server.serve_forever()


if __name__ == '__main__':
    asyncio.run(main())
