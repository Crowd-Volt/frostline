#!/usr/bin/env python3
"""A per-run TOTP secret for Ente Auth's offline flow (lab 4 L4-0149, root's secret hygiene ask 2026-11-11).

  backend.py up | down | status

up:   a fresh WORK (0700, ~/.cache/frostline-fixtures/totp, outside the repo) with secrets.json (0600): {"secret": a random
      RFC 4648 base32 TOTP key, 16 characters = 80 bits}. Flows type it with {"type": {"secret": "totp.secret"}}, i.e.
      `frostline type --secret` from stdin: never in argv, run results or agent-calls.jsonl. No server, no network, no account.
down: deletes WORK. Prints one JSON line; the secret is never printed.
The Ente flow used to carry the RFC 6238 documentation example key literally (L4-0144); lab 3 flagged it (11-11)."""
import argparse, base64, secrets, shutil, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

D_WORK = Path.home() / '.cache/frostline-fixtures/totp'


def up(a):
    work = fx.fresh_work(Path(a.work))
    key = base64.b32encode(secrets.token_bytes(10)).decode()   # 16 base32 characters, no padding
    sp = fx.write_secrets(work, {'secret': key})
    return fx.out(ok=True, secrets=str(sp), chars=len(key))


def down(a):
    work = Path(a.work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, data_deleted=not work.exists())


def status(a):
    return fx.out(ok=(Path(a.work) / 'secrets.json').is_file())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status'])
    ap.add_argument('--work', default=str(D_WORK))
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
