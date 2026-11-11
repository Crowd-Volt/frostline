#!/usr/bin/env python3
"""Generated media and documents served on the lab (wave 4, lab 4 turn 45, L4-0144): VLC's network stream, Kiwix's lab ZIM.

  backend.py up | down | status

up:   a fresh WORK/www (0700), made here (nothing downloaded; the content is ours, CC0):
      - sample.mp4: 30 s colour bars + a 440 Hz tone, H.264 + AAC, faststart (jellyfin-ffmpeg);
      - sample.mp3: 30 s tone (MP3);
      - wave4.zim: a 3-article ZIM ("Frostline", "Paris", "Wave 4"; our own text) when python-libzim is installed in
        ~/.local/opt/libzim-venv (optional; reported as zim: false otherwise);
      served by Python's http.server on http://127.0.0.1:18991 only.
down: stops the server by its recorded PID (exact argv) and deletes WORK.
No accounts, no secrets. Prints one JSON line."""
import argparse, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/labfiles'
VENV_PY = HOME / '.local/opt/libzim-venv/bin/python3'
PORT = 18991
ARTICLES = [('Frostline', 'Frostline runs iOS simulator apps on ARM64 Linux. This article is part of the lab ZIM fixture.'),
            ('Paris', 'Paris is the capital of France. This short article was written for the Frostline lab ZIM fixture.'),
            ('Wave 4', 'Wave 4 is the honest test: fifteen fresh apps run untuned. See also the Paris and Frostline articles.')]
ZIM_SCRIPT = r'''
import sys
from libzim.writer import Creator, Item, StringProvider, Hint
class A(Item):
    def __init__(s, path, title, html): s.p, s.t, s.h = path, title, html
    def get_path(s): return s.p
    def get_title(s): return s.t
    def get_mimetype(s): return 'text/html'
    def get_contentprovider(s): return StringProvider(s.h)
    def get_hints(s): return {Hint.FRONT_ARTICLE: True}
arts = [l.split('\t', 1) for l in sys.stdin.read().splitlines()]
with Creator(sys.argv[1]).config_indexing(True, 'eng') as c:
    c.set_mainpath(arts[0][0].replace(' ', '_'))
    for k, v in (('Name', 'frostline_en_wave4'), ('Title', 'Frostline Wave 4'), ('Creator', 'Frostline lab'), ('Publisher', 'Frostline lab'),
                 ('Description', 'Three short lab articles'), ('Language', 'eng'), ('Date', '2026-11-10')):
        c.add_metadata(k, v)
    for t, body in arts:
        links = ' '.join('<a href="%s">%s</a>' % (o.replace(' ', '_'), o) for o, _ in arts if o != t)
        c.add_item(A(t.replace(' ', '_'), t, '<html><head><meta charset="utf-8"><title>%s</title></head><body><h1>%s</h1><p>%s</p><p>%s</p></body></html>' % (t, t, body, links)))
'''


def up(a):
    work = Path(a.work)
    ff = fx.ffmpeg()
    if not ff:
        return fx.out(ok=False, error='ffmpeg missing')
    fx.stop_exact(fx.read_state(work).get('pid'), 'http.server', str(work))
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work = fx.fresh_work(work)
    www = work / 'www'
    www.mkdir()
    q = ['-hide_banner', '-loglevel', 'error']
    try:
        subprocess.run([str(ff)] + q + ['-f', 'lavfi', '-i', 'smptehdbars=size=640x360:rate=30', '-f', 'lavfi', '-i', 'sine=frequency=440',
                                        '-t', '30', '-c:v', 'libx264', '-profile:v', 'main', '-pix_fmt', 'yuv420p', '-preset', 'veryfast',
                                        '-c:a', 'aac', '-b:a', '96k', '-shortest', '-movflags', '+faststart', '-metadata', 'title=Frostline sample',
                                        str(www / 'sample.mp4')], check=True, timeout=300)
        subprocess.run([str(ff)] + q + ['-f', 'lavfi', '-i', 'sine=frequency=523:duration=30', '-c:a', 'libmp3lame', '-b:a', '128k',
                                        '-metadata', 'title=Frostline sample tone', str(www / 'sample.mp3')], check=True, timeout=120)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        return fx.out(ok=False, error='media generation failed: %s' % type(e).__name__)
    zim = False
    if VENV_PY.is_file():
        r = subprocess.run([str(VENV_PY), '-I', '-c', ZIM_SCRIPT, str(www / 'wave4.zim')], input='\n'.join('%s\t%s' % x for x in ARTICLES),
                           capture_output=True, text=True, timeout=120)
        zim = r.returncode == 0 and (www / 'wave4.zim').is_file()
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen([sys.executable, '-I', '-m', 'http.server', str(PORT), '--bind', '127.0.0.1', '--directory', str(www)],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(work))
    fx.write_state(work, pid=p.pid)
    if not fx.wait_http('http://127.0.0.1:%d/sample.mp4' % PORT, 20, p):
        fx.stop_exact(p.pid, 'http.server', str(work))
        return fx.out(ok=False, error='file server did not start')
    return fx.out(ok=True, api='http://127.0.0.1:%d' % PORT, listen=fx.listeners([PORT]), files=sorted(x.name for x in www.iterdir()),
                  zim=zim, seconds=round(time.time() - t, 1))


def down(a):
    work = Path(a.work)
    pid = fx.stop_exact(fx.read_state(work).get('pid'), 'http.server', str(work))
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=fx.port_free(PORT))


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')), pid=st.get('pid'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status'])
    ap.add_argument('--work', default=str(D_WORK))
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
