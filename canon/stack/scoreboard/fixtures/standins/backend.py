"""Offline HTTPS stand-ins for public hosts the board's apps contact first (fixtures/standins.json, root ruling 31).

  backend.py up | down | status

up: a fresh WORK, a lab CA (2 days, its key deleted after signing) and a server certificate for every host in standins.json,
then serve.py on 127.0.0.1:PORT. board-network.dnsmasq resolves the hosts to ADDRESS and board-network.nft redirects
ADDRESS:443 to PORT. Prints one JSON line with the CA in trust_roots (run.py adds it to each device for the run and removes
it at down). Off the offline board (no FROSTLINE_BOARD_APP_ROOT) the real hosts are reachable, so up only reports skipped."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / '_lib'))
import fx
import labca

CONFIG = HERE.parent / 'standins.json'
SERVE = HERE / 'serve.py'
WORK = Path.home() / '.cache/frostline-fixtures/standins'


def stop():
    fx.stop_exact(fx.read_state(WORK).get('pid'), str(SERVE), str(WORK))
    shutil.rmtree(WORK, ignore_errors=True)


def main():
    doc = json.loads(CONFIG.read_text())
    port, hosts = int(doc['port']), sorted(doc['hosts'])
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if not os.environ.get('FROSTLINE_BOARD_APP_ROOT'):   # before the dispatch (as wikipedia): status is ok when skipped
        return fx.out(ok=True, skipped='offline board disabled')
    if command == 'down':
        stop()
        return fx.out(ok=True, data_deleted=not WORK.exists())
    if command == 'status':
        return fx.out(ok=fx.alive(fx.read_state(WORK).get('pid')) and not fx.port_free(port))
    if command != 'up':
        return fx.out(ok=False, error=f'unknown fixture command {command}')
    stop()
    if not fx.port_free(port):
        return fx.out(ok=False, error='stand-in port occupied')
    fx.fresh_work(WORK)
    labca.make(WORK, dns_names=hosts)
    with (WORK / 'https.log').open('w') as log:
        proc = subprocess.Popen([sys.executable, '-IB', str(SERVE), str(CONFIG), str(WORK)], stdout=log, stderr=log,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    fx.write_state(WORK, pid=proc.pid)
    for _ in range(100):
        if proc.poll() is not None:
            break
        if not fx.port_free(port):
            return fx.out(ok=True, hosts=hosts, listen=[f'127.0.0.1:{port}'], trust_roots=[str(WORK / 'ca.pem')])
        time.sleep(0.05)
    stop()
    return fx.out(ok=False, error='stand-in server did not start')


if __name__ == '__main__':
    sys.exit(main())
