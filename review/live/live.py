#!/usr/bin/env python3
"""The live canvas of a Frostline host: every device in one browser page, each drivable, with the calls made on it. Built only on
the public `frostline` CLI (no kit or core files).

  live.py [--listen 127.0.0.1:7447] [--token-file FILE] [--origin http://HOST:PORT] [--review URL] [--cli frostline]

`frostline view` runs it as the account's systemd user unit (canon/go/cli/view). A review server may run it on the device's
machine and forward it; a take-over is a grant of it.

One command, off until run. It binds to loopback or the tailnet (100.64.0.0/10), never another (the page, its token and every
screen go over plain HTTP, which a tailnet encrypts and a LAN does not), and answers only a Host header naming its own address
or an --allow-host. Every /v1 call but /v1/proof needs `Authorization: Bearer TOKEN`. The host token is read from --token-file
(32 random bytes, minted mode 600 when missing), and it is never printed. Before a page sends a token it asks /v1/proof, which
answers only a server that holds that token: a process that took this server's port while it was down gets nothing. It can mint a grant: a token for
one device's current session, for a while, which is what a take-over link carries. A grant ends at its time, when the host
revokes it, or when its device's session ends or changes (a later device of the same name is not its device). A grant may drive
the device (the default) or only watch it ("drive": false). Revoking a grant also ends the lease it held.

Limits: a request body of at most MAX_BODY bytes (a still: MAX_STILL), a socket idle for TIMEOUT_S ends, a request line,
headers and body take at most HEADER_S in all (from the connect, or from the end of the last reply; a still's body
STILL_BODY_S), and a token, its scope and its right to drive are judged before a body is read. At most MAX_CONNECTIONS
connections: when full, a new one ends the oldest connection no token has authenticated, never a request or stream made with
a token. One grant holds at most GRANT_CONNECTIONS of them and all grants together at most MAX_CONNECTIONS - HOST_RESERVE, so
the host always gets in; a revoked grant's connections end at once. At most STREAMS_PER_GRANT streams per grant
(STREAMS_PER_HOST for the host token), and at most PROCS_PER_DEVICE CLI processes per
device at once for its input and stills: past that, 429. Input runs in the order it came; typed text is one line.

A device is watched while some browser streams it: one held `frostline --device NAME live` per watched device carries its
frames (sent only when the screen changed), the calls made on it (an agent's d.* calls and look results) and the touches sent
to it. It ends IDLE_S after its last watcher and its input lease go, so an unwatched device costs nothing here.

  GET    /                       the app (review/canvas's build; the token travels in the URL fragment, never to this server)
  GET    /canvas/...             the app's files (hashed assets: immutable)
  GET    /v1/proof?k=KEY&n=NONCE  no token: the proof that this server holds the page's token, before the page sends it.
                                 KEY is the token's key id, the first 16 hex of HMAC-SHA256(token, "frostline-view id"); NONCE
                                 32 hex the page chose. -> {"proof": HMAC-SHA256(token, "frostline-view proof HOST NONCE")} in
                                 hex, HOST the request's Host header (one this server answers), for the host token or a live
                                 grant whose key id is KEY; 401 for none. Behind review/edge (run with -token-file), which gives
                                 this server its own name as Host: X-Frostline-Front names the Host the page asked the edge, and
                                 X-Frostline-Front-Proof is HMAC-SHA256(host token, "frostline-view front FRONT UPSTREAM NONCE")
                                 in hex, UPSTREAM the Host the edge gave (this request's own, so a mark the edge made for another
                                 address does not check here); when it checks, HOST is FRONT; a front that does not check is
                                 refused (403), never signed. At most PROOFS_PER_CONNECTION on one connection and PROOF_BURST per
                                 address at once (the front check counts within them), refilled at PROOF_RATE a second: past
                                 that, 429. The edge proves each new connection to this server before it sends anything on it:
                                 its proof request for the host token's KEY carries X-Frostline-Edge-Check, HMAC-SHA256(host
                                 token, "frostline-view check HOST NONCE"); one that checks is counted in a budget of its own
                                 (EDGE_CHECK_BURST, EDGE_CHECK_RATE), so the pages' proofs never starve the edge, and one that
                                 does not is refused (403) within the pages' budget
  GET    /v1/devices             the host's devices (`frostline device list`), less the core's internal ones; a grant sees its own,
                                 and its own id as "grant". 503 busy, with Retry-After, when the core gave no list: a
                                 page then keeps the devices it knew.
                                 Each row: driven ("you" when a lease named in X-Frostline-Lease holds it, "other" for another
                                 person, "agent" for an agent's calls in the last AGENT_RECENT_S, else null), needs ({why,
                                 since} while an agent's d.ask waits), client ({name, version, project} of an agent's MCP client)
                                 and test (true while it runs a test: it is then streamed only while somebody holds its lease)
  GET    /v1/apps                the installed apps (`frostline app list`)                                         host token only
  GET    /v1/stream?d=NAME:KIND[+KIND],...   one held response of records for every device it names (below)
  POST   /v1/d/NAME/lease        take or renew the device's input lease: {"lease": ID}; 409 while another browser holds it.
                                 While a person holds it, the core holds the device (`device hold`): an agent's d.* calls on it
                                 fail fast with person-driving.
  DELETE /v1/d/NAME/lease        {"lease", "note"?}: give it back (`device release --owner`: a later lease's hold stays); the
                                 note (one line, at most 500 characters, to the core on stdin, never in a calls row) is the
                                 answer to the agent's pending d.device.ask(why), if one waits -> {"answered": true|false}.
                                 Input queued here is dropped; the core answers once the line being sent has landed, and sends
                                 no later one ("landed": false when it did not see it land: the live session then ends).
                                 502 when the core's release failed (its hold then lapses on its own; the live session ends)
  POST   /v1/d/NAME/input        {"lease", "kind": tap|swipe|touch|type|key|home|rotate|fold, ...}; 202 at once, 429 when the device's
                                 input queue is full or INPUT_QUEUE lines are still unanswered. tap may have "ms", how long a
                                 finger was down for a long press (never under TAP_HOLD_MS). touch has "way": [[ms, x, y], ...],
                                 one finger from down to up; the streams hear it as a swipe. Typed text (one line of keys a
                                 US keyboard has) goes down the live session with the lease's hold id: the core sends it only
                                 while that hold is live (on a core whose live session takes touches only: `type --secret` on
                                 stdin). The call log and every watcher see that something was typed, never the text.
                                 "person": true on type and key says that somebody's hand typed it: the device then corrects it
                                 as at its own keyboard. Without it no word is corrected; quotes still become curly and "--" a dash
  POST   /v1/devices             {"app", "name"}: start a device on an installed app (`frostline up`)            host token only
  DELETE /v1/d/NAME              stop it (`frostline --device NAME down`)                                          host token only
  GET    /v1/jobs                the starts and stops of the last hour; one that failed says why, and the core's word for it as
                                 "error" ("full": no room for one more device)                                     host token only
  POST   /v1/grants              {"device", "minutes", "drive"?, "exclusive"?} -> {"token", "id"}; drive false: watch only;
                                 exclusive: the device's other grants end first (a take-over's)                 host token only
  DELETE /v1/grants/ID           end a grant (its device's lease goes with it)                                     host token only
  GET    /v1/d/NAME/still        the device's last picture (its last streamed frame, else a posted still, else `look --now`):
                                 for a paused or standby device in an overview. ?now=1: always a look, in the device's own
                                 pixels: a screenshot a person takes
  POST   /v1/d/NAME/still        a PNG/JPEG body: the still to show while nothing streams it (take-over posts each frozen
                                 state's picture just before its pause)                                            host token only
  GET    /v1/stats               sessions, frames, inputs and stream timings, bytes sent by source (measurement)   host token only
  POST   /v1/stream/ID/pictures  {"device", "on": bool, "slow"?: bool}: whether stream ID (its X-Frostline-Stream header) is
                                 sent that device's pictures: all, at most one each SLOW_PICTURE_S (slow), or none (on
                                 false). A page that draws the whole screen from the scene turns them off, slow while it
                                 cuts only a sliver, and on again when it cuts more: the newest picture comes at once.
                                 Only the token that opened the stream may; a stream starts with them on
  POST   /v1/stream/ID/again     {"device"}: stream ID gets that device's sources from their start again, its other devices
                                 go on: the page made a new drawing of the device. Only the token that opened the stream may

The stream is the record format of `frostline live` itself: a JSON line, and when it has "bytes": N, exactly N bytes after it.
Two records are of the stream itself: {"at": MS}, each BEAT_S: all from before that moment has been sent, counted from the
stream's start, so that a page knows how far behind it is; {"ping": 1} while nothing else comes. Every other names its "device" and "source". Sources, per device:
  frames  {"frame": SEQ, "w", "h", "type", "bytes", "presented_unix_ms"} + image. Latest wins: a browser that reads slowly
          skips frames, never queues them.
  calls   {"call": N, "session", "by", "grant"?, "status"?, "row": {"t", "argv", "result", "by", "status"?}}, each call made
          on the device's session SESSION. by: "agent" (an agent session's call) or "person" (a shell's, a page's controls);
          grant: the grant whose page's controls made it ("host" for the host token's), on a person's call this server ran for
          a page; status "held": an agent's call a person's hold refused before it ran (its verb only). Lossless:
          never dropped or merged. When a browser falls too far behind, its queue for that device is cut and it is sent
          {"resync": "calls"} and the source's snapshot: its recent rows of the device's current session only (a reused name's
          earlier session is another device; its rows are never sent).
  input   {"input": K, "kind": tap|swipe|type|key|rotate, "t", "x", "y" | "x1", "y1", "x2", "y2", "ms" | "name", "by": "person",
          "grant", "ok", "sent_ms" | "error"}, one per input sent down the live session, in points; t is when it was sent;
          grant as in calls. Typed text is never in one. An input that failed, whichever way it went, is one with ok false.
          A rotate is one only when the app stayed as it stood: "followed" false, and "interface" says how it stands.
          On a core whose live session takes touches only, typed text and keys run as CLI calls and arrive as calls rows.
  status  {"live": 0|1, "why", "session"}: the device's session started (and which) or ended; {"orientation": 1..4}: how the
          app stands on the panel the frames show (UIInterfaceOrientation), when it turned, and in "live" when known; {"needs": {why, since} |
          null}: an agent asked for a person, or the ask ended; {"driven": "person" | null}: a person took or gave back the
          controls.
A new kind (a scene renderer's) is a Source subclass in SOURCES; the page routes each record to the renderer of its kind.
Records of one device reach the browser in the order they were emitted, whatever their source.
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import gzip
import hashlib
import hmac
import ipaddress
import json
import math
import os
import queue
import re
import secrets
import select
import socket
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import appfiles  # noqa: E402  (beside this file, here and on a lab)

DIST = HERE.parent / 'canvas' / 'dist'   # the browser app (review/canvas): the kit ships it as stack/review/canvas/dist
LEASE_S = 45          # a lease lapses this long after the browser's last call
TAP_HOLD_MS = 40      # the press of `frostline tap`. One frame (16 ms) is too short: a switch lost about one tap in ten of them (MEASURED)
IDLE_S = 15           # a device's live session ends this long after its last watcher and lease
RETRY_S = (1, 1, 1, 2, 4, 8, 15, 30)   # the wait before the next live session, by how many in a row showed nothing: a device
                      # that relaunches is back within the first ones; one that stays away costs the core a call each half minute
MAX_TEXT = 200
TOUCH_PLACES, TOUCH_MS = 40, 9900   # of a finger's own way (kind touch): how many, and how long it may take (live.go livePlayMax: 10 s)
MAX_FRAME = 16 << 20
MAX_LINE = 1 << 20
QUEUE_BYTES = 8 << 20  # a browser's unsent records of one device past this: its lossless sources are cut and resynced. A
                       # scene's catch-up does not count: it is bounded by the two below
VIEWER_BYTES = 128 << 20  # one browser's queues, all its devices: a catch-up that would pass this waits (frames show), and
                          # live records may go QUEUE_BYTES past it
QUEUED_BYTES = 256 << 20  # every browser's queues together, a record they share counted once: past it the longest is cut
QUEUED_LIVE = 64 << 20    # of those, the part catch-ups never take, so frames and commits go on beside them
SCENE_SHORT_S = 2.0       # a scene that found no room for its catch-up is tried again this long after
SCENE_LOG_BYTES = 32 << 20  # a scene's records since its last snapshot past this: the session starts again (the verb checkpoints
                            # far sooner: max(256 KiB, 2x the snapshot))
TEST_LOOK_S = 4        # how often a watched device that runs a test is asked about again (Device.of_a_test)
SCENE_RETRY_S = 2.0   # a scene session that ended starts again this long after, while it is still watched
SCENE_HELD_BYTES = 64 << 20  # a scene's catch-up (its base, the images the base names, and every record since) past this:
                             # dropped and the session ended, so a guest app cannot grow this server through the images its
                             # checkpoints keep; browsers fall back to frames
SCENE_PARTS = 64          # pictures of a scene that may be on their way in parts at once (join_part)
ROWS_AHEAD = 874          # --drawn: points above and below the screen for which an app's lists make their rows while a browser draws
                          # the device: a list that the page moves with the finger, ahead of the device, has them (one screen). It is work
                          # for the app, so only a browser that may drive the device turns it on
ROWS_REST_S = 2.0         # they go off this long after the last such browser went: one that opens its stream again keeps them
FORM_AGAIN_S = 600.0      # a frostline that knew only the first form of the feed is asked for the second again this long after: it may be another by now
SCENE_TOO_LARGE_S = 60.0  # a scene that grew past SCENE_HELD_BYTES starts again only this long after
UNSENT_MOST = 16 << 10  # what the kernel may hold of a stream that the line has not taken. It would hold megabytes, and over a slow
                       # line the page then hears of a touch behind seconds of pictures of before it
SEND_PIECE = 64 << 10  # a large record goes to a browser in pieces of this, each with TIMEOUT_S to go
PING_S = 10
BEAT_S = 0.5          # the stream says this often up to when all of it has been sent, so the page knows how far behind it is (Host.behind)
CALLS_KEPT = 50       # a calls source's snapshot: its last rows
STILL_S = 30          # a still taken with `look --now` serves this long
MAX_STILL = 8 << 20
KEYS = ('return', 'escape', 'backspace', 'delete', 'tab', 'back', 'dismiss', 'up', 'down', 'left', 'right')
ORIENTATIONS = ('portrait', 'landscape-left', 'landscape-right', 'upside-down')
POSTURES = ('closed', 'half', 'open')   # of a phone with two screens (`device posture`)
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
SOLO = '-'            # the page's name for the box's unnamed device
GRANT_MAX_MIN = 240
MAX_BODY = 4096
TIMEOUT_S = 30         # a connection idle this long (a stalled body, a page that stopped reading its stream) is closed
HEADER_S = 10          # a request line and its headers arrive within this, in all, or the connection ends
MAX_CONNECTIONS = 64   # past this a new connection ends the oldest one no token has authenticated
HOST_RESERVE = 8       # of them, the ones grants never hold: the host can always get in (and revoke)
GRANT_CONNECTIONS = 8  # requests and streams one grant holds at once
EVICT_AFTER_S = 1.0    # a connection younger than this is never ended for a new one: a host's has time to show its token
STILL_BODY_S = 60      # a posted still's body arrives within this (others: HEADER_S for the head and body together)
STREAMS_PER_GRANT = 4
SLOW_PICTURE_S = 2.0   # a stream whose page draws all but a sliver of the screen gets at most one picture this often
STREAMS_PER_HOST = 16
PROCS_PER_DEVICE = 2   # CLI processes one device's input and stills may run at once
MAX_JOBS = 4           # starts and stops running at once
INPUT_QUEUE = 8        # a device's queued CLI inputs past this: 429
GRANT_CHECK_S = 5      # how often grants are held against their devices' sessions
CANVASKIT_PREFIX = '/canvaskit/'   # the drawn renderer's CanvasKit (review/live/scene/renderer.js), from --canvaskit DIR, at
                                   # /canvaskit/<pin12>/<file>: pin12 is that file's sha256, first 12 hex (CANVASKIT_PATH)
CANVASKIT_FILES = {'canvaskit.js': 'text/javascript', 'canvaskit.wasm': 'application/wasm'}
CANVASKIT_SNDBUF = 192 << 10       # a /canvaskit reply (no token) fills at most this much of its socket (the kernel doubles
                                   # it), so one nobody reads costs its connection and little else: the connections have their
                                   # own cap and eviction (Server), and no reply waits for another
SEND_WHOLE = 64 << 10              # a body this size or larger goes out on its own, from the bytes it is, never copied
# the kit's pin (our build of Skia's CanvasKit at canvaskit-wasm 0.42.0, kit/fetch_canvaskit.py): checked once at start, and then the checked bytes
# are what is served, so a file changed on disk afterwards never reaches a browser
CANVASKIT_SHA256 = {
    'canvaskit.js': 'eb852eb9fcd78bae40c78b73d0a91932abe6e1b89e486427ea99a120a60c0546',
    'canvaskit.wasm': '160f316c8d870681d66c046d939e18acba5d4cc8a5891960435c45662a3d27d3',
}
CANVASKIT_MAX = 64 << 20
# canvaskit.wasm gzipped once at start, from the checked bytes, and served in pieces of CANVASKIT_PIECE at
# /canvaskit/<sha12>/<n>.gz: sha12 is the served wasm's pin, n the piece. A page on a lossy link takes
# its pieces over several connections at once (one connection on 270 ms losing 5 % carries ~20 KB/s), and no piece costs its
# connection more than a small reply does. Each piece is a URL of its own, immutable: a browser keeps every piece, which it
# does not do for ranges of one URL asked for at once over a slow link, and a new pin is new URLs, so nothing old is reused
CANVASKIT_PIECE = 128 << 10   # renderer.js KIT_PIECE
# Every CanvasKit URL is under its file's pin, and immutable: a new pin is new URLs, so a browser never runs a cached file
# of the pin before (its canvaskit.js with a new wasm would be refused as not the pin, for as long as the cache kept it).
# Group 1 the pin; group 2 a whole file, or group 3 a piece of the wasm's gzip
CANVASKIT_PATH = re.compile(r'/canvaskit/([0-9a-f]{12})/(?:(canvaskit\.js|canvaskit\.wasm)|(0|[1-9][0-9]{0,5})\.gz)')
CANVASKIT_KEEP = 'public, max-age=31536000, immutable'
TAILNET = ipaddress.ip_network('100.64.0.0/10')   # a tailnet's addresses: WireGuard encrypts what goes between two machines
TOKEN_BYTES = 32      # a host token's and a grant's randomness; a token file of an older server (24 bytes) is still read
# The one way a request names its token, here and at review/edge (guard.go bearer): the characters RFC 6750 gives a token, which ours are
# made of. The edge counts connections by this field's words: read in two ways, one token would be another one there than here
BEARER = re.compile(r'Bearer ([A-Za-z0-9._~+/-]+=*)')
PROOF_NONCE = re.compile(r'[0-9a-f]{32}')
PROOF_KEY = re.compile(r'[0-9a-f]{16}')
PROOF_FRONT = re.compile(r'[a-z0-9.:\[\]-]{1,262}')   # a Host the edge answers, lowercase: NAME:PORT, ADDRESS:PORT, [V6]:PORT
PROOF_MARK = re.compile(r'[0-9a-f]{64}')
FRONT_FIELD, FRONT_MARK_FIELD = 'X-Frostline-Front', 'X-Frostline-Front-Proof'
EDGE_CHECK_FIELD = 'X-Frostline-Edge-Check'
EDGE_CHECK_BURST = 512   # an edge's checks of new connections to this server at once, refilled at EDGE_CHECK_RATE a second
EDGE_CHECK_RATE = 128.0
TOKEN_FILE_MAX = 4096   # a token file is tens of bytes
PROOFS_PER_CONNECTION = 16   # proofs one connection asks for; past it the connection ends
PROOF_BURST = 64      # proofs one address may ask for at once, refilled at PROOF_RATE a second (a page asks a few a minute)
PROOF_RATE = 8.0
PROOF_ADDRESSES = 1024   # addresses whose proof budget is kept; past it the fullest are forgotten (they are full anyway)
LAND_S = 90           # a take or give-back answers once the person's line being sent has landed (the core waits up to 60 s)
REFUSED = {'no-session': 'the live session ended', 'full': 'earlier input is still on its way',
           'given-back': 'the controls were given back before it was sent'}
HOLD_S = 60           # the core's hold of a leased device lapses this long after its last renewal, so a closed tab frees the agent
AGENT_RECENT_S = 10   # an agent call this recent: the device is "driven" by the agent
MINE_S = 30           # a page's CLI input whose calls row has not come this long after it ended never will
MAX_NOTE = 500
STILL_WORDS = ('the device this link is for has ended', 'the device did not answer in 20 s', 'the device has no picture now')
NEEDS_POLL_S = 2      # how often the device list is read for agents' asks while some browser streams


def _trusted(st: os.stat_result, what: str) -> None:
    """what (a CanvasKit folder or file) is owned by this account or root and nobody else can write it"""
    if st.st_uid not in (os.getuid(), 0):
        raise ValueError('%s is owned by uid %d, not this account or root' % (what, st.st_uid))
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise ValueError('%s is writable by its group or by others (mode %o)' % (what, stat.S_IMODE(st.st_mode)))


def key_id(token: str) -> str:
    """the id a page names its token by in /v1/proof, without sending it: the first 16 hex of HMAC-SHA256(token, "frostline-view
    id"). Nothing about the token can be had from it"""
    return hmac.new(token.encode(), b'frostline-view id', hashlib.sha256).hexdigest()[:16]


def proof_of(token: str, host: str, nonce: str) -> str:
    """what /v1/proof answers: HMAC-SHA256(token, "frostline-view proof HOST NONCE") in hex. HOST is the Host header the page
    sent, so a server that answers another address's Host cannot pass the proof of one on (a process on this server's port
    that asks this server, which listens elsewhere now, is answered 421)"""
    return hmac.new(token.encode(), ('frostline-view proof %s %s' % (host, nonce)).encode(), hashlib.sha256).hexdigest()


def front_of(token: str, front: str, upstream: str, nonce: str) -> str:
    """the mark review/edge puts on a proof request it passes on: HMAC-SHA256(host token, "frostline-view front FRONT UPSTREAM
    NONCE") in hex. FRONT is the Host the page asked the edge, which the edge answers; the edge gives this server its own name as
    Host, so without the mark the proof would name this server's address and the page would refuse it. UPSTREAM is the Host the
    edge gave (its -upstream-host): checked against this request's own Host, so a process that took the edge's upstream address
    cannot carry the mark to this server, which answers only its own names. Only a holder of the host token can make it, and it
    holds for that one nonce"""
    return hmac.new(token.encode(), ('frostline-view front %s %s %s' % (front, upstream, nonce)).encode(), hashlib.sha256).hexdigest()


def check_of(token: str, host: str, nonce: str) -> str:
    """the mark of review/edge's own proof request on a new connection to this server: HMAC-SHA256(host token, "frostline-view
    check HOST NONCE") in hex, HOST the Host it gave. It only puts the request in the edge's own proof budget"""
    return hmac.new(token.encode(), ('frostline-view check %s %s' % (host, nonce)).encode(), hashlib.sha256).hexdigest()


def load_canvaskit(folder: Path, pins: dict[str, str] = CANVASKIT_SHA256) -> dict[str, bytes]:
    """folder's canvaskit.js and canvaskit.wasm, each read once and checked against pins. The folder and the files are no
    links, owned by this account or root and writable by nobody else; the files are read through the folder's own fd, so a
    swap of the folder after the check cannot change what is read. ValueError names the first thing refused."""
    try:
        dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        raise ValueError('%s: %s (a real folder, not a link)' % (folder, e.strerror or e)) from None
    try:
        _trusted(os.fstat(dfd), str(folder))
        out = {}
        for name, want in pins.items():
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
            except OSError as e:
                raise ValueError('%s: %s (a regular file, not a link)' % (folder / name, e.strerror or e)) from None
            with os.fdopen(fd, 'rb') as f:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError('%s is not a regular file' % (folder / name))
                _trusted(st, str(folder / name))
                data = f.read(CANVASKIT_MAX + 1)
            if len(data) > CANVASKIT_MAX:
                raise ValueError('%s: larger than %d bytes, not the pinned file' % (folder / name, CANVASKIT_MAX))
            got = hashlib.sha256(data).hexdigest()
            if got != want:
                raise ValueError("%s: sha256 %s, not the kit's pin %s" % (folder / name, got, want))
            out[name] = data
        return out
    finally:
        os.close(dfd)


def device_argv(name: str) -> list[str]:
    return [] if name == SOLO else ['--device', name]


# the records `frostline scene` writes (FLS1.md 11); a line with none of these keys is not passed on
SCENE_RECORDS = frozenset(('scene', 'fls1', 'img', 'checkpoint', 'refused'))


def read_record(out) -> tuple[dict, bytes] | None:
    """one record of a CLI session's stdout: its JSON head and its body. None when the session can no longer be read: its
    end, a line past MAX_LINE, a line that is not a JSON object, or a body past MAX_FRAME or cut short. Framing is never
    guessed: a line that does not parse may be the middle of a body, and reading on would take guest bytes for records
    (SEC re-check N1), so it ends the session instead of being skipped."""
    line = out.readline(MAX_LINE)
    if not line.endswith(b'\n'):
        return None                           # the end, or a line past MAX_LINE
    try:
        rec = json.loads(line)
    except (ValueError, RecursionError):      # not JSON, or nested past what the parser follows
        return None
    if not isinstance(rec, dict):
        return None
    n = rec.get('bytes')
    if n is None or n == 0:
        return rec, b''
    if not isinstance(n, int) or isinstance(n, bool) or not 0 < n <= MAX_FRAME:
        return None                           # a body this server will not hold: the stream can no longer be read
    body = out.read(n)
    return (rec, body) if len(body) == n else None


def join_part(parts: dict[str, bytearray], rec: dict, body: bytes) -> tuple[dict, bytes] | None:
    """one part of a picture (`frostline scene --form 2`: `of` is the size of the whole, `from` where this part begins, none: at 0)
    put behind the ones before it, in parts. The whole picture's record and body once its last part is here, else None.
    ValueError: not the next part, more than the whole, or more begun than SCENE_PARTS pictures or SCENE_HELD_BYTES"""
    name, size, at = rec.get('img'), rec['of'], rec.get('from', 0)
    if not isinstance(name, str) or type(size) is not int or type(at) is not int or not 0 < size <= MAX_FRAME or not body:
        raise ValueError('a part of no picture')
    have = parts.setdefault(name, bytearray())
    if at == 0:
        have.clear()                          # it begins again: the tap dropped the picture and sent it once more
    if at != len(have) or at + len(body) > size or len(parts) > SCENE_PARTS or sum(map(len, parts.values())) + len(body) > SCENE_HELD_BYTES:
        raise ValueError('a part that does not fit')
    have += body
    if len(have) < size:
        return None
    del parts[name]
    return {k: v for k, v in rec.items() if k not in ('of', 'from')} | {'bytes': size}, bytes(have)


def pour_away(p: subprocess.Popen):
    """what session p still writes, once its reader has stopped, goes nowhere. Without a reader its write would wait on a full pipe: it would
    never see the end of its stdin, and nobody would hear that it ended until it was killed 10 s later (Device._end)"""
    def read():
        try:
            while p.stdout.read1(1 << 16):
                pass
        except (OSError, ValueError):
            pass
    if p.poll() is None:
        threading.Thread(target=read, daemon=True).start()


# the most a render time may be: seconds of CLOCK_MONOTONIC, below a century of uptime. The same bound stands in the
# resident worker and the core (renderMediaMost) and the page (MEDIA_MOST); canon/ci/tests/test_render_media_bound.py pins
# all four to one number.
MEDIA_MOST = 3.2e9


def frame_media(v):
    """When a live frame was rendered, in seconds of FLS1's media clock (the host's CLOCK_MONOTONIC), or None: a finite,
    positive number below MEDIA_MOST, after rounding to the microsecond. The core sends it; an older core does not, and the
    page then draws its scene as before."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    v = round(float(v), 6)
    return v if 0 < v < MEDIA_MOST else None


# what a live session's screen record says while no frame comes (the app at Home, the device locked, the display not
# drawing), and what is shown again; the page names each, the plain frame says nothing itself
SCREENS = ('home', 'locked', 'stalled', 'shown')
PLAIN_LEVEL = 28            # the plain frame's grey: the page's dark ground
PLAIN_MOST = 8192           # a side longer than any device's screen in pixels is not drawn


def plain_jpeg(w: int, h: int, level: int = PLAIN_LEVEL) -> bytes:
    """a w x h baseline JPEG of one grey, stdlib only: every 8x8 block is its DC term alone. The frames a page and the edge
    decode are JPEG, so a held screen's picture is one too. Its own two Huffman tables code just what it uses: DC category 0
    (00) and the first block's category (01), and the end of block (0)."""
    if not (0 < w <= PLAIN_MOST and 0 < h <= PLAIN_MOST and 0 <= level <= 255):
        raise ValueError('plain_jpeg: %dx%d at %d' % (w, h, level))
    dc = 8 * (level - 128)                  # a flat block's DC with a quantiser of 1
    cat = abs(dc).bit_length()
    bits = ['01' + (format(dc if dc >= 0 else dc + (1 << cat) - 1, '0%db' % cat) if cat else '') + '0']
    bits.append('000' * (((w + 7) // 8) * ((h + 7) // 8) - 1))   # each next block: DC unchanged, end of block
    stream = ''.join(bits)
    stream += '1' * (-len(stream) % 8)
    data = int(stream, 2).to_bytes(len(stream) // 8, 'big').replace(b'\xff', b'\xff\x00')

    def seg(marker: int, body: bytes) -> bytes:
        return bytes((0xFF, marker)) + (len(body) + 2).to_bytes(2, 'big') + body

    dc_table = bytes((0x00, 0, 2)) + bytes(14) + bytes((0, cat))
    ac_table = bytes((0x10, 1)) + bytes(15) + bytes((0x00,))
    return (b'\xff\xd8' + seg(0xDB, b'\x00' + b'\x01' * 64)
            + seg(0xC0, bytes((8,)) + h.to_bytes(2, 'big') + w.to_bytes(2, 'big') + bytes((1, 1, 0x11, 0)))
            + seg(0xC4, dc_table) + seg(0xC4, ac_table)
            + seg(0xDA, bytes((1, 1, 0x00, 0, 63, 0))) + data + b'\xff\xd9')


class Source:
    """One kind of record for one device, while some browser streams it. emit(head, body) hands a record to the hub."""
    kind = ''
    lossless = False
    big = False      # its snapshot may be tens of MB (a scene's): Stream.start asks for room for it

    def __init__(self, dev: 'Device'):
        self.dev = dev

    def start(self):
        pass

    def stop(self):
        pass

    def snapshot(self) -> list[tuple[dict, bytes]]:
        """what a browser that starts streaming (or was cut) is sent first"""
        return []

    def session(self) -> str | None:
        """under hub.cond: the device session its records are of (a grant hears one only)"""
        return self.dev.session

    def ready(self) -> bool:
        """under hub.cond: a big source has the base its later records build on. Until then a browser waits for it"""
        return True

    def ask_rows(self):
        """a browser came"""


class FramesSource(Source):
    """the device's presented frames, from its live session"""
    kind = 'frames'

    def start(self):
        self.dev.want_session()

    def snapshot(self):
        with self.dev.hub.cond:
            return [self.dev.last_frame] if self.dev.last_frame and self.dev.session else []


class CallsSource(Source):
    """the calls made on the device, from its live session"""
    kind = 'calls'
    lossless = True

    def start(self):
        self.dev.want_session()

    def snapshot(self):
        """the kept calls of the session the device's running live session serves, only: a reused name's earlier session is
        another device. With no live session running, none (its rows come as the session starts)."""
        with self.dev.hub.cond:
            sid = self.dev.session if self.dev.proc else None
            return [rec for s, rec in self.dev.recent_calls if sid is not None and s == sid]


class SceneSource(Source):
    """the device's Core Animation scene for a drawn viewer: `frostline scene` (docs/scene/FLS1.md §11), run while some browser
    streams it. A browser that starts late, or was cut, gets the scene record, the latest HELLO, the images the newest
    SNAPSHOT or checkpoint uses, that snapshot, and every record since, in order."""
    kind = 'scene'
    lossless = big = True
    drawn = False   # the page draws every device from this (--drawn): the feed's second form, which says more, and rows ahead

    def __init__(self, dev: 'Device'):
        super().__init__(dev)
        self.refused = None                              # why the last session was refused, in the reply's own word
        self.form = 2 if self.drawn else 1               # of the feed: `frostline scene --form` (canon/go/domain/fls1/form2.go)
        self.proc: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None
        self.wanted = 0.0
        self.of: str | None = None                       # the device session this scene is of
        self.second_at = 0.0                             # not asked for the second form before then
        self.rows_lock = threading.Lock()                # one line of ask_rows on its way at a time
        self.rows = 0                                    # the rows ahead last asked for of the running session
        self.driven = float('-inf')                      # when somebody who may drive the device last watched
        self.reset()

    def session(self) -> str | None:
        return self.of

    def reset(self):
        """under hub.cond, or before the source is shared"""
        self.head: tuple[bytes, bytes] | None = None     # the scene record
        self.hello: tuple[bytes, bytes] | None = None
        self.base: tuple[bytes, bytes] | None = None     # the newest SNAPSHOT, or a checkpoint as one
        self.log: list[tuple[bytes, bytes]] = []         # every record since base
        self.log_bytes = 0
        self.base_bytes = 0                              # base and the images it names: held is base_bytes + log_bytes
        self.images: dict[str, tuple[bytes, bytes]] = {}
        self.names: list[str] = []                       # the images base uses, in its order

    def ask_rows(self):
        """--drawn: say on the scene session's stdin whether the app's lists are to make rows ahead of the screen: while somebody watches
        who may drive the device. An older frostline reads the line and leaves it"""
        if not self.drawn:
            return
        hub, name = self.dev.hub, self.dev.name
        with self.rows_lock:
            with hub.cond:
                p, now = self.proc, time.monotonic()
                if any(s.drives and self.kind in (s.wants.get(name) or ()) and s.hears(self.of) for s in hub.streams):
                    self.driven = now
                rows = ROWS_AHEAD if now - self.driven < ROWS_REST_S else 0
                if p is None or rows == self.rows:
                    return
                self.rows = rows
            with contextlib.suppress(OSError, ValueError):   # it has ended: the next one is asked when it begins
                p.stdin.write(json.dumps({'rows_ahead': rows}).encode() + b'\n')
                p.stdin.flush()

    def held(self) -> int:
        """under hub.cond: the bytes the catch-up holds (an image since base is in the log, so counted once)"""
        return self.base_bytes + self.log_bytes

    def start(self):
        with self.dev.hub.cond:
            self.wanted = time.monotonic()
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._sessions, name='scene-' + self.dev.name, daemon=True)
            self.thread.start()

    def stop(self):
        with self.dev.hub.cond:
            p = self.proc
        if p:
            self.dev._end(p)

    def needed(self) -> bool:
        hub = self.dev.hub
        with hub.cond:
            if any(self.kind in (s.wants.get(self.dev.name) or ()) for s in hub.streams):
                self.wanted = time.monotonic()
            return not hub.stopped.is_set() and time.monotonic() - self.wanted < IDLE_S

    def ready(self) -> bool:
        return self.base is not None

    def snapshot(self):
        with self.dev.hub.cond:
            out = [r for r in (self.head, self.hello) if r]
            if self.base:
                out += [self.images[h] for h in self.names if h in self.images]
                out += [self.base, *self.log]
            return out

    def _sessions(self):
        hub = self.dev.hub
        while self.needed():
            if self.dev.of_a_test() is not False and not self.dev.leased():
                hub.stopped.wait(SCENE_RETRY_S)
                continue
            self.form = 2 if self.drawn and time.monotonic() >= self.second_at else 1
            p = subprocess.Popen([*hub.cli, *device_argv(self.dev.name), 'scene', *(['--form', '2'] if self.form == 2 else [])],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            with hub.cond:
                self.proc, self.rows, self.refused = p, 0, None
                self.reset()
                hub.stats['scene_sessions'] += 1
            self.ask_rows()
            threading.Thread(target=self._idle, args=(p,), daemon=True).start()
            too_large = False
            try:
                too_large = self._read(p)
            finally:
                if too_large and p.poll() is None:
                    p.kill()                      # it is mid-write, never reading its stdin: this server's own child, by its handle
                    p.wait(timeout=10)
                pour_away(p)
                self.dev._end(p)
                why = (p.stderr.read() or b'').decode(errors='replace').strip()[-300:] if p.stderr else ''
                if self.form == 2 and self.head is None and self.refused == 'usage':
                    self.second_at = time.monotonic() + FORM_AGAIN_S   # this frostline has only the first form; a device that is gone or still starts has another word
                with hub.cond:
                    self.proc = None
                    self.reset()
                fixed = 'scene-too-large' if too_large else 'the scene session ended'
                hub.emit(self.dev.name, 'status', {'scene': 0, 'why': fixed if too_large else why or fixed},
                         told={'scene': 0, 'why': fixed})
            if hub.stopped.wait(SCENE_TOO_LARGE_S if too_large else SCENE_RETRY_S):
                return

    def _idle(self, p: subprocess.Popen):
        while p.poll() is None:
            if not self.needed() or self.dev.test_began() and not self.dev.leased():
                self.dev._end(p)
                return
            self.ask_rows()                   # they go off here
            time.sleep(1.0)

    def _read(self, p: subprocess.Popen) -> bool:
        """the session's records, until it ends; True when its catch-up grew past SCENE_HELD_BYTES (and was dropped)"""
        hub, name, out = self.dev.hub, self.dev.name, p.stdout
        parts: dict[str, bytearray] = {}
        while True:
            got = read_record(out)
            if got is None:
                return False                  # the end, or framing lost: the session ends (SEC re-check N1)
            if 'of' in got[0]:                # the second form sends a large picture in parts, other records between them
                try:
                    got = join_part(parts, *got)
                except ValueError:
                    return False
                if got is None:
                    continue
            rec, body = got
            if 'ok' in rec:
                self.refused = rec.get('error')
                continue                      # the reply: the session's end, reported by _sessions
            if not SCENE_RECORDS.intersection(rec):
                continue                      # not a record of the verb's (FLS1.md 11)
            head = {k: v for k, v in rec.items() if k != 'bytes'}
            tagged = (hub.tag(name, self.kind, head, body), body)
            send = True
            if 'scene' in rec:
                ok, sessions = hub.sessions()
                with hub.cond:
                    self.of = sessions.get(name) if ok else None
                self.ask_rows()               # now it is known which device session this is, and so whose streams hear it
            keep = None
            with hub.cond:
                if 'scene' in rec:
                    self.head = tagged
                elif 'img' in rec:
                    self.images[str(rec['img'])] = tagged
                    self._append(tagged)
                elif 'checkpoint' in rec:
                    # the mirror's SNAPSHOT: the base a late browser starts from; browsers already streaming have the scene
                    head = {'checkpoint': rec['checkpoint'], 'tag': 'snapshot', 'seq': rec['checkpoint'], 'images': rec.get('images') or []}
                    self._rebase((hub.tag(name, self.kind, head, body), body), head['images'])
                    # sent on as well: the edge's scene feed starts a fresh stream from the newest base, not from the whole log
                    # (review/edge/scene.go). A page that reads it straight applies it as the SNAPSHOT it is.
                    keep = list(self.names)       # browsers already streaming drop the images it no longer names
                elif rec.get('tag') == 'hello':      # the verb's tags are lower case (scene.go sceneTag, FLS1.md 11)
                    self.hello, self.base, self.log, self.log_bytes = tagged, None, [], 0
                    self.base_bytes = sum(len(r[0]) + len(r[1]) for r in self.images.values())   # still held, still counted
                elif rec.get('tag') == 'snapshot':
                    self._rebase(tagged, rec.get('images') or [])
                elif self.base is not None:
                    self._append(tagged)
                # the images that come before the first SNAPSHOT are its base, not records since one: the held cap bounds them
                over = self.base is not None and self.log_bytes > SCENE_LOG_BYTES
                held = self.held()
                hub.stats['scene_held_peak'] = max(hub.stats['scene_held_peak'], held)
                if held > SCENE_HELD_BYTES:
                    self.reset()                  # the catch-up goes now, not when the session has wound down
                    return True
                # in this lock hold, so a browser that opens now gets this record in its catch-up or live, never both
                if send:
                    hub.emit(name, self.kind, head, body, self.of or '')
                    if rec.get('tag') == 'snapshot':
                        for s in hub.streams:     # the browsers that waited for a base (emit passed them over) get it whole
                            if s.short.get(name, float('inf')) != float('inf') and self.kind in s.wants[name]:
                                s.start(name, self)
                        hub.cond.notify_all()
                if keep is not None:
                    hub.emit(name, self.kind, {'keep': keep}, b'', self.of or '')
            if over:
                return False                  # no checkpoint came: a new session starts from a fresh SNAPSHOT

    def _rebase(self, rec: tuple[bytes, bytes], images: list):
        """under hub.cond: rec is the new base; only the images it names are kept"""
        self.names = [str(h) for h in images if isinstance(h, str)]
        keep = set(self.names)
        self.images = {h: r for h, r in self.images.items() if h in keep}
        self.base, self.log, self.log_bytes = rec, [], 0
        self.base_bytes = len(rec[0]) + len(rec[1]) + sum(len(r[0]) + len(r[1]) for r in self.images.values())

    def _append(self, rec: tuple[bytes, bytes]):
        """under hub.cond"""
        self.log.append(rec)
        self.log_bytes += len(rec[0]) + len(rec[1])


SOURCES: dict[str, type[Source]] = {'frames': FramesSource, 'calls': CallsSource}


def enable_scene(drawn: bool = False):
    """the drawn renderer's source (`scene`): off unless the server is started with --scene (frostline view does, unless
    --no-scene). Without it no stream may ask for a device's scene, and the page shows pictures. drawn (--drawn): the page
    draws the devices without being asked in its link, and the feed says all it can."""
    SOURCES['scene'] = type('SceneSource', (SceneSource,), {'drawn': True}) if drawn else SceneSource
    BIG_LANE.update({'scene': 'scene', 'status scene': 'scene'})


def drawn_on() -> bool:
    return getattr(SOURCES.get('scene'), 'drawn', False)


# a big source's records and its status take turns on a lane of their own in a browser's queue (Stream.next)
BIG_LANE = {'frames': 'frames'}
ALWAYS = ('input', 'status')   # every stream of a device gets these


class Device:
    """One device's live session and sources, shared by every browser that streams it."""

    def __init__(self, hub: 'Hub', name: str):
        self.hub, self.name = hub, name
        self.proc: subprocess.Popen | None = None
        self.sources: dict[str, Source] = {}
        self.last_frame: tuple[bytes, bytes] | None = None   # of the running live session only: a reused name is another device
        self.last_frame_at = 0.0
        self.recent_calls: deque[tuple[str | None, tuple[bytes, bytes]]] = deque(maxlen=CALLS_KEPT)   # (session, record)
        self.session: str | None = None   # the device session the running live session serves (`frostline live` ends with it)
        self.sent: dict[int, tuple[dict, str]] = {}   # the live session's stdin lines by number, with the grant that sent
                                                      # each: its input records answer by that number
        self.mine: deque[dict] = deque(maxlen=INPUT_QUEUE * 2)   # CLI inputs run for a page, {verb words, grant, ended}:
                                                                 # matched to their calls rows in order
        self.sent_n = 0
        self.size = (0, 0)
        self.screen = 'shown'         # the live session's last screen record: home, locked and stalled have no frame
        self.orientation: int | None = None   # how the app stands on the panel, as the newest frame said
        self.frame_size = (0, 0)      # the newest frame's, in pixels (the live record's w and h are the screen's points)
        self.seq = 0
        self.wanted = 0.0          # when a watcher or lease last needed the session
        self.lease, self.lease_until = None, 0.0
        self.procs = threading.BoundedSemaphore(PROCS_PER_DEVICE)   # the device's CLI processes at once (input, stills)
        self.inputs: queue.Queue = queue.Queue(INPUT_QUEUE)         # inputs waiting for a CLI one, sent one at a time, in order
        self.waiting = 0           # how many of those are queued or running: while any is, a touch queues behind it
        self.last_words = ''       # why the live session says it ended
        self.asked = False         # somebody came to watch or drive since the last live session began
        self.takes: frozenset[str] = frozenset()   # the kinds the live session's stdin takes, as its first record says
        self.worker: threading.Thread | None = None
        self.held_until = 0.0      # when the core's hold of this device lapses, as last renewed (monotonic)
        self.hold_owner: str | None = None   # the live lease's hold id in the core (`device hold --owner`): a give-back names it,
                                             # so a late one of an earlier lease never ends a later person's hold
        self.take_lock = threading.Lock()    # the core's hold of this device changes under it, one CLI call at a time: a take,
                                             # a renewal and a give-back never cross (a late renewal of an earlier lease
                                             # cannot take the hold back from the next person)
        self.last_agent_call = 0.0  # when the calls source last carried a call no browser of ours made (monotonic)
        self.thread: threading.Thread | None = None
        self.wlock = threading.Lock()

    # the live session
    def want_session(self):
        with self.hub.cond:
            self.wanted, self.asked = time.monotonic(), True
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._sessions, name='live-' + self.name, daemon=True)
            self.thread.start()

    def needed(self) -> bool:
        with self.hub.cond:
            watched = self.hub.watchers(self.name) > 0
            leased = bool(self.lease) and time.monotonic() < self.lease_until
            if watched or leased:
                self.wanted = time.monotonic()
            return not self.hub.stopped.is_set() and time.monotonic() - self.wanted < IDLE_S

    def leased(self) -> bool:
        with self.hub.cond:
            return self.lease_live()

    def of_a_test(self) -> bool | None:
        """whether the device runs a test, as `device list` says; None when the list gave no answer. Its pictures cost a fifth
        more CPU than the test alone (MEASURED), so a page that is only open leaves it alone: whoever wants to see it takes its
        controls, and the test's own answer then says that somebody used the phone. Asked before each live session; test_began
        for a running one."""
        ok, rows = self.hub.listed()
        return any(r['name'] == self.name and r['test'] for r in rows) if ok else None

    def test_began(self) -> bool:
        """the same by the list as last read, which _watch_needs renews every NEEDS_POLL_S while a page is open: a live session that
        began just before the test did would else show it to the end"""
        with self.hub.cond:
            return any(r['name'] == self.name and r['test'] for r in self.hub.listing[1])

    def _sessions(self):
        empty = 0                                 # how many sessions in a row showed nothing
        while self.needed():
            test = self.of_a_test()
            if test is not False and not self.leased():
                with self.hub.cond:
                    self.asked = False
                if not self._rest(TEST_LOOK_S if test else 1):     # no answer: soon again, and nothing is shown before there is one
                    return
                continue
            p = subprocess.Popen([*self.hub.cli, *device_argv(self.name), 'live'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
            with self.hub.cond:
                self.proc = p
                self.sent, self.sent_n, self.last_words, self.asked = {}, 0, '', False
                self.hub.stats['sessions'] += 1
            threading.Thread(target=self._idle, args=(p,), daemon=True).start()
            why = ''
            try:
                self._read(p)
            finally:
                pour_away(p)
                self._end(p)
                why = ((p.stderr.read() or b'').decode(errors='replace').strip()[-300:] if p.stderr else '') or self.last_words
                if why not in ('', 'stdin ended'):     # this server did not end it
                    print('live: %s: the live session ended: %s' % (self.name, why), file=sys.stderr, flush=True)
                with self.hub.cond:
                    empty = 0 if self.last_frame or self.screen != 'shown' else empty + 1
                    self.proc, self.session, self.last_frame = None, None, None   # its picture ends with it
                    held, self.screen = self.screen, 'shown'
                    self.takes = frozenset()
                    lost, self.sent = list(self.sent.values()), {}
                    self.hub.stats['ended'] = why
                for what, grant in lost:
                    self.refused(what, grant, 'the live session ended before it was sent')
                if held != 'shown':
                    self.hub.emit(self.name, 'status', {'screen': 'shown'})
                self.hub.emit(self.name, 'status', {'live': 0, 'why': why or 'the live session ended'},
                              told={'live': 0, 'why': 'the live session ended'})
            if not self._rest(RETRY_S[min(empty, len(RETRY_S) - 1)]):
                return

    def _rest(self, seconds: int) -> bool:
        """wait before the next live session, not past the moment somebody comes to watch or holds the device; False: the
        server stops"""
        for _ in range(seconds):
            if self.hub.stopped.wait(1.0):
                return False
            with self.hub.cond:
                if self.asked or self.lease_live():
                    return True
        return True

    def _idle(self, p: subprocess.Popen):
        while p.poll() is None:
            if not self.needed() or self.test_began() and not self.leased():
                self._end(p)
                return
            time.sleep(1.0)

    def _end(self, p: subprocess.Popen):
        if p.poll() is None:
            try:
                with self.wlock:
                    p.stdin.close()       # the session ends at the end of its stdin
                p.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                p.kill()                  # this process's own child, by its handle
                p.wait(timeout=10)

    def _read(self, p: subprocess.Popen):
        out = p.stdout
        while True:
            got = read_record(out)
            if got is None:
                return                        # the end, or framing lost: the session ends (SEC re-check N1)
            rec, body = got
            if rec.get('cmd') == 'live' and isinstance(rec.get('ended'), str):     # its last line
                self.last_words = rec['ended'][:300]
                continue
            if 'live' in rec:
                ok, sessions = self.hub.sessions()
                sid = sessions.get(self.name) if ok else None
                size = (int(rec.get('w') or 0), int(rec.get('h') or 0))
                with self.hub.cond:
                    if size != self.size:
                        self.orientation = None       # the other screen of a phone that folds: its first frame says it
                    self.size = size
                    if sid is None or any(s != sid for s, _ in self.recent_calls):
                        self.recent_calls.clear()     # another session's calls: a reused name is another device
                    if sid is None or sid != self.session:
                        self.last_frame = None        # and another session's picture
                    self.session = sid
                    self.screen = 'shown'         # a session starts with its screen shown: a hold says so itself
                    kinds = rec.get('inputs')     # a core from before typing on the live session does not say
                    self.takes = frozenset(k for k in kinds if isinstance(k, str)) if isinstance(kinds, list) else frozenset()
                self.hub.emit(self.name, 'status', self.live_status())
            elif 'frame' in rec and body:
                with self.hub.cond:
                    self.seq += 1
                    self.hub.stats['frames'] += 1
                    self.hub.stats['frame_bytes'] = len(body)
                    if isinstance(rec.get('w'), int) and isinstance(rec.get('h'), int):
                        self.frame_size = (rec['w'], rec['h'])
                    turned = rec.get('orientation') in (1, 2, 3, 4) and rec['orientation'] != self.orientation
                    if turned:
                        self.orientation = rec['orientation']
                if turned:
                    self.hub.emit(self.name, 'status', {'orientation': self.orientation})
                head = {'frame': self.seq, 'device_frame': rec.get('frame'), 'w': rec.get('w'), 'h': rec.get('h'),
                        'type': rec.get('type') or 'image/jpeg', 'presented_unix_ms': rec.get('presented_unix_ms'),
                        'read_unix_ms': round(time.time() * 1000, 1)}
                # when it was rendered, on the scene's media clock: the page pairs them. Only with the scene source on: it
                # is the box's monotonic clock, which tells a viewer the box's boot time and which devices share a box
                # without the scene nothing reads it.
                if 'scene' in SOURCES and (media := frame_media(rec.get('media'))) is not None:
                    head['media'] = media
                with self.hub.cond:
                    self.last_frame = (self.hub.tag(self.name, 'frames', head, body), body)
                    self.last_frame_at = time.time()
                self.hub.emit(self.name, 'frames', head, body)
            elif isinstance(rec.get('screen'), str):
                self._screen(rec['screen'])
            elif 'call' in rec and isinstance(rec.get('row'), dict):
                row = rec['row']
                by = row.get('by') if row.get('by') in ('agent', 'person') else None
                with self.hub.cond:
                    if 'posture' in (row.get('argv') or [])[:4]:
                        self.hub.forget_list()            # folded: the page asks for the devices now, and its buttons name what is left
                    sid = self.session
                    head = {'call': rec['call'], 'session': sid, 'by': by, 'row': row}
                    if row.get('status') == 'held':
                        head['status'] = 'held'           # the agent tried while a person drove: it never ran
                    if by == 'person' and (grant := self._mine(row.get('argv'))):
                        head['grant'] = grant
                    self.recent_calls.append((sid, (self.hub.tag(self.name, 'calls', head, b''), b'')))
                    if by == 'agent' or by is None and not self.lease_live():
                        self.last_agent_call = time.monotonic()   # an agent's call (a core that does not say: none of ours)
                self.hub.emit(self.name, 'calls', head)
            elif 'input' in rec:
                head = {k: rec.get(k) for k in ('input', 'kind', 'ok', 'sent_ms', 'error') if k in rec}
                with self.hub.cond:
                    self.hub.stats['input_errors'] += not rec.get('ok')
                    sent = self.sent.pop(rec['input'], None) if isinstance(rec.get('input'), int) else None
                if sent:                              # what the person sent: its kind and its points, for the rail
                    what, grant = sent
                    head.update(said(what))
                    head.update(by='person', grant=grant)
                self.hub.emit(self.name, 'input', head)

    def live_status(self) -> dict:
        """the status record of a live session that runs"""
        return {'live': 1, 'w': self.size[0], 'h': self.size[1], 'session': self.session,
                **({'orientation': self.orientation} if self.orientation else {})}

    def _screen(self, screen: str):
        """a screen record of the live session: the app went Home, the device locked, the display stopped drawing (no frame
        comes until it is shown again), or it is shown. For a held screen the newest frame becomes a plain one of the same
        size, and a look kept from before the hold is let go (a posted still stays), so neither a viewer who joins now nor a
        still gets the picture from before the hold: with no frame of the session, a still is a new look. The plain frame is
        made before the screen is marked held, so nothing reads the old frame in between. The record's error text is the
        core's and never goes on. shown: the next frame replaces the plain one."""
        if screen not in SCREENS:
            return
        with self.hub.cond:      # this reader thread is the only writer of screen, frame_size and last_frame
            if screen == self.screen:
                return
            w, h = self.frame_size if self.last_frame else (0, 0)    # no frame of this session: none to replace
        held = screen != 'shown'
        body = plain_jpeg(w, h) if held and 0 < w <= PLAIN_MOST and 0 < h <= PLAIN_MOST else None
        now = round(time.time() * 1000, 1)
        with self.hub.cond:
            self.screen = screen
            if held:
                kept = self.hub.stills.get(self.name)
                if kept and kept[3] != float('inf'):
                    del self.hub.stills[self.name]                  # a look from before the hold
                if body is None:
                    self.last_frame = None
                else:
                    self.seq += 1
                    head = {'frame': self.seq, 'device_frame': None, 'w': w, 'h': h, 'type': 'image/jpeg',
                            'presented_unix_ms': now, 'read_unix_ms': now}
                    self.last_frame = (self.hub.tag(self.name, 'frames', head, body), body)
                    self.last_frame_at = time.time()
        if body is not None:
            self.hub.emit(self.name, 'frames', head, body)
        self.hub.emit(self.name, 'status', {'screen': screen})

    def refused(self, what: dict, grant: str, why: str):
        """tell the streams an input of a person's did not reach the device: never dropped without a word"""
        self.hub.emit(self.name, 'input', {'input': 0, **said(what), 'ok': False, 'error': why[:200], 'by': 'person', 'grant': grant})

    def _mine(self, argv) -> str | None:
        """under cond: the grant of the oldest CLI input this server ran for a page whose verb argv names, taken off the
        list; None for a call none of ours made (a shell's). An input whose row never came (refused before the log) ages out."""
        now = time.monotonic()
        while self.mine and self.mine[0]['ended'] and now - self.mine[0]['ended'] > MINE_S:
            self.mine.popleft()
        if not isinstance(argv, list):
            return None
        for i, m in enumerate(self.mine):
            if (tuple(argv) if m['verb'][0] == 'type' else tuple(argv[:len(m['verb'])])) == m['verb']:
                del self.mine[i]
                return m['grant']
        return None

    def touch(self, what: dict, grant: str = 'host', owner: str | None = None) -> str:
        """send an input down the live session's stdin now: '' when sent, else 'no-session' (no session runs), 'full' (INPUT_QUEUE
        lines of it are still unanswered) or 'given-back' (owner, the hold id it was sent under, no longer holds the device).
        The line names owner: the core sends it only while owner holds the device, so a line still on its way when the person
        gives the device back, or their link is revoked, lands nowhere. grant: the grant whose page sent it."""
        with self.hub.cond:
            p = self.proc
            if owner is None or owner != self.hold_owner:
                return 'given-back'
        if not p or p.poll() is not None:
            return 'no-session'
        try:
            with self.wlock:
                with self.hub.cond:
                    if len(self.sent) >= INPUT_QUEUE:   # a backlog of typing would land long after the person stopped
                        return 'full'
                    self.sent_n += 1
                    self.sent[self.sent_n] = ({**said(what), 't': time.time()}, grant)   # never typed text
                p.stdin.write((json.dumps({**what, 'owner': owner}) + '\n').encode())
                p.stdin.flush()
        except OSError:
            return 'no-session'
        return ''

    def drain(self):
        """drop the inputs queued here and not yet sent (a give-back's, a revoke's), each said on the streams"""
        dropped = []
        with self.hub.cond:
            while True:
                try:
                    _, how, what, mine = self.inputs.get_nowait()
                except queue.Empty:
                    break
                self.waiting -= 1
                if mine in self.mine:
                    self.mine.remove(mine)        # never run: no calls row will name it
                dropped.append(({'kind': 'type'} if how == 'cli' and mine['verb'][0] == 'type' else
                                said(what) if how == 'touch' else {'kind': mine['verb'][-1]}, mine['grant']))
        for what, grant in dropped:
            self.refused(what, grant, REFUSED['given-back'])

    def cut(self):
        """end the live session at once (its process, by its handle): what it has not sent yet goes with it"""
        with self.hub.cond:
            p = self.proc
        if p and p.poll() is None:
            p.kill()

    # the input lease, and the core's hold that goes with it
    def lease_live(self) -> bool:
        """under cond"""
        return bool(self.lease) and time.monotonic() < self.lease_until

    def take_lease(self, held: str | None) -> tuple[str | None, str]:
        """(the lease, '') or (None, why). A take holds the device in the core, under the lease's own hold id, before the lease
        is handed out, so an agent's next call already fails fast; a renewal holds it again at once (a give-back of an earlier
        lease cannot have ended it: it names its own id)."""
        with self.take_lock:
            with self.hub.cond:
                if self.lease_live() and held != self.lease:
                    return None, 'in-use'
                new = not self.lease_live()
                owner = secrets.token_hex(8) if new else self.hold_owner
            why = self.hub.hold(self, owner)
            if why and new:
                return None, why                   # a renewal that failed keeps its lease: the next input renews the hold
            now = time.monotonic()
            with self.hub.cond:
                if new:
                    self.lease, self.hold_owner = secrets.token_urlsafe(12), owner
                self.lease_until = now + LEASE_S
                self.wanted = now
        if new:
            self.hub.emit(self.name, 'status', {'driven': 'person'})
        self.want_session()
        return self.lease, ''

    def drop_lease(self, held: str | None = None) -> str | None:
        """the dropped lease's hold id when the lease (the one named, or any with None) was live and is now dropped; else None"""
        with self.hub.cond:
            if not self.lease_live() or (held is not None and held != self.lease):
                return None
            owner = self.hold_owner or ''
            self.lease, self.lease_until, self.hold_owner = None, 0.0, None
        self.hub.emit(self.name, 'status', {'driven': None})
        return owner

    def holds(self, held: str | None) -> bool:
        with self.hub.cond:
            ok = bool(held) and held == self.lease and time.monotonic() < self.lease_until
            if ok:
                self.lease_until = self.wanted = time.monotonic()
                self.lease_until += LEASE_S
        if ok:
            self.hub.renew_hold(self)
        return ok

    def source(self, kind: str) -> Source:
        with self.hub.cond:
            s = self.sources.get(kind)
            if s is None:
                s = self.sources[kind] = SOURCES[kind](self)
        s.start()   # a source that ran down (no watcher for a while) starts again; start() is idempotent
        return s


class Stream:
    """One browser's held response: per device, the records not yet written, in emit order.

    A big source's catch-up (Source.big) does not count toward QUEUE_BYTES, and once it is queued it goes out whole: records
    that outgrow the queue behind it are dropped, and the source starts again when the catch-up is out. So a browser always
    gets a SNAPSHOT, however large the base and slow the link. Its memory is bounded by VIEWER_BYTES +
    QUEUE_BYTES and, over all browsers, by QUEUED_BYTES: a catch-up that finds no room is not queued, and the tile shows frames."""

    def __init__(self, hub: 'Hub', wants: dict[str, set[str]], session: str | None = None, owner: str | None = None, drives: bool = False):
        self.hub, self.wants, self.drives = hub, wants, drives        # drives: whoever opened it may drive the device, not only watch it
        self.id = secrets.token_hex(8)       # the page names its stream by this (X-Frostline-Stream) to turn pictures off
        self.owner = owner                   # the token that opened it (a grant's id, or 'host'): only it may
        self.paused: set[str] = set()        # devices whose pictures this browser draws from their scene instead
        self.slow: dict[str, float] = {}     # devices it gets a picture of each SLOW_PICTURE_S: when the last went
        self.held: dict[str, tuple] = {}     # of those, the newest picture not sent yet (it goes when its time comes)
        self.session = session               # a grant's: it hears this device session only. None: the host's, which hears all
        self.queues: dict[str, deque] = {d: deque() for d in wants}    # (kind, record, whether it is a big catch-up's)
        self.qbytes: dict[str, int] = dict.fromkeys(wants, 0)          # queued and being written, without the catch-ups'
        self.ahead: dict[str, int] = dict.fromkeys(wants, 0)           # catch-up records not yet written
        self.bytes = 0                                                 # everything queued and being written, catch-ups too
        self.spent: dict[str, int] = dict.fromkeys(wants, 0)           # bytes sent, and the least a device starts from (_begin)
        self.floor = 0                                                 # where the device served last stood before that
        self.out: tuple[str, tuple] | None = None                      # the record being written: its device and its entry
        self.was: dict[str, str] = {}                                  # the kind each device was sent last
        self.stale: set[str] = set()                                   # cut behind a catch-up: starts again after it
        # devices whose big sources this browser has no base for -> when to try again (inf: open_stream has not started them
        # yet); a SNAPSHOT tries at once. Their records are not queued: without the base they mean nothing
        self.short: dict[str, float] = {d: float('inf') for d, ks in wants.items() if any(SOURCES[k].big for k in ks if k in SOURCES)}
        self.busy: set[str] = set()                                    # of those, the ones told that there is no room

    def hears(self, session: str | None) -> bool:
        return self.session is None or session == self.session

    def _begin(self, name: str):
        """under hub.cond: name is about to have something queued: quiet time before saved it nothing up"""
        if not self.queues[name]:
            self.spent[name] = max(self.spent[name], self.floor)

    def put(self, name: str, kind: str, rec: tuple[bytes, bytes], first: bool = False, catchup: bool = False):
        """under hub.cond: queue rec for name (at the front with first); every queued record goes in here and out through _out"""
        self._begin(name)
        entry = (kind, rec, catchup)
        if first:
            self.queues[name].appendleft(entry)
        else:
            self.queues[name].append(entry)
        n = len(rec[1]) + len(rec[0])
        self.bytes += n
        if catchup:
            self.ahead[name] += 1
        else:
            self.qbytes[name] += n
        self.hub.queue_in(name, rec)

    def _out(self, name: str, entry: tuple) -> tuple[bytes, bytes]:
        _, rec, catchup = entry
        n = len(rec[1]) + len(rec[0])
        self.bytes -= n
        if catchup:
            self.ahead[name] -= 1
        else:
            self.qbytes[name] -= n
        self.hub.queue_out(name, rec)
        return rec

    def _drop(self, name: str, which):
        """take the entries which(entry) names off name's queue. A dropped scene-busy was never told: busy forgets it, so the
        next try tells it again"""
        kept: deque = deque()
        for e in self.queues[name]:
            if which(e):
                self._out(name, e)
                if e[0].startswith('status '):
                    self.busy.discard(name)
            else:
                kept.append(e)
        self.queues[name] = kept

    def offer(self, name: str, kind: str, rec: tuple[bytes, bytes], lossless: bool):
        """under hub.cond"""
        if lossless and name in self.stale or name in self.short and kind in SOURCES and SOURCES[kind].big:
            return                           # covered by the snapshot this device's sources start again from
        if kind == 'frames' and name in self.paused:
            return                           # the page draws this device from its scene: no pictures until it asks again
        if kind == 'frames' and name in self.slow:
            if time.monotonic() - self.slow[name] < SLOW_PICTURE_S:
                self.held[name] = rec        # latest wins; next() sends it when its time comes
                return
            self.slow[name] = time.monotonic()
            self.held.pop(name, None)
        if not lossless:                     # latest wins: an unsent record of the same kind is dropped, the new one goes last
            self.drop(name, kind)
        self.put(name, kind, rec)
        if self.qbytes[name] > QUEUE_BYTES or self.bytes > VIEWER_BYTES + QUEUE_BYTES:
            self.resync(name)

    def pictures(self, name: str, on: bool, slow: bool = False):
        """under hub.cond: send name's pictures to this browser (on), one each SLOW_PICTURE_S (slow), or none (the page draws
        its whole screen from the scene). Turned on again, the newest picture goes at once: the page needs it for what it
        could not draw"""
        self.held.pop(name, None)
        if not on:
            self.slow.pop(name, None)
            self.paused.add(name)
            self.drop(name, 'frames')
            return
        was_off = name in self.paused
        self.paused.discard(name)
        if slow:
            self.slow.setdefault(name, float('-inf'))   # none has gone yet (0.0 is a time: the clock starts with the machine)
        elif self.slow.pop(name, None) is None and not was_off:
            return
        dev = self.hub.devices.get(name)
        if dev and dev.last_frame and dev.session and self.hears(dev.session):
            self.offer(name, 'frames', dev.last_frame, False)

    def drop(self, name: str, kind: str):
        """under hub.cond: take the unsent record of a latest-wins kind back"""
        q = self.queues[name]
        for i, e in enumerate(q):
            if e[0] == kind:
                del q[i]
                self._out(name, e)
                return

    def resync(self, name: str):
        """under hub.cond: the device's queue is cut; its lossless sources start again from their snapshots, after the
        catch-up that is still going out, if one is"""
        self.hub.stats['resyncs'] += 1
        if self.ahead[name]:
            self._drop(name, lambda e: not e[2])
            self.stale.add(name)
        else:
            self._restart(name)

    def again(self, name: str):
        """under hub.cond: name's lossless sources start again because the page asks for them, not because the queue is full: a picture that
        waits, an answer to a touch and what the device last said of itself stay, for nothing would bring them once more"""
        def starts(e):
            return e[0] == 'status scene' or e[0] in SOURCES and SOURCES[e[0]].lossless
        self.hub.stats['resyncs'] += 1
        if self.ahead[name]:
            self._drop(name, lambda e: not e[2] and starts(e))
            self.stale.add(name)
        else:
            self._restart(name, starts)

    def _restart(self, name: str, which=lambda e: True):
        self._drop(name, which)
        self.stale.discard(name)
        dev = self.hub.devices.get(name)
        for kind in sorted(self.wants[name]):
            src = dev.sources.get(kind) if dev else None
            if src and src.lossless:
                self.start(name, src, resync=True)

    def start(self, name: str, src: Source, resync: bool = False):
        """under hub.cond: queue what a browser gets first from src (hub.cond is re-entrant: a snapshot takes it too). A big
        source with no base yet is put off until it has one, and one with no room for it is tried again later: the browser is
        told its scene is off, and shows frames"""
        if not self.hears(src.session()):        # another session's, or not known yet
            if src.big:
                self.short[name] = time.monotonic() + SCENE_SHORT_S
            return
        if src.big and not src.ready():
            if resync:
                self.put(name, src.kind, (self.hub.line(name, src.kind, {'resync': src.kind}), b''))
            self.short[name] = time.monotonic() + SCENE_SHORT_S
            return
        recs = src.snapshot()
        if src.big:
            fits = self.bytes + sum(len(h) + len(b) for h, b in recs) <= VIEWER_BYTES
            new, room = self.hub.fresh(recs), QUEUED_BYTES - QUEUED_LIVE
            # one device's catch-ups take at most half the shared room, so slow viewers of one cannot keep another's out (L1)
            if not fits or self.hub.queued + new > room or self.hub.queued_for.get(name, 0) + new > room // 2:
                if name not in self.busy:
                    self.busy.add(name)
                    self.put(name, 'status ' + src.kind, (self.hub.line(name, 'status', {src.kind: 0, 'why': 'scene-busy'}), b''))
                self.short[name] = time.monotonic() + SCENE_SHORT_S
                self.hub.stats['scene_short'] += 1
                return
            resync = resync or name in self.busy
            self.busy.discard(name)
            self.short.pop(name, None)
        if resync:
            self.put(name, src.kind, (self.hub.line(name, src.kind, {'resync': src.kind}), b''), catchup=src.big)
        for rec in recs:
            self.put(name, src.kind, rec, catchup=src.big)

    def next(self) -> tuple[bytes, bytes] | None:
        """under hub.cond, once the last one is written: the next record to write. The device that was sent the fewest bytes goes
        first, so one with large records leaves the others their share. Of a device, its small records go first, then its scene
        and its pictures by turns, so its tile moves while a large catch-up goes out."""
        if self.out:
            name, entry = self.out
            self.out = None
            self._out(name, entry)
            if name in self.stale and not self.ahead[name]:
                self._restart(name)
        now = time.monotonic()
        for name in [n for n in self.held if now - self.slow.get(n, 0.0) >= SLOW_PICTURE_S]:
            self.slow[name] = now
            self.drop(name, 'frames')
            self.put(name, 'frames', self.held.pop(name))
        for name in [n for n, at in self.short.items() if at <= now]:
            dev = self.hub.devices.get(name)
            for kind in sorted(self.wants[name]):
                src = dev.sources.get(kind) if dev else None
                if src and src.big:
                    self.start(name, src)
        waiting = [n for n, q in self.queues.items() if q]
        if not waiting:
            return None
        name = min(waiting, key=lambda n: self.spent[n])
        q = self.queues[name]
        # each record's lane: within one they keep their order (what a browser is told of its scene comes between the scene's
        # records, where it happened), and a scene and its pictures take turns
        lanes = [BIG_LANE.get(e[0], '') for e in q]
        at = lanes.index('') if '' in lanes else next((i for i, x in enumerate(lanes) if x != self.was.get(name)), 0)
        # with --drawn what the device did since the scene's base goes before a picture: over a slow line one picture is a second,
        # and the page draws from the scene
        if '' not in lanes and drawn_on() and 'scene' in lanes and not q[lanes.index('scene')][2]:
            at = lanes.index('scene')
        entry = q[at]
        del q[at]
        if lanes[at]:
            self.was[name] = lanes[at]
        size = len(entry[1][0]) + len(entry[1][1])
        sent = self.hub.stats['sent']
        kind = entry[0].split(' ')[0]
        sent[kind] = sent.get(kind, 0) + size
        self.out, self.floor = (name, entry), self.spent[name]
        self.spent[name] += size
        return entry[1]

    def close(self):
        """under hub.cond"""
        if self.out:
            self._out(*self.out)
            self.out = None
        for name in self.queues:
            self._drop(name, lambda e: True)


class Hub:
    def __init__(self, cli: str | list[str], token: str):
        self.cli = [cli] if isinstance(cli, str) else list(cli)
        self.token = token
        self.review: str | None = None       # the review server's page, linked from the canvas
        self.cond = threading.Condition()
        self.devices: dict[str, Device] = {}
        self.streams: set[Stream] = set()
        self.grants: dict[str, dict] = {}          # token -> {id, device, session, drive, until}
        self.on_revoke: list = []                    # called with a revoked grant's id (the server ends its connections)
        self.streams_of: dict[str, int] = {}         # open streams by the token's grant id ('' for the host)
        self.jobs: list[dict] = []
        self.stopped = threading.Event()
        self.listing: tuple[float, list] = (0.0, [])
        self.list_asked: Future | None = None        # the `device list` under way, for everybody who asks while it runs
        self.apps: tuple[float, list] = (0.0, [])
        self.stills: dict[str, tuple] = {}   # name -> (body, type, unix, taken (monotonic; posted: inf), a look's session)
        self.queue_of: dict[int, list[int]] = {}      # id of a queued record -> [how many queues hold it, its bytes]
        self.queued = 0                             # the bytes of them, each record once
        self.queued_for: dict[str, int] = {}        # and of each device
        self.stats = {'sessions': 0, 'frames': 0, 'frame_bytes': 0, 'inputs': 0, 'input_ms': [], 'input_errors': 0,
                      'streams': 0, 'records': 0, 'resyncs': 0, 'ended': None, 'scene_sessions': 0,
                      'scene_held_peak': 0, 'scene_short': 0, 'queued_peak': 0, 'sent': {}}
        self.needs: dict[str, dict | None] = {}     # the agents' asks last told to the streams, by device
        self.key = key_id(token)
        self.proof_budget: dict[str, tuple[float, float]] = {}   # address -> (proofs it may still ask now, when that was)
        self.edge_budget: dict[str, tuple[float, float]] = {}    # the same, for an edge's checked proofs (EDGE_CHECK_BURST)
        threading.Thread(target=self._check_grants, name='grants', daemon=True).start()
        threading.Thread(target=self._watch_needs, name='needs', daemon=True).start()

    def _check_grants(self):
        """end every grant whose device's session ended or changed: a grant is for the session it was made for, never a later
        device of the same name (a take-over's reused name). When `device list` fails, every grant ends (closed, not open)."""
        while not self.stopped.wait(GRANT_CHECK_S):
            with self.cond:
                if not self.grants:
                    continue
            ok, sessions = self.sessions()
            with self.cond:                   # a list that could not be read ends every grant: no session is proven
                gone = [g['id'] for g in self.grants.values() if not ok or sessions.get(g['device']) != g['session']]
            for gid in gone:
                try:
                    self.revoke(gid)
                except Exception as e:             # one grant's failure never ends the thread that ends the rest
                    print('grants: ending %s failed: %s' % (gid, type(e).__name__), file=sys.stderr, flush=True)

    def sessions(self) -> tuple[bool, dict[str, str]]:
        """(read, {device: its session}) from `device list`, uncached"""
        rc, reply, _ = self.run(['device', 'list'], timeout=30)
        out = {}
        for d in (reply or {}).get('devices') or []:
            if isinstance(d, dict) and not d.get('internal') and d.get('session'):
                out[d.get('device') or SOLO] = str(d['session'])
        ok = rc == 0 and reply is not None
        with self.cond:
            for name in [n for n, kept in self.stills.items() if ok and kept[4] != out.get(n)]:
                del self.stills[name]         # of a session that ended: the name is another device now
        return ok, out

    def _watch_needs(self):
        """while some browser streams, read the device list now and then and tell it each agent's ask as it starts and ends"""
        while not self.stopped.wait(NEEDS_POLL_S):
            with self.cond:
                watched = {n for s in self.streams for n in s.wants}
            if not watched:
                continue
            listed = self.list_devices()
            if listed is None:
                continue                          # no answer: what each agent asks stays as it was told
            rows = {r['name']: r for r in listed}
            for name in watched:
                row = rows.get(name, {})
                now = row.get('needs')
                with self.cond:
                    told = self.needs.get(name)
                    self.needs[name] = now
                if now != told:
                    self.emit(name, 'status', {'needs': now}, session=row.get('session'))

    # the core's hold: while a person drives, an agent's calls on the device fail fast
    def hold(self, dev: Device, owner: str | None) -> str:
        """hold dev in the core for HOLD_S under owner (a lease's hold id); '' or why not"""
        argv = [*device_argv(dev.name), 'device', 'hold', '--seconds', str(HOLD_S)] + (['--owner', owner] if owner else [])
        with dev.procs:                           # one of the device's CLI process slots, as its input's
            rc, reply, why = self.run(argv, timeout=LAND_S)
        if rc:
            return why or 'the device could not be held'
        until = (reply or {}).get('until')        # the core's own end of the hold: a take that waited for the earlier
        if isinstance(until, bool) or not isinstance(until, (int, float)) or not math.isfinite(until):   # person's line
            until = time.time()                   # holds from its answer; one not told is renewed at the next input
        left = until - time.time()
        with self.cond:
            dev.held_until = time.monotonic() + min(max(left, 0.0), HOLD_S)
        return ''

    def renew_hold(self, dev: Device):
        """renew the core's hold in the background once half of it is gone"""
        with self.cond:
            if dev.held_until - time.monotonic() > HOLD_S / 2 or not dev.hold_owner:
                return
            dev.held_until = time.monotonic() + HOLD_S   # one renewal at a time; a failed one is retried by a later input
            owner = dev.hold_owner
        threading.Thread(target=self._renew, args=(dev, owner), daemon=True).start()

    def _renew(self, dev: Device, owner: str):
        """the renewal of owner's hold, once no take or give-back runs on dev: none when its lease is gone meanwhile"""
        with dev.take_lock:
            with self.cond:
                if dev.hold_owner != owner or not dev.lease_live():
                    return
            self.hold(dev, owner)

    def release(self, dev: Device, owner: str, note: str | None, via: str = 'host') -> dict:
        """end the core's hold of the lease whose hold id is owner (a later lease's hold stays); a note answers the agent's open
        ask -> {"answered": bool}, with an error when it failed. The note goes on stdin (--note-stdin), never on the command line
        a process list shows; via says whose page gave it back (host or grant)."""
        with self.cond:
            if dev.hold_owner is None:
                dev.held_until = 0.0
        argv = [*device_argv(dev.name), 'device', 'release', '--via', via] + (['--owner', owner] if owner else [])
        if note:
            argv.append('--note-stdin')
        with dev.take_lock, dev.procs:
            rc, reply, why = self.run(argv, timeout=LAND_S, stdin=note.encode() + b'\n' if note else None)
        if rc:
            return {'answered': False, 'error': why or 'the device could not be released'}
        if (reply or {}).get('held_by_other'):   # another person took it since: their hold stays, the note reached nobody
            return {'answered': False, 'held_by_other': True}
        done = {'answered': bool((reply or {}).get('answered'))}
        if (reply or {}).get('landed') is False:
            done['landed'] = False               # a line of theirs was still being sent
        return done

    def give_back(self, dev: Device, owner: str, note: str | None = None, via: str = 'host') -> dict:
        """a dropped lease's give-back: its queued input goes, the core ends its hold (its next line is sent nowhere) and answers
        once the line being sent has landed; a give-back that failed or did not see it land ends the live session, so nothing
        of theirs is sent after"""
        dev.drain()
        done = self.release(dev, owner, note, via)
        if done.get('error') or done.get('landed') is False:
            dev.cut()
        return done

    def stop(self):
        self.stopped.set()
        with self.cond:
            devs = list(self.devices.values())
            self.cond.notify_all()
        for d in devs:
            p = d.proc
            if p:
                d._end(p)
            for src in list(d.sources.values()):
                src.stop()

    def device(self, name: str) -> Device:
        with self.cond:
            d = self.devices.get(name)
            if d is None:
                d = self.devices[name] = Device(self, name)
            return d

    def watchers(self, name: str) -> int:
        """under cond"""
        return sum(1 for s in self.streams if name in s.wants)

    @staticmethod
    def tag(name: str, kind: str, head: dict, body: bytes) -> bytes:
        """a record's line: its device and source are this server's, last, so no record names another (SEC re-check N1)"""
        h = {**head, 'device': name, 'source': kind}
        if body:
            h['bytes'] = len(body)
        return json.dumps(h, separators=(',', ':')).encode() + b'\n'

    # every browser's queued records, each counted once: the queues share one object (under cond)
    def queue_in(self, name: str, rec: tuple[bytes, bytes]):
        h = self.queue_of.get(id(rec))
        if h:
            h[0] += 1
            return
        n = len(rec[0]) + len(rec[1])
        self.queue_of[id(rec)] = [1, n]
        self.queued += n
        self.queued_for[name] = self.queued_for.get(name, 0) + n
        self.stats['queued_peak'] = max(self.stats['queued_peak'], self.queued)

    def queue_out(self, name: str, rec: tuple[bytes, bytes]):
        h = self.queue_of[id(rec)]
        h[0] -= 1
        if not h[0]:
            del self.queue_of[id(rec)]
            self.queued -= h[1]
            left = self.queued_for.get(name, 0) - h[1]
            if left > 0:
                self.queued_for[name] = left
            else:
                self.queued_for.pop(name, None)

    def fresh(self, recs: list[tuple[bytes, bytes]]) -> int:
        """the bytes recs would add to queued"""
        return sum(len(r[0]) + len(r[1]) for r in recs if id(r) not in self.queue_of)

    def shed(self):
        """under cond: while the queues are past QUEUED_BYTES, cut the longest (its catch-up, if one is going out, stays)"""
        for _ in range(sum(len(s.wants) for s in self.streams)):
            if self.queued <= QUEUED_BYTES:
                return
            n, s, name = max(((s.qbytes[d], s, d) for s in self.streams for d in s.wants), key=lambda x: x[0])
            if not n:
                return
            s.resync(name)

    def line(self, name: str, kind: str, head: dict) -> bytes:
        return self.tag(name, kind, head, b'')

    def emit(self, name: str, kind: str, head: dict, body: bytes = b'', session: str | None = None, told: dict | None = None):
        """give the record to every stream that wants it. A grant's hears its own device session only: session, else the one the
        device's live session serves (none is running: its ends and refusals are still said). told: what a grant's streams
        get instead of head, when head carries the CLI's own words (a grant's holder may be outside the account: they get
        fixed words, the host's own streams the details)"""
        rec = (self.tag(name, kind, head, body), body)
        grants_rec = (self.tag(name, kind, told, body), body) if told is not None else rec
        slot = 'status ' + next(iter(head)) if kind == 'status' else kind    # a newer status takes the place of one about the same
        src = SOURCES.get(kind)
        lossless = kind in ALWAYS and kind != 'status' or bool(src and src.lossless)
        with self.cond:
            dev = self.devices.get(name)
            of = session if session is not None else dev.session if dev else None
            for s in self.streams:
                kinds = s.wants.get(name)
                if kinds is not None and (kind in kinds or kind in ALWAYS) and (s.hears(of) or of is None and kind not in SOURCES):
                    if 'live' in head:
                        s.drop(name, 'frames')       # of the live session before: never after this
                    s.offer(name, slot, rec if s.session is None else grants_rec, lossless)
            self.shed()
            self.cond.notify_all()

    def open_stream(self, wants: dict[str, set[str]], session: str | None = None, owner: str | None = None, drives: bool = False) -> Stream:
        s = Stream(self, wants, session, owner, drives)
        with self.cond:
            self.streams.add(s)
            self.stats['streams'] += 1
        for name, kinds in wants.items():
            dev = self.device(name)
            for kind in sorted(kinds):
                src = dev.source(kind)
                with self.cond:                       # its snapshot and what is emitted after it, in one order
                    s.start(name, src)
                src.ask_rows()
            with self.cond:
                if dev.proc and dev.size[0] and s.hears(dev.session):
                    s.put(name, 'status live', (self.line(name, 'status', dev.live_status()), b''), first=True)
                    if dev.screen != 'shown':   # after the live status, which a page takes as its screen shown
                        s.put(name, 'status screen', (self.line(name, 'status', {'screen': dev.screen}), b''))
        return s

    def stream_pictures(self, sid: str, owner: str, name: str, on: bool, slow: bool = False) -> bool:
        """stream sid's pictures of name on, slow or off; False when no open stream of owner's has that id and device"""
        with self.cond:
            s = next((x for x in self.streams if x.id == sid and x.owner == owner and name in x.wants), None)
            if s is None:
                return False
            s.pictures(name, on, slow)
            self.cond.notify_all()
            return True

    def stream_again(self, sid: str, owner: str, name: str) -> bool:
        """stream sid gets name's sources from their start, and its other devices go on; False when no open stream of owner's has that
        id and device"""
        with self.cond:
            s = next((x for x in self.streams if x.id == sid and x.owner == owner and name in x.wants), None)
            if s is None:
                return False
            s.again(name)
            self.cond.notify_all()
            return True

    def close_stream(self, s: Stream):
        with self.cond:
            self.streams.discard(s)
            s.close()

    # grants
    def grant(self, device: str, minutes: float, drive: bool = True, exclusive: bool = False) -> dict | None:
        """a grant for device's current session; None when the device has none now. exclusive: the device's other grants end
        first (a take-over's: a later take-over that replays onto the same device session is another person's)"""
        ok, sessions = self.sessions()
        if not ok or device not in sessions:
            return None
        if exclusive:
            with self.cond:
                others = [g['id'] for g in self.grants.values() if g['device'] == device]
            for gid in others:
                self.revoke(gid)
        tok = secrets.token_urlsafe(TOKEN_BYTES)
        g = {'id': secrets.token_hex(8), 'device': device, 'session': sessions[device], 'drive': drive,
             'until': time.monotonic() + minutes * 60, 'key': key_id(tok)}
        with self.cond:
            self.grants = {t: v for t, v in self.grants.items() if v['until'] > time.monotonic()}
            self.grants[tok] = g
        return {'token': tok, 'id': g['id'], 'device': device, 'drive': drive, 'seconds': round(minutes * 60)}

    def revoke(self, gid: str) -> bool:
        """end a grant; its device's lease, the core's hold, the device's input not yet run and every connection the grant
        holds go with it, whoever holds the lease (the grant's holder, by design: a revoke ends a take-over's driving at once)"""
        with self.cond:
            for t, g in list(self.grants.items()):
                if g['id'] == gid:
                    del self.grants[t]
                    d = self.devices.get(g['device'])
                    break
            else:
                return False
        if d:
            with d.take_lock:                      # a take running now hands its lease out first, and loses it here
                owner = d.drop_lease()             # first: nothing below keeps the lease
            d.drain()
            if owner is not None:
                threading.Thread(target=self.give_back, args=(d, owner, None, 'grant'), daemon=True).start()
        for hook in list(self.on_revoke):
            hook(gid)                              # its requests and streams in flight end now
        return True

    def who(self, presented: str) -> tuple[str, str | None, bool, str] | None:
        """('host', None, True, '') or ('grant', DEVICE, may drive, grant id), or None"""
        if not presented or not presented.isascii():
            return None
        got = presented.encode()
        if hmac.compare_digest(got, self.token.encode()):
            return 'host', None, True, ''
        with self.cond:
            for t, g in self.grants.items():
                if hmac.compare_digest(got, t.encode()) and g['until'] > time.monotonic():
                    return 'grant', g['device'], g['drive'], g['id']
        return None

    def may_prove(self, address: str, edge: bool = False) -> bool:
        """one more proof for address, if its budget has one: PROOF_BURST at once, refilled at PROOF_RATE a second. edge: an
        edge's checked proof of a new connection, from a budget of the edge's own (EDGE_CHECK_BURST, EDGE_CHECK_RATE)"""
        now = time.monotonic()
        burst, rate, budget = (EDGE_CHECK_BURST, EDGE_CHECK_RATE, self.edge_budget) if edge else (PROOF_BURST, PROOF_RATE, self.proof_budget)
        with self.cond:
            def left(a):
                level, at = budget[a]
                return min(burst, level + (now - at) * rate)
            if address not in budget and len(budget) >= PROOF_ADDRESSES:
                for a in [a for a in budget if left(a) >= burst]:
                    del budget[a]          # full again: forgetting it changes nothing
                if len(budget) >= PROOF_ADDRESSES:
                    del budget[min(budget, key=lambda a: budget[a][1])]
            level = left(address) if address in budget else burst
            if level < 1:
                budget[address] = (level, now)
                return False
            budget[address] = (level - 1, now)
            return True

    def prove(self, key: str, host: str, nonce: str) -> str | None:
        """the proof that this server holds the token whose key id is key (the host token, or a grant's while it lasts), for
        host and nonce; None when it holds none"""
        with self.cond:
            now = time.monotonic()
            tokens = [self.token] if hmac.compare_digest(key, self.key) else []
            tokens += [t for t, g in self.grants.items() if g['until'] > now and hmac.compare_digest(key, g['key'])]
        return proof_of(tokens[0], host, nonce) if tokens else None

    def vouched(self, front: str, upstream: str, nonce: str, got: str) -> bool:
        """whether got is the front mark of front, upstream (the request's own Host) and nonce under the host token (never a
        grant's: a grant's holder is no edge of this account), compared in constant time"""
        return hmac.compare_digest(front_of(self.token, front, upstream, nonce).encode(), got.encode())

    def checked(self, key: str, host: str, nonce: str, got: str) -> bool:
        """whether got is an edge's check mark of host and nonce under the host token, on a proof request for the host token"""
        return hmac.compare_digest(key, self.key) & hmac.compare_digest(check_of(self.token, host, nonce).encode(), got.encode())

    def current(self, dev: Device, session: str | None, fresh: bool = True) -> bool:
        """whether session is dev's session now, as `device list` names it. A grant is for one device session: a later device
        of the same name is another device, which it never holds or drives. fresh False (a touch, which goes down the live
        session and so reaches only the session that serves): the session the running live session serves, when one runs"""
        if not session:
            return False
        with self.cond:
            p, serving = dev.proc, dev.session
        if not fresh and p is not None and p.poll() is None and serving is not None:
            return serving == session
        ok, sessions = self.sessions()
        return ok and sessions.get(dev.name) == session

    def session_of(self, who) -> str | None:
        """the device session a grant is for ('' once it has ended: no session's); None for the host"""
        if who[0] == 'host':
            return None
        with self.cond:
            return next((g['session'] for g in self.grants.values() if g['id'] == who[3]), '')

    def stream_slot(self, who) -> bool:
        """count one more stream for who's token, if it may open one"""
        cap = STREAMS_PER_HOST if who[0] == 'host' else STREAMS_PER_GRANT
        with self.cond:
            if self.streams_of.get(who[3], 0) >= cap:
                return False
            self.streams_of[who[3]] = self.streams_of.get(who[3], 0) + 1
            return True

    def stream_done(self, who):
        with self.cond:
            self.streams_of[who[3]] -= 1
            if not self.streams_of[who[3]]:
                del self.streams_of[who[3]]

    # the CLI
    def run(self, argv: list[str], timeout: float = 60, stdin: bytes | None = None) -> tuple[int, dict | None, str]:
        env = {**os.environ, 'FROSTLINE_OUTPUT': 'json'}
        how = {'input': stdin} if stdin is not None else {'stdin': subprocess.DEVNULL}
        try:
            r = subprocess.run([*self.cli, *argv], capture_output=True, timeout=timeout, env=env, **how)
        except subprocess.TimeoutExpired:
            return -1, None, 'timed out'
        out = r.stdout.decode(errors='replace')
        reply = None
        for line in reversed(out.strip().splitlines()):
            try:
                reply = json.loads(line)
                break
            except ValueError:
                continue
        why = '' if r.returncode == 0 else ((reply or {}).get('message') or r.stderr.decode(errors='replace').strip()[-300:])
        return r.returncode, reply if isinstance(reply, dict) else None, why

    def still(self, name: str, session: str | None = None, now: bool = False) -> tuple[tuple[bytes, str, float] | None, str]:
        """the device's last picture: its last streamed frame, else one `look --now` taken now (kept STILL_S while the name's
        device session is the one it was taken in); (None, why). session: a grant's, which gets a picture of that device
        session only. The look takes one of the device's process slots: (None, 'busy') when none is free. now: always the look,
        in the device's own pixels (a streamed frame is smaller), for a person who takes a screenshot."""
        with self.cond:
            dev = self.devices.get(name)
            if not now and dev and dev.last_frame and session in (None, dev.session):
                return (dev.last_frame[1], 'image/jpeg', dev.last_frame_at), ''
            kept = None if now else self.stills.get(name)   # [3]: when it was taken (monotonic); a posted still: inf, kept until replaced
        if kept and kept[3] == float('inf') and session in (None, kept[4]):
            return kept[:3], ''
        if kept and time.monotonic() - kept[3] < STILL_S and session in (None, kept[4]):
            ok, sessions = self.sessions()
            if ok and sessions.get(name) == kept[4]:
                return kept[:3], ''               # a reused name is another device: never its earlier session's look (M1)
        dev = self.device(name)
        if not dev.procs.acquire(blocking=False):
            return None, 'busy'
        try:
            ok, sessions = self.sessions()        # before the look: a look is never named after a session newer than it
            if session is not None and session != sessions.get(name):
                return None, STILL_WORDS[0]
            r = subprocess.run([*self.cli, *device_argv(name), 'look', '--now', *(['--scale', 'native'] if now else []), '--out', '-'],
                               capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return None, STILL_WORDS[1]
        finally:
            dev.procs.release()
        if r.returncode or not r.stdout.startswith(b'\x89PNG'):
            return None, (r.stderr.decode(errors='replace').strip() or STILL_WORDS[-1])[-300:]
        got = (r.stdout, 'image/png', time.time())
        with self.cond:   # kept only while the screen is shown: a hold that came while it was taken may follow the picture
            if ok and not now and dev.screen == 'shown':   # a look whose session is not known is not kept
                self.stills[name] = (*got, time.monotonic(), sessions.get(name))
        return got, ''

    def forget_list(self) -> None:
        """the devices have changed: the next who asks gets a new list, not one that was under way before. Under self.cond"""
        self.listing, self.list_asked = (0.0, []), None

    def listed(self) -> tuple[bool, list[dict]]:
        """(answered, the rows of `device list`), at most 1.5 s old. Pages that ask together share one call to the core, and its
        answer whatever it is: one each would have the core refuse some, on a machine whose agents ask it too"""
        with self.cond:
            at, rows = self.listing
            if time.monotonic() - at < 1.5:
                return True, rows
            asked, mine = self.list_asked, self.list_asked is None
            if mine:
                asked = self.list_asked = Future()
        if not mine:
            return asked.result()
        answer: tuple[bool, list[dict]] = (False, [])
        try:
            answer = self._list()
        finally:
            with self.cond:
                if self.list_asked is asked:             # else the devices changed meanwhile
                    self.list_asked = None
                    if answer[0]:
                        self.listing = (time.monotonic(), answer[1])
            asked.set_result(answer)
        return answer

    def _list(self) -> tuple[bool, list[dict]]:
        rc, reply, _ = self.run(['device', 'list'], timeout=30)
        rows = []
        for d in (reply or {}).get('devices') or []:
            if not isinstance(d, dict) or d.get('internal'):
                continue
            name = d.get('device') or SOLO
            dt = d.get('device_type') or {}
            needs, client = d.get('needs'), d.get('client')
            rows.append({'name': name, 'app': d.get('app'), 'state': d.get('state'), 'paused': bool(d.get('paused')),
                         'label': d.get('label'), 'agent': name.startswith('a-'), 'type': dt.get('name'),
                         'standby': bool(d.get('standby')) or str(d.get('session') or '').startswith('prewarm-'),
                         'session': str(d['session']) if d.get('session') else None, 'points': dt.get('points'),
                         'needs': needs if isinstance(needs, dict) else None,
                         'client': client if isinstance(client, dict) else None, 'held': bool(d.get('held')),
                         'test': d.get('test') is True, 'posture': d.get('posture') if d.get('posture') in POSTURES else None})
        return rc == 0 and reply is not None, rows

    def list_devices(self, leases: frozenset[str] = frozenset()) -> list[dict] | None:
        """the device rows; driven is "you" for a device one of leases (the asking page's own) holds. None when `device list` gave
        no answer: on a busy machine the core says "busy, nothing was sent", and that is not "no devices"."""
        ok, rows = self.listed()
        if not ok:
            return None
        out = []
        now = time.monotonic()
        with self.cond:
            for r in rows:
                dev = self.devices.get(r['name'])
                if dev and dev.lease_live():
                    driven = 'you' if dev.lease in leases else 'other'
                elif r['held']:
                    driven = 'other'                      # held by another canvas or a shell's `device hold`
                elif dev and now - dev.last_agent_call < AGENT_RECENT_S:
                    driven = 'agent'
                else:
                    driven = None
                out.append({**r, 'watched': bool(dev and dev.proc), 'driven': driven})
        return out

    def list_apps(self) -> list[dict]:
        with self.cond:
            at, rows = self.apps
        if time.monotonic() - at < 30 and rows:
            return rows
        rc, reply, _ = self.run(['app', 'list'], timeout=60)
        rows = [{'up': a.get('up') or a.get('name'), 'name': a.get('display') or a.get('name'), 'bundle_id': a.get('bundle_id')}
                for a in (reply or {}).get('apps') or [] if isinstance(a, dict)]
        if rc == 0:
            with self.cond:
                self.apps = (time.monotonic(), rows)
        return rows

    def job(self, what: str, device: str, argv: list[str], timeout: float) -> dict | None:
        """start a CLI job (up, down); None when MAX_JOBS jobs already run"""
        j = {'id': secrets.token_hex(6), 'what': what, 'device': device, 'state': 'running', 'started': time.time()}
        with self.cond:
            if sum(1 for x in self.jobs if x['state'] == 'running') >= MAX_JOBS:
                return None
            self.jobs = [x for x in self.jobs if time.time() - x['started'] < 3600][-50:] + [j]

        def go():
            t = time.monotonic()
            rc, reply, why = self.run(argv, timeout=timeout)
            with self.cond:
                j.update(state='done' if rc == 0 else 'failed', why=why or None, error=(reply or {}).get('error') if rc else None, ms=round((time.monotonic() - t) * 1000))
                self.forget_list()
        threading.Thread(target=go, daemon=True).start()
        return j

    def command(self, dev: Device, body: dict) -> tuple[str, object]:
        """('touch', the session's stdin line) for a tap or swipe, ('cli', (argv, stdin)) for the rest"""
        kind = body.get('kind')

        def num(k):
            v = body.get(k)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not -10000 < v < 10000:
                raise ValueError('%s must be a number of points' % k)
            return round(float(v), 1)
        if kind == 'tap':
            ms = body.get('ms')          # a long press: as long as the finger was down
            hold = min(ms, TOUCH_MS) if type(ms) is int and ms > TAP_HOLD_MS else TAP_HOLD_MS
            return 'touch', {'kind': 'tap', 'x': num('x'), 'y': num('y'), 'hold_ms': hold, 'glass': True}   # where the page's picture shows it
        if kind == 'swipe':
            ms = body.get('ms') if isinstance(body.get('ms'), int) and 50 <= body['ms'] <= 3000 else 300
            return 'touch', {'kind': 'swipe', 'x1': num('x1'), 'y1': num('y1'), 'x2': num('x2'), 'y2': num('y2'), 'ms': ms, 'glass': True}
        base = device_argv(dev.name)
        person = {'person': True} if body.get('person') is True else {}
        if kind == 'type':
            text = body.get('text')
            if not isinstance(text, str) or not text or len(text) > MAX_TEXT or not utf8(text):
                raise ValueError('text must be 1-%d characters' % MAX_TEXT)
            if '\r' in text or '\n' in text:
                raise ValueError('text is one line: send return as {"kind": "key", "name": "return"}')
            # on stdin, its one line (type --secret reads the first line, with or without its newline): never in the call
            # log or a watcher's row
            if 'type' in dev.takes:
                if not all(' ' <= c <= '~' for c in text):        # the keys a US keyboard has (`type --secret` refuses the rest too)
                    raise ValueError('text has a character with no key on a US keyboard')
                return 'touch', {'kind': 'type', 'text': text, **person}
            # a core whose live session takes touches only: the CLI; no read-back: the person sees the field
            return 'cli', ([*base, 'type', '--secret', '--no-check'], text.encode())
        if kind == 'key':
            if body.get('name') not in KEYS:
                raise ValueError('unknown key')
            if 'key' in dev.takes and body['name'] not in ('back', 'dismiss'):        # those two are gestures, not keys
                return 'touch', {'kind': 'key', 'name': body['name'], **person}
            return 'cli', ([*base, 'key', body['name']], None)
        if kind == 'home':
            return 'cli', ([*base, 'device', 'home'], None)
        if kind == 'rotate':
            if body.get('to') not in ORIENTATIONS:
                raise ValueError('to must be one of ' + ', '.join(ORIENTATIONS))
            return 'cli', ([*base, 'device', 'rotate', body['to']], None)
        if kind == 'fold':        # a phone with two screens: who folds it here sees it fold
            if body.get('to') not in POSTURES:
                raise ValueError('to must be one of ' + ', '.join(POSTURES))
            return 'cli', ([*base, 'device', 'posture', body['to'], '--motion'], None)
        if kind == 'touch':       # one finger's own way, for a page that draws the device: its list has gone that way already
            way = body.get('way')
            if 'touch' not in dev.takes or not isinstance(way, list) or not 2 <= len(way) <= TOUCH_PLACES:
                raise ValueError('way must be 2 to %d places' % TOUCH_PLACES)
            was, out = 0.0, []
            for at in way:
                if not isinstance(at, list) or len(at) != 3 or any(type(v) not in (int, float) or not -10000 < v < 10000 for v in at) or not was <= at[0] <= TOUCH_MS:
                    raise ValueError('a place is [ms, x, y], and none is before the last')
                was = at[0]
                out.append([round(float(v), 1) for v in at])
            if out[0][0] != 0:
                raise ValueError('the way begins at 0 ms')
            return 'touch', {'kind': 'touch', 'fingers': [out], 'glass': True}
        raise ValueError('kind must be tap, swipe, touch, type, key, home, rotate or fold')

    def send(self, dev: Device, how: str, what, grant: str, lease: str) -> str:
        """'' when sent or queued; 'no-session' (a touch with no live session), 'full' (the device's input queue) or
        'given-back' (lease is not the device's live lease now). grant: the grant whose page sent it ('host' for the host
        token), which its input record or calls row names. The lease and the hold it is sent under are read in one step, so
        an input never goes out under the next person's hold."""
        t = time.monotonic()
        with self.cond:
            if lease != dev.lease or not dev.lease_live():
                return 'given-back'
            owner = dev.hold_owner                 # the hold it is sent under: a line still queued at a give-back goes nowhere
        if how == 'touch':
            with self.cond:
                behind = dev.waiting > 0
                if behind:             # in the order the person made them: a tap never overtakes the text before it
                    try:
                        dev.inputs.put_nowait((t, how, what, {'grant': grant, 'ended': 0.0, 'owner': owner}))
                    except queue.Full:
                        return 'full'
                    dev.waiting += 1
                    self._work(dev)
            if not behind:
                why = dev.touch(what, grant, owner)
                if why:
                    return why
                self._note(t, 0)
            return ''
        argv = what[0][len(device_argv(dev.name)):]
        verb = argv if argv[0] == 'type' else argv[:2] if argv[0] == 'device' else argv[:1]   # typing: `type --secret`, whole
        mine = {'verb': tuple(verb), 'grant': grant, 'ended': 0.0}
        with self.cond:
            if owner != dev.hold_owner:
                return 'given-back'
            try:
                dev.inputs.put_nowait((t, how, what, mine))
            except queue.Full:
                return 'full'
            dev.waiting += 1
            dev.mine.append(mine)
            self._work(dev)
        return ''

    def _work(self, dev: Device):
        """under cond: start dev's input worker unless it runs"""
        if not (dev.worker and dev.worker.is_alive()):
            dev.worker = threading.Thread(target=self._inputs, args=(dev,), name='input-' + dev.name, daemon=True)
            dev.worker.start()

    def _inputs(self, dev: Device):
        """send dev's queued inputs one at a time, in order, a CLI one in one of its process slots; ends when the queue is idle"""
        while not self.stopped.is_set():
            try:
                t, how, what, mine = dev.inputs.get(timeout=IDLE_S)
            except queue.Empty:
                with self.cond:
                    if dev.inputs.empty():
                        dev.worker = None
                        return
                continue
            if how == 'touch':
                why = dev.touch(what, mine['grant'], mine.get('owner'))
                rc, why, told = int(bool(why)), REFUSED.get(why, ''), what
            else:
                argv, stdin = what
                with dev.procs:
                    rc, reply, _ = self.run(argv, timeout=60, stdin=stdin)
                if reply and reply.get('followed') is False:      # the phone turned and its app did not: the page says so
                    self.emit(dev.name, 'input', {'input': 0, 'kind': 'rotate', 'ok': True, 'followed': False,
                                                  'interface': reply.get('interface'), 'by': 'person', 'grant': mine['grant']})
                why = ''
                verb = mine['verb']
                told = {'kind': verb[0]} if verb[0] == 'type' else {'kind': 'key', 'name': argv[-1]} if verb[0] == 'key' else {'kind': verb[-1]}
            with self.cond:
                mine['ended'] = time.monotonic()   # its calls row comes soon after, or never (refused before the log)
                dev.waiting -= 1
            if rc:
                dev.refused(told, mine['grant'], why or 'the device did not take it')   # never the CLI's own words (N1)
            self._note(t, rc)

    def _note(self, t: float, rc: int):
        with self.cond:
            self.stats['inputs'] += 1
            self.stats['input_errors'] += rc != 0
            self.stats['input_ms'] = (self.stats['input_ms'] + [round((time.monotonic() - t) * 1000, 1)])[-200:]


def said(what: dict) -> dict:
    """an input as the streams hear it: its kind, its key or its points, when it was sent; never typed text. A finger's own way is
    a swipe from where it came down to where it left"""
    if what.get('kind') == 'touch':
        (_, x1, y1), (ms, x2, y2) = what['fingers'][0][0], what['fingers'][0][-1]
        what = {'kind': 'swipe', 'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2, 'ms': round(ms), **({'t': what['t']} if 't' in what else {})}
    return {k: what[k] for k in ('kind', 'name', 'x', 'y', 'x1', 'y1', 'x2', 'y2', 'ms', 't') if k in what}


def utf8(s: str) -> bool:
    """whether s encodes as UTF-8: JSON can carry a lone surrogate, which no CLI's stdin can"""
    try:
        s.encode()
    except UnicodeEncodeError:
        return False
    return True


def parse_wants(q: str) -> dict[str, set[str]]:
    """d=NAME:frames+calls,NAME2:frames -> {NAME: {frames, calls}, ...}"""
    out: dict[str, set[str]] = {}
    for part in [p for p in q.split(',') if p][:32]:
        name, _, kinds = part.partition(':')
        name = unquote(name)
        if name != SOLO and not NAME.fullmatch(name):
            raise ValueError('bad device name')
        ks = set(re.split(r'[+ ]', kinds)) if kinds else {'frames', 'calls'}   # a query's + reads as a space
        if not ks <= set(SOURCES):
            raise ValueError('sources are ' + ', '.join(sorted(SOURCES)))
        out[name] = ks
    if not out:
        raise ValueError('name at least one device: ?d=NAME')
    return out


def make_handler(hub: Hub, origin: str | None, dist: Path = DIST, hosts: frozenset[str] = frozenset(),
                 canvaskit: dict[str, bytes] | None = None):
    """hosts: the Host headers answered (this server's address and --allow-host), lowercase; empty answers any (tests).
    canvaskit: load_canvaskit's checked bytes, served at CANVASKIT_PREFIX; None answers 404 there"""
    packed = gzip.compress(canvaskit['canvaskit.wasm'], 9, mtime=0) if canvaskit and 'canvaskit.wasm' in canvaskit else None
    packed_tag = '"%s"' % hashlib.sha256(packed).hexdigest()[:32] if packed else None
    pin12 = {name: hashlib.sha256(data).hexdigest()[:12] for name, data in (canvaskit or {}).items()}   # each file's URL pin
    pieces = -(-len(packed) // CANVASKIT_PIECE) if packed else 0
    # 'wasm-unsafe-eval': the drawn renderer's CanvasKit is WebAssembly (compiling it is all it allows; no eval of script)
    csp = "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'wasm-unsafe-eval'; " \
          "font-src 'self'; " \
          "connect-src 'self'; frame-ancestors %s" % (origin or "'none'")

    class H(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        disable_nagle_algorithm = True   # a small reply is not held for the ACK of its headers (+40 ms through ssh)
        timeout = TIMEOUT_S              # a socket idle this long ends: a stalled body or a stream nobody reads

        def _mark(self, **how):
            mark = getattr(self.server, 'mark', None)
            if mark:
                mark(self.connection, **how)

        def handle_one_request(self):
            self._unread = 0
            self._authed = False                      # set by _who: this request's token was found good
            self._mark(reading=True, auth=False, gid=None, until=time.monotonic() + HEADER_S)   # its head and body: HEADER_S
            super().handle_one_request()
            if self._unread:
                self.close_connection = True          # refused before its body was read: the rest of the stream is not a request

        def parse_request(self):
            ok = super().parse_request()
            if ok and self.request_version == 'HTTP/0.9':   # no version on the line, or 0.9: no reply can carry headers, so
                self.close_connection = True                 # none is sent, and the connection ends
                ok = False
            got = (self.headers.get('Content-Length') or '0').strip() if ok else '0'
            self._unread = int(got) if got.isdigit() and got.isascii() else 1
            if not self._unread:
                self._mark(reading=False)             # no body: the request is all here
            return ok

        def send_error(self, code, message=None, explain=None):
            if self.request_version == 'HTTP/0.9':   # a line stdlib could not read (no or a bad version, the HTTP/2
                self.close_connection = True         # preface, one word): its error would be a bare body with none of the
                return                               # headers; like a 0.9 request, it ends with nothing sent
            super().send_error(code, message, explain)

        def _read_body(self, n: int, deadline: float | None = None) -> bytes:
            """the request's body, read within the request's deadline (or deadline seconds from now)"""
            if deadline:
                self._mark(until=time.monotonic() + deadline)
            body = self.rfile.read(n)
            self._unread = 0
            self._mark(reading=False)
            return body

        def _host_ok(self) -> bool:
            """a request naming another host (DNS rebinding) is refused before anything else"""
            if not hosts or (self.headers.get('Host') or '').strip().lower() in hosts:
                return True
            self._send(421, {'error': 'host', 'message': 'This server does not answer that host name.'})
            return False

        def _length(self, cap: int) -> int | None:
            """the request's Content-Length when it is digits and at most cap; else None, with 400 or 413 sent"""
            got = (self.headers.get('Content-Length') or '0').strip()
            if not got.isdigit() or not got.isascii():
                self.close_connection = True
                self._send(400, {'error': 'usage', 'message': 'a Content-Length of digits'})
                return None
            if int(got) > cap:
                self.close_connection = True
                self._send(413, {'error': 'usage', 'message': 'a body of at most %d bytes' % cap})
                return None
            return int(got)

        def log_message(self, fmt, *args):   # nothing logged; the token never reaches a URL
            pass

        def _cors(self):
            """the review page's origin (--origin) may call this API from its own page (a take-over turns its phone live in
            place); no other origin gets CORS headers, so a browser refuses its reads"""
            if origin and self.headers.get('Origin') == origin:
                self.send_header('Access-Control-Allow-Origin', origin)
                self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type, X-Frostline-Lease')
                self.send_header('Access-Control-Allow-Methods', 'GET, POST, DELETE')
                self.send_header('Access-Control-Max-Age', '600')
                self.send_header('Access-Control-Expose-Headers', 'X-Frostline-Stream')
            self.send_header('Vary', 'Origin')
            if getattr(self, '_authed', False):   # the edge (review/edge) trusts a connection by this alone, and strips it
                self.send_header('X-Frostline-Authed', '1')

        def do_OPTIONS(self):
            if self._host_ok():
                self._send(204 if origin and self.headers.get('Origin') == origin else 403, b'', 'text/plain')

        def _send(self, code, body=b'', ctype='application/json', extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self._cors()
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            extra = extra or {}
            if 'Cache-Control' not in extra:
                self.send_header('Cache-Control', 'no-store')
            if 'Content-Security-Policy' not in extra:     # the page's own names the script inside it
                self.send_header('Content-Security-Policy', csp)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            for k, v in extra.items():
                self.send_header(k, v)
            if len(body) >= SEND_WHOLE:   # a large body (CanvasKit's 7 MB wasm) is written from itself: no copy per reply
                self.end_headers()
                whole = memoryview(body)
                try:
                    for at in range(0, len(body), SEND_PIECE):   # sendall's timeout is for a whole call: one call a piece
                        self.wfile.write(whole[at:at + SEND_PIECE])
                except OSError:               # the reader went mid-body: the connection ends
                    self.close_connection = True
                return
            self._headers_buffer.append(b'\r\n' + body)   # headers and body in one write: one segment for a small reply
            self.flush_headers()

        def _canvaskit(self, path: str):
            """a CanvasKit URL (CANVASKIT_PATH): a file when pin is its pin, piece n of the gzipped canvaskit.wasm when pin is
            the wasm's and n one of its pieces; else 404. What is sent is the bytes checked (and gzipped) at start: nothing of
            the URL names a file"""
            m = CANVASKIT_PATH.fullmatch(path)
            name = m and (m[2] or 'canvaskit.wasm')
            if not m or pin12.get(name) != m[1] or (m[3] and not (packed and int(m[3]) < pieces)):
                return self._send(404, {'error': 'not-found', 'message': 'no such CanvasKit file: drawn tiles show frames'})
            if m[3]:
                n = int(m[3])
                return self._send(200, memoryview(packed)[n * CANVASKIT_PIECE:(n + 1) * CANVASKIT_PIECE], 'application/octet-stream',
                                  {'ETag': packed_tag, 'X-Frostline-Kit-Gz': str(len(packed)), 'Cache-Control': CANVASKIT_KEEP})
            # the small buffer is this reply's: the connection ends with it, so no later stream runs through it
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, CANVASKIT_SNDBUF)
            self.close_connection = True
            return self._send(200, canvaskit[name], CANVASKIT_FILES[name], {'Cache-Control': CANVASKIT_KEEP, 'Connection': 'close'})

        def _proof(self, query: str):
            """GET /v1/proof?k=KEY&n=NONCE: the proof that this server holds the token whose key id is KEY (key_id), for this
            request's Host and NONCE, so a page sends its token only to a server that holds it. No token comes or goes: the
            asker learns only a keyed hash of its own nonce, under a key of 256 bits, and whether KEY is one this server holds
            (64 bits: not to be guessed within the budget). The Host check has run (do_GET). Behind review/edge the proof is for
            the Host the page asked the edge, when the edge's front mark checks (front_of); it is counted within the same budget.
            An edge's check of a new connection (check_of) is counted in the edge's own budget"""
            address = self.client_address[0] if self.client_address else ''
            q = parse_qs(query, keep_blank_values=True)
            k, n = q.get('k') or [], q.get('n') or []
            host = (self.headers.get('Host') or '').strip().lower()
            asked = set(q) == {'k', 'n'} and len(k) == 1 and len(n) == 1 and bool(PROOF_KEY.fullmatch(k[0])) and \
                bool(PROOF_NONCE.fullmatch(n[0])) and bool(host)
            checks = self.headers.get_all(EDGE_CHECK_FIELD) or []
            edge = asked and len(checks) == 1 and bool(PROOF_MARK.fullmatch(checks[0].strip())) and \
                hub.checked(k[0], host, n[0], checks[0].strip())
            if edge:
                if not hub.may_prove(address, edge=True):
                    return self._send(429, {'error': 'busy', 'message': 'Too many checks; try again.'}, extra={'Retry-After': '1'})
            else:
                self._proofs = getattr(self, '_proofs', 0) + 1
                if self._proofs > PROOFS_PER_CONNECTION:
                    self.close_connection = True
                    return self._send(429, {'error': 'busy', 'message': 'Too many proofs on one connection.'}, extra={'Connection': 'close'})
                if not hub.may_prove(address):
                    return self._send(429, {'error': 'busy', 'message': 'Too many proofs asked; try again.'}, extra={'Retry-After': '1'})
            if not asked:
                return self._send(400, {'error': 'usage', 'message': 'ask /v1/proof?k=16 hex&n=32 hex, with a Host header'})
            if checks and not edge:
                return self._send(403, {'error': 'check', 'message': 'That check is not this server\'s edge\'s.'})
            fronts, marks = self.headers.get_all(FRONT_FIELD) or [], self.headers.get_all(FRONT_MARK_FIELD) or []
            if fronts or marks:   # the edge vouches for the Host the page asked it; anything else that says so is refused
                front = fronts[0].strip().lower() if len(fronts) == 1 else ''
                mark = marks[0].strip() if len(marks) == 1 else ''
                if not PROOF_FRONT.fullmatch(front) or not PROOF_MARK.fullmatch(mark) or not hub.vouched(front, host, n[0], mark):
                    return self._send(403, {'error': 'front', 'message': 'The relay in front of this server did not prove it.'})
                host = front
            got = hub.prove(k[0], host, n[0])
            if got is None:
                return self._send(401, {'error': 'token', 'message': 'This server holds no such link.'})
            return self._send(200, {'proof': got})

        def _token(self) -> str:
            """the token this request names, '' for none: by one Authorization field, spelled as BEARER has it and in no other way"""
            named = self.headers.get_all('Authorization') or []
            spelled = BEARER.fullmatch(named[0]) if len(named) == 1 else None
            return spelled[1] if spelled else ''

        def _who(self):
            who = hub.who(self._token())
            self._authed = who is not None
            if who is None:
                self._send(401, {'error': 'token', 'message': 'This link has no valid token.'})
            elif not getattr(self.server, 'admit', lambda *_: True)(self.connection, who):
                self._send(429, {'error': 'busy', 'message': 'This link holds too many connections.'})
                return None
            return who

        def _drives(self, who) -> bool:
            if who[2]:
                return True
            self._send(403, {'error': 'scope', 'message': 'This link watches only.'})
            return False

        def _host(self, who) -> bool:
            if who[0] == 'host':
                return True
            self._send(403, {'error': 'scope', 'message': 'This link drives one device only.'})
            return False

        def _may(self, who, name: str) -> bool:
            if who[0] == 'host' or who[1] == name:
                return True
            self._send(403, {'error': 'scope', 'message': 'This link does not reach that device.'})
            return False

        def _body(self) -> dict:
            got = (self.headers.get('Content-Length') or '0').strip()
            if not got.isdigit() or not got.isascii() or int(got) > MAX_BODY:
                self.close_connection = True
                raise ValueError('a JSON body of at most %d bytes, with its Content-Length' % MAX_BODY)
            n = int(got)
            try:
                d = json.loads(self._read_body(n) or b'{}')
            except ValueError:
                raise ValueError('body is not JSON') from None
            if not isinstance(d, dict):
                raise ValueError('body is not an object')
            return d

        def _post_still(self, who, name: str):
            """a picture of the device to show while nothing streams it (a frozen state, taken just before its pause)"""
            if not self._host(who):
                return
            n = self._length(MAX_STILL)
            if n is None:
                return
            if (name != SOLO and not NAME.fullmatch(name)) or not 0 < n <= MAX_STILL:
                return self._send(400, {'error': 'usage', 'message': 'send a PNG or JPEG of up to %d bytes' % MAX_STILL})
            body = self._read_body(n, STILL_BODY_S)
            ctype = 'image/png' if body.startswith(b'\x89PNG\r\n') else 'image/jpeg' if body.startswith(b'\xff\xd8') else None
            if not ctype:
                return self._send(400, {'error': 'usage', 'message': 'not a PNG or a JPEG'})
            of = hub.sessions()[1].get(name)
            with hub.cond:
                hub.stills[name] = (body, ctype, time.time(), float('inf'), of)
            return self._send(200, {'ok': True})

        def _device_path(self, path: str):
            m = re.fullmatch(r'/v1/d/([^/]+)(/lease|/input)?', path)
            if not m:
                return None, None
            name = unquote(m.group(1))
            if name != SOLO and not NAME.fullmatch(name):
                return None, None
            return name, m.group(2) or ''

        def do_GET(self):
            if not self._host_ok():
                return
            u = urlparse(self.path)
            if u.path in ('/', '/index.html'):
                body, built = appfiles.page(dist)
                return self._send(200 if built else 503, body, 'text/html; charset=utf-8', {
                    'Content-Security-Policy': csp.replace("'wasm-unsafe-eval'", "'wasm-unsafe-eval'" + appfiles.inline(body), 1)})
            if f := appfiles.find(dist, u.path):
                path, ctype, immutable = f
                body, how = appfiles.body(path, self.headers.get('Accept-Encoding'))
                return self._send(200, body, ctype,
                                  {'Cache-Control': 'public, max-age=31536000, immutable' if immutable else 'no-cache', **how})
            if u.path.startswith(CANVASKIT_PREFIX):   # no token: the kit's public files, each at exactly its URL: a query (bare `?`
                # too), ;params or a #fragment would make another cache key for the same bytes, so they are refused
                return self._canvaskit('' if any(c in self.path for c in '?;#') else urlsplit(self.path).path)
            if u.path == '/v1/proof':
                return self._proof(u.query)
            who = self._who()
            if not who:
                return
            if u.path == '/v1/devices':
                leases = frozenset(x.strip() for x in self.headers.get('X-Frostline-Lease', '').split(',')[:64] if x.strip())
                rows = hub.list_devices(leases)
                if rows is None:
                    return self._send(503, {'error': 'busy', 'message': 'The devices could not be listed now; try again.'}, extra={'Retry-After': '1'})
                if who[0] == 'grant':
                    rows = [r for r in rows if r['name'] == who[1]]
                return self._send(200, {'devices': rows, 'scope': who[0], 'device': who[1], 'grant': who[3] or None,
                                        'review': hub.review, 'scene': 'scene' in SOURCES,
                                        **({'drawn': True} if drawn_on() else {})})
            if u.path == '/v1/apps':
                return self._host(who) and self._send(200, {'apps': hub.list_apps()})
            if u.path == '/v1/jobs':
                with hub.cond:
                    jobs = [dict(j) for j in hub.jobs]
                return self._host(who) and self._send(200, {'jobs': jobs})
            if m := re.fullmatch(r'/v1/d/([^/]+)/still', u.path):
                name = unquote(m.group(1))
                if name != SOLO and not NAME.fullmatch(name):
                    return self._send(404, {'error': 'not-found'})
                if not self._may(who, name):
                    return
                got, why = hub.still(name, hub.session_of(who), now=parse_qs(u.query).get('now') == ['1'])
                if why == 'busy':
                    return self._send(429, {'error': 'busy', 'message': 'The device is busy; try again.'}, extra={'Retry-After': '1'})
                if not got:   # a grant gets the server's own words only, never the CLI's
                    return self._send(404, {'error': 'no-still', 'message': why if who[0] == 'host' or why in STILL_WORDS
                                            else STILL_WORDS[-1]})
                body, ctype, at = got
                return self._send(200, body, ctype, {'X-Taken-Unix-Ms': '%d' % (at * 1000)})
            if u.path == '/v1/stats':
                if not self._host(who):
                    return
                with hub.cond:
                    s = dict(hub.stats)
                    s['watched'] = sorted(n for n, d in hub.devices.items() if d.proc)
                return self._send(200, s)
            if u.path == '/v1/stream':
                try:
                    wants = parse_wants((parse_qs(u.query).get('d') or [''])[0])
                except ValueError as e:
                    return self._send(400, {'error': 'usage', 'message': str(e)})
                if who[0] == 'grant' and set(wants) != {who[1]}:
                    return self._send(403, {'error': 'scope', 'message': 'This link streams one device only.'})
                if not hub.stream_slot(who):
                    return self._send(429, {'error': 'streams', 'message': 'Too many streams open with this link.'})
                try:
                    return self._stream(wants, who)
                finally:
                    hub.stream_done(who)
            return self._send(404, {'error': 'not-found'})

        def _closed(self) -> bool:
            """the other end closed this stream's connection: nothing more is read on one, so an end of input is that. Seen within
            a second, not at the second write after it (PING_S each when nothing changes): a page that comes back, or the edge
            that ended a page whose path went, finds the token's stream free (STREAMS_PER_GRANT)"""
            try:
                ready = select.poll()                    # poll: no limit on the descriptor's number
                ready.register(self.connection, select.POLLIN)
                if not ready.poll(0):
                    return False
                return self.connection.recv(1, socket.MSG_PEEK) == b''
            except (OSError, ValueError):
                return True

        def _stream(self, wants, who):
            s = hub.open_stream(wants, hub.session_of(who), who[3] or 'host', drives=who[2])
            try:   # from here on: a browser gone before its headers went would leave its device watched for good
                self.send_response(200)
                self._cors()
                self.send_header('X-Frostline-Stream', s.id)
                self.send_header('Content-Type', 'application/x-frostline-live')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Security-Policy', csp)
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NOTSENT_LOWAT, UNSENT_MOST)
                last = began = time.monotonic()
                beat, told = 0.0, False
                while not hub.stopped.is_set():
                    if who[0] == 'grant' and hub.who(self._token()) is None:
                        return                       # the grant ended: so does its stream
                    with hub.cond:
                        rec = s.next()
                        if rec is None:
                            hub.cond.wait(BEAT_S)
                            rec = s.next()
                    now = time.monotonic()
                    due = now - beat >= BEAT_S
                    at = b'{"at":%d}\n' % ((now - began) * 1000)   # of this stream: how long the machine has been up is not a link's to know
                    if due:
                        beat = now
                    if due and (rec is None or not told):
                        self.wfile.write(b'%x\r\n%s\r\n' % (len(at), at))
                        due, told = False, True
                    if rec is None:
                        if self._closed():
                            return                       # its slot is free for the browser's next stream at once
                        if time.monotonic() - last < PING_S:
                            continue
                        rec = (b'{"ping":1}\n', b'')
                    head, body = rec
                    if len(body) <= SEND_PIECE:           # one write, one segment for a small record
                        self.wfile.write(b'%x\r\n%s%s\r\n' % (len(head) + len(body), head, body))
                    else:                                 # no copy of it, and the socket's time limit is for each piece
                        self.wfile.write(b'%x\r\n%s' % (len(head) + len(body), head))
                        for i in range(0, len(body), SEND_PIECE):
                            self.wfile.write(memoryview(body)[i:i + SEND_PIECE])
                        self.wfile.write(b'\r\n')
                    if due:      # behind the record, with the moment that was picked: the time its picture took is part of how old it is
                        self.wfile.write(b'%x\r\n%s\r\n' % (len(at), at))
                    last = time.monotonic()
                    with hub.cond:
                        hub.stats['records'] += 1
            except OSError:
                pass
            finally:
                hub.close_stream(s)
                self.close_connection = True

        def do_POST(self):
            if not self._host_ok():
                return
            who = self._who()
            if not who:
                return
            if m := re.fullmatch(r'/v1/d/([^/]+)/still', urlparse(self.path).path):
                return self._post_still(who, unquote(m.group(1)))
            if m := re.fullmatch(r'/v1/stream/([0-9a-f]{16})/pictures', urlparse(self.path).path):
                return self._post_pictures(who, m.group(1))
            if m := re.fullmatch(r'/v1/stream/([0-9a-f]{16})/again', urlparse(self.path).path):
                return self._post_again(who, m.group(1))
            path = urlparse(self.path).path
            name, rest = self._device_path(path)
            # who may make this call is judged before its body is read: a refused caller sends no body here
            if path in ('/v1/devices', '/v1/grants'):
                if not self._host(who):
                    return
            elif name is None:
                return self._send(404, {'error': 'not-found'})
            elif not self._may(who, name) or (rest in ('/lease', '/input') and not self._drives(who)):
                return
            try:
                body = self._body()
            except ValueError as e:
                return self._send(400, {'error': 'usage', 'message': str(e)})
            if path == '/v1/devices':
                app, name = body.get('app'), body.get('name')
                if not isinstance(app, str) or not NAME.fullmatch(app) or not isinstance(name, str) or not NAME.fullmatch(name):
                    return self._send(400, {'error': 'usage', 'message': 'send {"app": UP-NAME, "name": DEVICE-NAME}'})
                if name.startswith('a-'):
                    return self._send(400, {'error': 'usage', 'message': 'a- names are agent sessions\' devices'})
                j = hub.job('start', name, [*device_argv(name), 'up', app], timeout=600)
                return self._send(202, j) if j else self._send(429, {'error': 'busy', 'message': 'Other starts and stops run; try again.'})
            if path == '/v1/grants':
                dev, minutes, drive = body.get('device'), body.get('minutes', 60), body.get('drive', True)
                exclusive = body.get('exclusive', False)
                if not isinstance(dev, str) or (dev != SOLO and not NAME.fullmatch(dev)) or not isinstance(drive, bool) or \
                        not isinstance(exclusive, bool) or \
                        not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or not 0 < minutes <= GRANT_MAX_MIN:
                    return self._send(400, {'error': 'usage', 'message': 'send {"device", "minutes" up to %d, "drive"?, "exclusive"?}'
                                            % GRANT_MAX_MIN})
                g = hub.grant(dev, float(minutes), drive, exclusive)
                return self._send(200, g) if g else self._send(404, {'error': 'not-found', 'message': 'No such device up now.'})
            dev = hub.device(name)
            if who[0] == 'grant' and rest in ('/lease', '/input'):
                # the name may run another device now (a restart under the same name): the grant was never for it. A lease
                # holds the device by its name, and so does an input run as a CLI call: those ask `device list`
                try:
                    how = hub.command(dev, body)[0] if rest == '/input' else 'cli'
                except ValueError:
                    how = 'cli'
                if not hub.current(dev, hub.session_of(who), fresh=how != 'touch'):
                    return self._send(403, {'error': 'ended', 'message': 'The device this link is for has ended.'})
            if rest == '/lease':
                lease, why = dev.take_lease(body.get('lease'))
                if why == 'in-use':
                    return self._send(409, {'error': 'in-use', 'message': 'Someone else is driving this device.'})
                if not lease:
                    return self._send(502, {'error': 'hold', 'message': why if who[0] == 'host' else 'The device could not be held.'})
                return self._send(200, {'lease': lease, 'seconds': LEASE_S})
            if rest == '/input':
                if not dev.holds(body.get('lease')):
                    return self._send(409, {'error': 'no-lease', 'message': 'Take the controls first.'})
                try:
                    how, what = hub.command(dev, body)
                except ValueError as e:
                    return self._send(400, {'error': 'usage', 'message': str(e)})
                why = hub.send(dev, how, what, who[3] or 'host', body.get('lease'))
                if why == 'full':
                    return self._send(429, {'error': 'busy', 'message': 'Earlier input is still running; try again.'},
                                      extra={'Retry-After': '1'})
                if why == 'given-back':
                    return self._send(409, {'error': 'no-lease', 'message': 'Take the controls first.'})
                if why:
                    return self._send(503, {'error': 'no-session', 'message': 'The device is not live yet; try again.'})
                return self._send(202, {'ok': True})
            return self._send(404, {'error': 'not-found'})

        def _post_again(self, who, sid: str):
            """POST /v1/stream/ID/again {"device"}: a page that has a new drawing of the device gets its scene from the start"""
            try:
                body = self._body()
            except ValueError as e:
                return self._send(400, {'error': 'usage', 'message': str(e)})
            name = body.get('device')
            if not isinstance(name, str):
                return self._send(400, {'error': 'usage', 'message': 'send {"device": NAME}'})
            if not hub.stream_again(sid, who[3] or 'host', name):
                return self._send(404, {'error': 'not-found', 'message': 'No such stream of this link streams that device.'})
            return self._send(200, {'ok': True, 'device': name})

        def _post_pictures(self, who, sid: str):
            """POST /v1/stream/ID/pictures {"device", "on"}: a page that draws the device from its scene stops its pictures"""
            try:
                body = self._body()
            except ValueError as e:
                return self._send(400, {'error': 'usage', 'message': str(e)})
            name, on, slow = body.get('device'), body.get('on'), body.get('slow', False)
            if not isinstance(name, str) or not isinstance(on, bool) or not isinstance(slow, bool):
                return self._send(400, {'error': 'usage', 'message': 'send {"device": NAME, "on": true|false, "slow"?: true|false}'})
            if not hub.stream_pictures(sid, who[3] or 'host', name, on, slow):
                return self._send(404, {'error': 'not-found', 'message': 'No such stream of this link streams that device.'})
            return self._send(200, {'ok': True, 'device': name, 'pictures': ('slow' if slow else True) if on else False})

        def do_DELETE(self):
            if not self._host_ok():
                return
            who = self._who()
            if not who:
                return
            path = urlparse(self.path).path
            if m := re.fullmatch(r'/v1/grants/([0-9a-f]{16})', path):
                return self._host(who) and self._send(200 if hub.revoke(m.group(1)) else 404, {'id': m.group(1)})
            name, rest = self._device_path(path)
            if name is None or not self._may(who, name):
                return name is None and self._send(404, {'error': 'not-found'})
            if rest == '/lease':
                if not self._drives(who):
                    return
                try:
                    body = self._body()
                except ValueError as e:
                    return self._send(400, {'error': 'usage', 'message': str(e)})
                note = body.get('note')
                if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE or '\r' in note or '\n' in note
                                         or not utf8(note)):
                    return self._send(400, {'error': 'usage', 'message': 'note is one line of up to %d characters' % MAX_NOTE})
                dev = hub.device(name)
                owner = dev.drop_lease(body.get('lease') or '')
                if owner is None:
                    return self._send(409, {'error': 'no-lease', 'message': 'This page does not hold the controls.'})
                done = hub.give_back(dev, owner, note or None, 'host' if who[0] == 'host' else 'grant')
                if done.get('error'):              # the controls are given back here; the core's hold lapses on its own
                    return self._send(502, {'error': 'release', 'answered': False,
                                            'message': done['error'] if who[0] == 'host' else 'The device could not be released.'})
                if done.get('held_by_other'):
                    return self._send(409, {'error': 'held-by-other', 'answered': False,
                                            'message': 'Someone else took the controls first: your note did not reach the agent.'})
                return self._send(200, {'ok': True, **done})
            if rest == '':
                if not self._host(who):
                    return
                dev = hub.device(name)
                if (owner := dev.drop_lease()) is not None:
                    hub.give_back(dev, owner)
                j = hub.job('stop', name, [*device_argv(name), 'down'], timeout=300)
                return self._send(202, j) if j else self._send(429, {'error': 'busy', 'message': 'Other starts and stops run; try again.'})
            return self._send(404, {'error': 'not-found'})
    return H


class Server(ThreadingHTTPServer):
    """a threading server of at most MAX_CONNECTIONS connections. A request has HEADER_S in all for its line, headers and body
    (from its connect, or from the end of its last reply; a still's body STILL_BODY_S), and no token has authenticated its
    connection until it carries one (admit). When full, a new connection ends the oldest connection no token has authenticated
    (one reading headers, idle between requests, or answering without a token); a request or stream made with a token is never
    ended for it, nor is one younger than EVICT_AFTER_S (a host's has that long to show its token; a flood cannot end it). A
    grant's token holds at most GRANT_CONNECTIONS connections and all grants at most MAX_CONNECTIONS -
    HOST_RESERVE, so the host always finds one it may take; a revoked grant's connections end (end_grant)."""
    daemon_threads = True
    request_queue_size = 128      # the listen backlog: a burst of connects reaches the eviction below, not the kernel's drop

    def __init__(self, *a, hub: Hub | None = None, **k):
        self.conns: dict[socket.socket, dict] = {}   # connection -> {reading, until, auth, gid, since}
        self.olock = threading.Lock()
        self.closed = threading.Event()
        self.hub = hub
        super().__init__(*a, **k)
        if hub is not None:
            hub.on_revoke.append(self.end_grant)
        threading.Thread(target=self._reap, name='headers', daemon=True).start()

    def admit(self, conn: socket.socket, who) -> bool:
        """count conn as held by who's token; a grant past GRANT_CONNECTIONS, or past the grants' share, is refused"""
        with self.olock:
            c = self.conns.get(conn)
            if c is None:
                return False
            if who[0] == 'grant':
                if self.hub is not None:              # a grant revoked since its token was read (its connections already ended)
                    with self.hub.cond:
                        if not any(g['id'] == who[3] for g in self.hub.grants.values()):
                            return False
                held = [k for k, x in self.conns.items() if x['auth'] and x.get('gid') and k is not conn]
                mine = sum(1 for k in held if self.conns[k]['gid'] == who[3])
                if mine >= GRANT_CONNECTIONS or len(held) >= MAX_CONNECTIONS - HOST_RESERVE:
                    return False
            c.update(auth=True, gid=who[3] or None, since=time.monotonic())
            return True

    def end_grant(self, gid: str):
        """end every connection a revoked grant holds"""
        with self.olock:
            gone = [k for k, c in self.conns.items() if c.get('gid') == gid]
            for k in gone:
                del self.conns[k]
        for k in gone:
            self._end(k)

    def mark(self, conn: socket.socket, **how):
        with self.olock:
            c = self.conns.get(conn)
            if c is not None:
                c.update(how)
                c['since'] = time.monotonic()

    @staticmethod
    def _end(conn: socket.socket):
        try:
            conn.shutdown(socket.SHUT_RDWR)          # its handler's read or write returns at once; its thread ends
        except OSError:
            pass

    def _reap(self):
        """end every connection whose request (its line, headers and body) is not all here by its deadline"""
        while not self.closed.wait(min(1.0, HEADER_S / 4)):
            now = time.monotonic()
            with self.olock:
                late = [k for k, c in self.conns.items() if c['reading'] and now > c['until']]
                for k in late:
                    del self.conns[k]
            for k in late:
                self._end(k)

    def process_request(self, request, client_address):
        victim = None
        with self.olock:
            if len(self.conns) >= MAX_CONNECTIONS:
                now = time.monotonic()
                bare = [(c['since'], k) for k, c in self.conns.items() if not c['auth'] and now - c['born'] >= EVICT_AFTER_S]
                if bare:
                    victim = min(bare, key=lambda x: x[0])[1]
                    del self.conns[victim]
            full = len(self.conns) >= MAX_CONNECTIONS
            if not full:
                self.conns[request] = {'reading': True, 'until': time.monotonic() + HEADER_S, 'auth': False, 'gid': None,
                                       'since': time.monotonic(), 'born': time.monotonic()}
        if victim is not None:
            self._end(victim)
        if full:
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.olock:
                self.conns.pop(request, None)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], OSError):   # a connection ended here (above) or by its client: nothing to report
            return
        super().handle_error(request, client_address)

    def server_close(self):
        self.closed.set()
        super().server_close()


def check_listen(host: str) -> str | None:
    """why this address may not be listened on, or None: IPv4 loopback or the tailnet (100.64.0.0/10) only. The page, its
    token and every screen go over plain HTTP: on a LAN (RFC 1918) anyone on it would read them, so that is refused too"""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return '--listen takes an address, not a name'
    if not (ip.version == 4 and (ip.is_loopback or ip in TAILNET)):
        return 'listen on loopback or the tailnet (100.64.0.0/10), never another: this server speaks plain HTTP'
    return None


def allowed_hosts(listen_host: str, port: str, extra: list[str]) -> frozenset[str]:
    """the Host headers this server answers: its own address (and localhost for loopback), and each --allow-host"""
    names = {'%s:%s' % (listen_host, port)}
    if ipaddress.ip_address(listen_host).is_loopback:
        names.add('localhost:%s' % port)
    names.update(h.strip().lower() for h in extra if h.strip())
    return frozenset(n.lower() for n in names)


def read_token(tf: Path) -> str:
    """the host token: minted into a new mode-600 file when there is nothing at its name. Read as `frostline view` and review/edge
    read it: the file is no link (O_NOFOLLOW) and no FIFO or device, it is this account's, nobody else may read or write it (no
    group or other bits), and it is at most TOKEN_FILE_MAX bytes; anything else stops the server"""
    if not os.path.lexists(tf):
        tf.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(tf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.write(fd, secrets.token_urlsafe(TOKEN_BYTES).encode())
        os.close(fd)
    try:
        fd = os.open(tf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as e:
        raise SystemExit('%s is a link: name the file itself' % tf if e.errno == errno.ELOOP else '%s: %s' % (tf, e.strerror)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SystemExit('%s is not a regular file' % tf)
        if st.st_uid != os.getuid():
            raise SystemExit('%s is not this account\'s (uid %d)' % (tf, st.st_uid))
        if st.st_mode & 0o077:
            raise SystemExit('%s is open to its group or others (mode %o): chmod 600 it' % (tf, stat.S_IMODE(st.st_mode)))
        raw = b''
        while len(raw) <= TOKEN_FILE_MAX and (more := os.read(fd, TOKEN_FILE_MAX + 1 - len(raw))):
            raw += more
    finally:
        os.close(fd)
    if len(raw) > TOKEN_FILE_MAX:
        raise SystemExit('%s is larger than a token file (%d bytes at most)' % (tf, TOKEN_FILE_MAX))
    token = raw.decode('utf-8', 'replace').strip()
    if len(token) < 24:
        raise SystemExit('%s holds no token of 24 characters or more' % tf)
    if not BEARER.fullmatch('Bearer ' + token):
        raise SystemExit("%s holds a character that no token has (letters, digits and ._~+/- are a token's, and = at its end)" % tf)
    return token


def write_ready(path: Path, listen: str, scene: bool, drawn: bool = False) -> None:
    """says this process holds listen: {pid, listen, scene}, and drawn when --drawn is on, written once the port is bound, so whoever started it (frostline
    view) knows the port is this server's before it shows a link. The folder is this account's and nobody else's (mode 700),
    the file mode 600 and swapped in whole, so no other account can forge it or read it half written."""
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(folder)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise SystemExit('%s must be a folder of this account that nobody else can open (mode 700)' % folder)
    tmp = folder / ('.%s.%d' % (path.name, os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'pid': os.getpid(), 'listen': listen, 'scene': scene, **({'drawn': True} if drawn else {})}, f)
    os.replace(tmp, path)


def notify_ready() -> None:
    """tells systemd this server is up (a Type=notify unit: frostline view's systemd-run returns only then, or fails when this
    process ends first); nothing without NOTIFY_SOCKET"""
    where = os.environ.pop('NOTIFY_SOCKET', '')   # popped: the CLI processes this server runs are not this unit's main process
    if not where:
        return
    if where.startswith('@'):
        where = '\0' + where[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as s:
        s.sendto(b'READY=1', where)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--listen', default='127.0.0.1:7447', help='loopback or a tailnet address (100.64.0.0/10)')
    ap.add_argument('--token-file', default=str(Path.home() / '.config' / 'frostline-canvas' / 'token'))
    ap.add_argument('--origin', help='the review page origin allowed to frame this view')
    ap.add_argument('--review', help='the review server\'s address, linked from the page (e.g. http://HOST:PORT/)')
    ap.add_argument('--public-host', help='the name browsers use, in the printed link (default: the listen address)')
    ap.add_argument('--allow-host', action='append', default=[],
                    help='another HOST:PORT browsers reach this server as (a forward): its Host header is answered')
    ap.add_argument('--cli', default=os.environ.get('FROSTLINE_CLI') or 'frostline')
    ap.add_argument('--scene', action='store_true',
                    help='serve the `scene` source and CanvasKit for the drawn renderer, which a page with scene=1 in its link '
                         'uses (off: tiles show pictures only)')
    ap.add_argument('--drawn', action='store_true',
                    help='every page draws the devices from their scenes, unless its link says scene=0; pictures show wherever '
                         'the drawing does not know what the device shows')
    ap.add_argument('--canvaskit', default=os.environ.get('FROSTLINE_CANVASKIT'),
                    help='the folder holding canvaskit.js and canvaskit.wasm (the kit fetches them, pinned, at build time); '
                         'checked against the pin at start (no links, nobody else can write them), and anything else stops the '
                         'server; without it drawn tiles show the frames')
    ap.add_argument('--ready-file', help='once the port is held, write {pid, listen, scene} here (port 0: the one the kernel gave)')
    ap.add_argument('--until-stdin-ends', action='store_true',
                    help='stop when stdin ends: run over ssh by the review server, it ends with that connection')
    a = ap.parse_args()
    host, _, port = a.listen.rpartition(':')
    why = check_listen(host)
    if why:
        ap.error(why)
    canvaskit = None
    if a.drawn and not (a.scene and a.canvaskit):
        ap.error('--drawn needs --scene and --canvaskit')
    if a.scene:
        enable_scene(a.drawn)
    if a.scene and a.canvaskit:
        try:
            canvaskit = load_canvaskit(Path(a.canvaskit))
        except ValueError as e:   # a CanvasKit that is not the kit's is never served, and nothing else is either
            ap.error('--canvaskit refused: %s' % e)
    tf = Path(a.token_file)
    token = read_token(tf)
    hub = Hub(a.cli, token)
    hub.review = a.review
    shown = a.public_host or host
    if not port.isdigit() or int(port) > 65535:
        ap.error('--listen takes HOST:PORT, PORT 0 for any free one')
    # bound first, so port 0 names the port the kernel gave; the handler, with the Host headers that port makes, is set before
    # the first request is taken
    srv = Server((host, int(port)), make_handler(hub, a.origin, hosts=frozenset({'unbound'}), canvaskit=canvaskit), hub=hub)
    port = str(srv.server_address[1])
    hosts = allowed_hosts(host, port, [*a.allow_host, *(['%s:%s' % (a.public_host, port)] if a.public_host else [])])
    srv.RequestHandlerClass = make_handler(hub, a.origin, hosts=hosts, canvaskit=canvaskit)
    if a.ready_file:
        write_ready(Path(a.ready_file), '%s:%s' % (host, port), a.scene, a.drawn)
    # the token is never printed (a terminal or a journal keeps what it is shown): the link names the file it is in
    print('Frostline canvas on http://%s:%s/ (open it with #t=TOKEN; the token is in %s)' % (shown, port, tf), flush=True)
    notify_ready()
    if a.until_stdin_ends:
        def held():
            while sys.stdin.buffer.read(4096):
                pass
            srv.shutdown()
        threading.Thread(target=held, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        hub.stop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
