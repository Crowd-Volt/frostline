#!/usr/bin/env python3
"""Generated media and documents served on the lab (wave 4, lab 4 turn 45, L4-0144): VLC's network stream, Kiwix's lab ZIM;
wave 5 (lab 4 turn 48, L4-0147): Open GPX Tracker's GPX, KeePassium's database, Delta's ROM, Pocket Casts' mp3.

  backend.py up | down | status

up:   a fresh WORK/www (0700), made here (nothing downloaded; the content is ours, CC0):
      - sample.mp4: 30 s of ffmpeg's testsrc2 (a moving pattern with a frame counter) + a 440 Hz tone, H.264 + AAC, faststart
        (jellyfin-ffmpeg). L4-0147: it was SMPTE colour bars, a still picture, so a playing video never changed on screen: VLC's
        "the player never shows" (t47-w4diag-a) was the full-screen player on frame 1 of a static clip with its controls hidden
        (MEASURED p1.png), and its `changed` check could not pass by construction;
      - sample.mp3: 30 s tone (MP3);
      - wave4.zim: a 3-article ZIM ("Frostline", "Paris", "Wave 4"; our own text) when python-libzim is installed in
        ~/.local/opt/libzim-venv (optional; reported as zim: false otherwise);
      - wave5.gpx: a 12-point track "Frostline Lab Walk" around the simulator's default location (GPX 1.1, ours);
      - wave5.kdbx: a KeePass 4 database (pykeepass 4.1.1 in ~/.local/opt/pykeepass-venv, optional: kdbx false otherwise)
        with one entry "Lab Router" / user "lab-admin"; its master password and the entry's password are random, only in
        WORK/secrets.json (0600; keys kdbx_password, kdbx_entry_password), typed by flows with `type --secret`;
      - wave5.nes: an 82-byte NES program of our own (iNES, NROM: 16 KB PRG + 8 KB empty CHR; CC0) that cycles the backdrop
        colour every 16 frames, so a running emulator shows frames that change (Delta's `changed` check);
      served by Python's http.server on http://127.0.0.1:18991 only.
down: stops the server by its recorded PID (exact argv) and deletes WORK.
No accounts; the only secrets are the throwaway database's two passwords. Prints one JSON line."""
import argparse, json, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/labfiles'
VENV_PY = HOME / '.local/opt/libzim-venv/bin/python3'
KP_PY = HOME / '.local/opt/pykeepass-venv/bin/python3'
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

KDBX_SCRIPT = r'''
import json, sys
from pykeepass import create_database
v = json.loads(sys.stdin.read())
kp = create_database(sys.argv[1], password=v['kdbx_password'])
g = kp.add_group(kp.root_group, 'Lab')
kp.add_entry(g, 'Lab Router', 'lab-admin', v['kdbx_entry_password'], url='http://127.0.0.1:18991/', notes='Frostline lab entry (throwaway)')
kp.add_entry(kp.root_group, 'Wave 5 Notes', 'frostline', v['kdbx_entry_password'] + '-2')
kp.save()
'''


def nes_rom():
    """iNES NROM-128: reset disables NMI/rendering, waits two vblanks, then loops: wait 16 vblanks (BIT $2002 polling), write
    palette $3F00 = Y & $3F, reset the PPU address and scroll, show the background (all-zero tiles: every pixel is the backdrop),
    INY. Hand-assembled at $C000 (vectors NMI/IRQ -> RTI)."""
    code = bytes.fromhex(
        '78 D8 A2 40 8E 17 40 A2 FF 9A E8 8E 00 20 8E 01 20 8E 10 40'   # C000 sei cld; ldx #$40 stx $4017; ldx #$ff txs inx; stx $2000/$2001/$4010
        '2C 02 20 10 FB 2C 02 20 10 FB'                                  # C014 two vblank waits
        'A0 00 A2 10 2C 02 20 10 FB CA D0 F8'                            # C01E ldy #0; loop: ldx #16; wait: bit $2002 bpl wait; dex bne wait
        'A9 3F 8D 06 20 A9 00 8D 06 20 98 29 3F 8D 07 20'                # C02A $2006 = $3F00; $2007 = Y & $3F
        'A9 00 8D 06 20 8D 06 20 8D 05 20 8D 05 20 A9 0A 8D 01 20'       # C03A address/scroll 0; $2001 = show background
        'C8 4C 20 C0 40'.replace(' ', ''))                               # C04D iny; jmp loop; C051 rti
    prg = bytearray(b'\xff' * 16384)
    prg[:len(code)] = code
    prg[0x3FFA:0x4000] = bytes([0x51, 0xC0, 0x00, 0xC0, 0x51, 0xC0])
    return b'NES\x1a' + bytes([1, 1, 0, 0]) + bytes(8) + bytes(prg) + bytes(8192)


def gpx():
    lat0, lon0 = 37.334922, -122.009033
    pts = ''.join('<trkpt lat="%.6f" lon="%.6f"><ele>%d</ele><time>2026-11-11T08:%02d:00Z</time></trkpt>' % (lat0 + 0.0004 * i, lon0 + 0.0003 * (i % 4), 20 + i, i)
                  for i in range(12))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Frostline lab" xmlns="http://www.topografix.com/GPX/1/1">'
            '<metadata><name>Frostline Lab Walk</name></metadata><trk><name>Frostline Lab Walk</name><trkseg>%s</trkseg></trk></gpx>\n' % pts)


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
        subprocess.run([str(ff)] + q + ['-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30', '-f', 'lavfi', '-i', 'sine=frequency=440',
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
    # Firefox (wave 5): a download, not inline playback. http.server sends .mp3 as audio/mpeg (Firefox plays it inline,
    # DownloadHelper.swift:37-61 at 94e3031e) and .bin as application/octet-stream
    shutil.copyfile(www / 'sample.mp3', www / 'sample.mp3.bin')
    (www / 'wave5.gpx').write_text(gpx())
    (www / 'wave5.nes').write_bytes(nes_rom())
    sec = {'kdbx_password': fx.new_password(), 'kdbx_entry_password': fx.new_password()}
    sp = fx.write_secrets(work, sec)
    kdbx = False
    if KP_PY.is_file():
        r = subprocess.run([str(KP_PY), '-I', '-c', KDBX_SCRIPT, str(www / 'wave5.kdbx')], input=json.dumps(sec), capture_output=True, text=True,
                           timeout=120)
        kdbx = r.returncode == 0 and (www / 'wave5.kdbx').is_file()
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen([sys.executable, '-I', '-m', 'http.server', str(PORT), '--bind', '127.0.0.1', '--directory', str(www)],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(work))
    fx.write_state(work, pid=p.pid)
    if not fx.wait_http('http://127.0.0.1:%d/sample.mp4' % PORT, 20, p):
        fx.stop_exact(p.pid, 'http.server', str(work))
        return fx.out(ok=False, error='file server did not start')
    return fx.out(ok=True, api='http://127.0.0.1:%d' % PORT, listen=fx.listeners([PORT]), files=sorted(x.name for x in www.iterdir()),
                  zim=zim, kdbx=kdbx, secrets=str(sp), seconds=round(time.time() - t, 1))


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
