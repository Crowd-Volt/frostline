"""HTTPS fixture for Wikipedia's search and linked-article flow on the offline board."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / '_lib'))
sys.path.insert(0, str(HERE))
import fx
import labca
from serve import PCS_REL

WORK = Path.home() / '.cache/frostline-fixtures/wikipedia'
SERVE = HERE / 'serve.py'
PORT = 15443
HOSTS = ('en.wikipedia.org', 'en.m.wikipedia.org', 'meta.wikimedia.org')
PCS_SHA256 = '4763874565b36f7c64df602c1aed423414ee01ef73e059fb6cc71bab4e10f3d8'


def stop():
    fx.stop_exact(fx.read_state(WORK).get('pid'), str(SERVE), str(WORK))
    shutil.rmtree(WORK, ignore_errors=True)


def main():
    app_root = os.environ.get('FROSTLINE_BOARD_APP_ROOT')
    if not app_root:
        return fx.out(ok=True, skipped='offline board disabled')

    command = sys.argv[1]
    if command == 'down':
        stop()
        return fx.out(ok=True, data_deleted=not WORK.exists())
    if command == 'status':
        return fx.out(ok=fx.alive(fx.read_state(WORK).get('pid')) and not fx.port_free(PORT))
    if command != 'up':
        return fx.out(ok=False, error=f'unknown fixture command {command}')

    stop()
    script = Path(app_root) / PCS_REL
    if not script.is_file() or hashlib.sha256(script.read_bytes()).hexdigest() != PCS_SHA256:
        return fx.out(ok=False, error='the pinned Wikipedia PCS test script is unavailable')
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='Wikipedia fixture port occupied')
    fx.fresh_work(WORK)
    labca.make(WORK, dns_names=HOSTS)
    with (WORK / 'https.log').open('w') as log:
        proc = subprocess.Popen([sys.executable, '-IB', str(SERVE), str(WORK)], stdout=log, stderr=log,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    fx.write_state(WORK, pid=proc.pid)
    for _ in range(100):
        if proc.poll() is not None:
            break
        if not fx.port_free(PORT):
            return fx.out(ok=True, api='https://en.wikipedia.org', listen=[f'127.0.0.1:{PORT}'],
                          trust_roots=[str(WORK / 'ca.pem')])
        time.sleep(0.05)
    stop()
    return fx.out(ok=False, error='Wikipedia fixture did not start')


if __name__ == '__main__':
    sys.exit(main())
