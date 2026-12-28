"""Run a program of ours on one of Frostline's phones, for the two kinds of files that only iOS itself can make: Core ML's compiled models and SceneKit's scenes.

The phone is one of its own, without an app and without a window. It starts when a file needs it (some seconds), serves the whole build, and ends by itself ten minutes after its last
work. FL_TOOL_DEVICE names another one. What a program made is kept by what it was made from, so a build in which no such file changed starts no phone."""
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE, KIT = Path(__file__).resolve().parent, Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / 'bin'))
import publish  # noqa: E402

FROSTLINE = os.environ.get('FROSTLINE') or 'frostline'
DEVICE = os.environ.get('FL_TOOL_DEVICE') or 'flb-u%d' % os.getuid()             # a name has at most sixteen characters
KEPT, FRESH = 400, 86400    # so many results stay, the last used ones; and all that a build of the last day used, since it can still ask for them


class NoPhone(Exception):
    pass


def cache():
    """A folder for what was made. build.py names it, so that it lies beside everything else that the build keeps."""
    folder = Path(os.environ.get('FL_ON_PHONE') or Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'flb/on-phone')
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def frostline(*words, minutes=10):
    # Our own folder of stand-ins is first on the PATH of a build, and Frostline's programs mean this machine's tools.
    path = os.pathsep.join(one for one in os.environ.get('PATH', '').split(os.pathsep) if Path(one or '.').resolve() not in (HERE / 'bin', HERE / 'script-bin'))
    try:
        return subprocess.run([FROSTLINE, '--device', DEVICE, *map(str, words)], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace', timeout=60 * minutes, env={**os.environ, 'PATH': path})
    except FileNotFoundError:
        raise NoPhone('Frostline is not installed here (no `frostline` on PATH)') from None
    except subprocess.TimeoutExpired:
        raise NoPhone('`frostline %s` gave no answer within %d minutes' % (' '.join(map(str, words)), minutes)) from None


def answer(done):
    """What `frostline ... --json` says went wrong, with its next step"""
    for line in reversed((done.stdout + done.stderr).splitlines()):
        with contextlib.suppress(ValueError):
            said = json.loads(line)
            if isinstance(said, dict):
                return '. '.join(str(said[key]) for key in ('message', 'error', 'next') if said.get(key) and (key != 'error' or not said.get('message')))
    return (done.stderr or done.stdout).strip()[-600:]


def start():
    """A phone that is ready for a program. Several steps of a build ask at once, and one of them starts it."""
    with open(cache() / 'phone.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if frostline('device', 'spawn', '--check', minutes=1).returncode == 0:
            return
        done = frostline('up', '--exec-host', '--idle', '10m', '--json')
        if done.returncode:
            raise NoPhone('the phone %s did not start: %s' % (DEVICE, answer(done)))


def tool(program):
    path = KIT / 'on-phone' / program
    if not path.is_file():
        raise NoPhone('this kit has no %s: run buildkit/toolchain/setup.sh again' % program)
    return path


def run(program, words, shown, into, minutes=10):
    """Run PROGRAM, a file of KIT/on-phone, with WORDS. SHOWN, {name: a file or folder}, is what it reads: {name} in a word becomes its place on the phone, and {out} the folder that
    it writes to, whose content comes into the folder INTO. Returns (exit status, standard output, standard error)."""
    ours = tool(program)
    start()
    with tempfile.TemporaryDirectory(prefix='fl-on-phone-') as base:
        work, back = Path(base) / 'work', Path(base) / 'back'
        (work / 'out').mkdir(parents=True)
        shutil.copy2(ours, work / program)
        places = {'{out}': str(work / 'out')}
        for name, path in shown.items():
            place = work / name / Path(path).name
            place.parent.mkdir()
            (shutil.copytree if Path(path).is_dir() else shutil.copy2)(path, place)
            places['{%s}' % name] = str(place)
        for name, place in places.items():
            words = [str(word).replace(name, place) for word in words]
        done = frostline('device', 'spawn', '--same-path', work, '--same-path-rw', '--evidence-dir', back, '--timeout', 60 * minutes, '--', work / program, *words, minutes=minutes + 1)
        if done.returncode in (124, 125, 126, 127):
            raise NoPhone('%s did not run on the phone %s: %s' % (program, DEVICE, 'it took longer than %d minutes' % minutes if done.returncode == 124 else answer(done)))
        if (back / 'same-path/0/out').is_dir():
            shutil.copytree(back / 'same-path/0/out', into, dirs_exist_ok=True)
        return done.returncode, done.stdout, done.stderr


def content(*parts):
    """One name for PARTS: text, and the content of files and folders"""
    total = hashlib.sha256()
    for part in parts:
        for one in sorted(path for path in part.rglob('*') if path.is_file()) if isinstance(part, Path) and part.is_dir() else [part]:
            name, data = (str(one.relative_to(part)) if one != part else one.name, one.read_bytes()) if isinstance(one, Path) else ('', str(one).encode())
            total.update(b'%d %d\n' % (len(name.encode()), len(data)) + name.encode() + data)
    return total.hexdigest()[:32]


def there(name):
    """Whether something was made for NAME already. It counts as used now, so nothing takes it away before it is taken."""
    with contextlib.suppress(OSError):
        os.utime(cache() / name)
        return True
    return False


def once(name, make):
    """The folder that MAKE(folder) fills, made once for NAME"""
    folder = cache() / name
    if not folder.is_dir():
        with tempfile.TemporaryDirectory(prefix='.new-', dir=cache()) as stage:
            fresh = Path(stage) / 'made'
            fresh.mkdir()
            make(fresh)
            publish.readable(str(fresh))
            with contextlib.suppress(OSError):                  # another step was faster with the same
                fresh.rename(folder)
        for old in sorted((one for one in cache().iterdir() if one.is_dir() and not one.name.startswith('.')), key=lambda one: one.stat().st_mtime)[:-KEPT]:
            with contextlib.suppress(OSError):                  # another step was faster here too
                if old.stat().st_mtime < time.time() - FRESH:
                    shutil.rmtree(old, ignore_errors=True)
    os.utime(folder)
    return folder
