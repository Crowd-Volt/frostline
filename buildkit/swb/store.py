"""The store of compiled files: a file of C++ or Objective-C++ that was compiled once is taken from here, in every project and every checkout of the user.

clang does the work itself. It has a store of its own (LLVM's CAS): it reads a file with all its headers as a compile does, makes a key of all that it found and of every word
of the command, and looks whether an object with that key is there. So a changed header, macro, compiler or SDK is another key, and so is a header that lies in the way
now and was not there before. bin/fl-clang calls it that way, file by file.

What this file does is around it:
  - The paths. An object holds the paths of its sources, for a debugger and in __FILE__, so two checkouts would never share one. In a compile through the store the project's
    folder is called /^project, the folders above it /^above, /^above2 ..., what flb makes for it /^build. clang writes the real paths into its messages and its list of headers.
  - One folder for each compiler, and what other compilers left goes when room is needed.
  - The size (FLB_STORE, 10G when it is not set; 0 is no store). clang keeps two generations: what is used goes from the older one into the newer one. When the
    newer one has half of the size, a new one begins and the oldest goes.
  - After a restart of the machine the store is checked before its first use: a power cut can leave files that were written in part.

What the key does not hold is not kept: bin/fl-clang says what that is. Whatever goes wrong with the store, the file is compiled without it.
C and Objective-C that import modules are not kept: the engine plans these compiles itself, and most take no longer than a look into the store."""
import contextlib
import fcntl
import hashlib
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

SIZE = '10G'
PAGE = '-fdepscan-prefix-map=/^page='                                   # bin/fl-clang has it too
NONE = '/none'                                                          # the page of what does not go through the store. clang refuses the word with nothing behind it, and it scans a file before bin/fl-clang sees it
GENERATION = re.compile(r'v1\.\d+')


def bytes_of(text):
    """How many bytes a size such as 10G, 500M or 0 is; None for something else"""
    found = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([KMGT]?)i?B?', text.strip(), re.I)
    return int(float(found[1]) * 1024 ** ' KMGT'.index(found[2].upper() or ' ')) if found else None


def in_words(size):
    return '%.1f GB' % (size / 1024 ** 3) if size >= 1024 ** 3 else '%d MB' % (size / 1024 ** 2)


def wanted(env=os.environ):
    """The size that the user gives the store, in bytes"""
    size = bytes_of(env.get('FLB_STORE') or SIZE)
    if size is None:
        raise ValueError('FLB_STORE is a size such as 10G, or 0 for no store; %r is not' % env['FLB_STORE'])
    return size


def used(folder):
    """What the files below FOLDER take on the disk. Some of the store's are much longer than what is in them."""
    total = 0
    for base, _, names in os.walk(folder):
        for name in names:
            try:
                about = os.lstat(os.path.join(base, name))
                total += min(about.st_size, about.st_blocks * 512)
            except FileNotFoundError:
                pass
    return total


def generations(inside):
    """The folders in which clang keeps things, the newest last"""
    return sorted((one for one in inside.iterdir() if GENERATION.fullmatch(one.name)), key=lambda one: int(one.name[3:]))


def reason(done):
    """Why the program DONE stopped, in one line. One that crashes prints a list of places in itself last, which tells nobody anything."""
    lines = [line for line in done.stderr.splitlines() if line.strip()]
    named = next((line.strip() for line in lines if re.search(r'\berror: |\bERROR: ', line)), None)
    if named or lines and not re.match(r'\s*#\d+ ', lines[-1]):
        return named or lines[-1].strip()
    return 'it crashed (exit status %d)' % done.returncode if lines else 'it does not say why (exit status %d)' % done.returncode


class Store:
    """FOLDER: where the stores of all compilers lie. SWIFT: the folder usr of the toolchain whose clang compiles."""
    def __init__(self, folder, swift, size=None):
        self.folder, self.clang, self.size = Path(folder), Path(swift) / 'bin/clang', wanted() if size is None else size
        built, about = Path(swift).parent.with_name('swift.built-from'), self.clang.stat()
        named = '%s %d %d' % (built.read_text() if built.is_file() else '', about.st_size, about.st_mtime_ns)
        self.place = self.folder / hashlib.sha256(named.encode()).hexdigest()[:16]
        self.inside = self.place / 'store'                              # clang's own

    # ------------------------------------------------------------ before a build
    def ready(self):
        """None when compiles can use the store; else why they cannot"""
        try:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            about = self.folder.lstat()
            if not stat.S_ISDIR(about.st_mode) or about.st_uid != os.getuid():
                return '%s is not a folder of yours' % self.folder
            if about.st_mode & 0o077:                                   # who can write here decides what is in your apps
                self.folder.chmod(0o700)
            self.place.mkdir(mode=0o700, exist_ok=True)
            os.utime(self.place)                                        # used now: the last to go when room is needed
            boot, mark = Path('/proc/sys/kernel/random/boot_id').read_text(), self.place / 'checked'
            with open(self.place / 'lock', 'w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)                        # of two builds that begin after one restart, one looks
                if not mark.is_file() or mark.read_text() != boot:
                    trouble = self.trouble()
                    if trouble:
                        return trouble
                    mark.write_text(boot)
        except OSError as error:
            return str(error)

    def trouble(self):
        """Look whether the store still holds what was put into it, and throw it away when it does not; then whether clang can use one here at all. None, or what is wrong."""
        if self.inside.is_dir() and self.damaged():
            shutil.rmtree(self.inside)
        source, made = self.place / 'trial.c', self.place / 'trial.o'
        source.write_text('int trial;\n')
        try:
            for _ in range(2):                                          # the second one takes it from the store
                done = subprocess.run([str(self.clang), '-target', 'arm64-apple-ios17.0-simulator', '-fdepscan=inline', '-Xclang', '-fcas-path', '-Xclang', str(self.inside), '-Xclang', '-fcache-compile-job',
                                       '-Rcompile-job-cache', '-c', str(source), '-o', str(made)], capture_output=True, text=True, errors='replace')
            silent = subprocess.run([str(self.clang), '-target', 'arm64-apple-ios17.0-simulator', '--serialize-diagnostics', str(self.place / 'silence.dia'), '-c', str(source), '-o', str(made)], capture_output=True)
            if done.returncode or silent.returncode or 'compile job cache hit' not in done.stderr:
                return 'clang cannot use a store in %s: %s' % (self.place, reason(done))
        finally:
            source.unlink()
            made.unlink(missing_ok=True)

    def damaged(self):
        """clang can compare all sums in its store. Only its server for scanning does so, before it opens its files; it cannot open one below /dev/null, and ends there."""
        done = subprocess.run([str(self.clang), '-cc1depscand', '-serve', '/dev/null/server', '-cas-args', '-fcas-path', str(self.inside)], capture_output=True, text=True, errors='replace',
                              env=dict(os.environ, LLVM_CAS_FORCE_VALIDATION='1'))
        return 'cannot open pidfile' not in done.stderr or any(self.inside.glob('corrupt.*'))

    def page(self, work, names, on=True):
        """Write what bin/fl-clang has to know for the build in WORK, at WORK/store/page. NAMES: {name: folder}, what a folder is called in the objects. Without a store (not ON)
        the page says so: the commands of a build stay the same, so nothing is compiled again because of it."""
        about = work / 'store'
        about.mkdir(parents=True, exist_ok=True)
        (about / 'tally').write_bytes(b'')
        names = {name: folder for name, folder in names.items() if name == 'build' or not folder.is_relative_to(names['build'])}
        for number, above in enumerate(names['project'].parents, 1):
            if above != Path('/'):
                names['above%s' % (number if number > 1 else '')] = above
        fits = on and not any('\n' in str(folder) for folder in names.values())
        lines = [str(self.inside) if fits else '', str(self.place / 'silence.dia'), str(about / 'known'), str(about / 'tally'), *('/^%s=%s' % one for one in names.items())]
        page, text = about / 'page', '\n'.join(lines) + '\n'
        if not page.is_file() or page.read_text() != text:
            page.write_text(text)

    # ------------------------------------------------------------ after a build
    def fit_in(self):
        """Bring the store down to its size. The text for the user when that throws away what this build put in, else None. Another build that has it open now does it later."""
        if not (self.inside / 'lock').is_file():
            return None
        with open(self.inside / 'lock', 'r+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            kept = generations(self.inside)
            while len(kept) > 2:
                shutil.rmtree(kept.pop(0))
            if not kept:
                return None
            sizes = {one: used(one) for one in kept}
            total, disk = sum(sizes.values()), shutil.disk_usage(self.folder)
            size = min(self.size, (total + disk.free) // 2)             # a disk that is nearly full does not become full because of this
            others = sorted((one for one in self.folder.iterdir() if one.is_dir() and one != self.place), key=lambda one: one.stat().st_mtime)
            while others and total + sum(map(used, others)) > size:
                shutil.rmtree(others.pop(0), ignore_errors=True)
            if len(kept) == 2 and total > size:
                shutil.rmtree(kept[0])
                total = sizes[kept[1]]
            newest = kept[-1]
            if sizes[newest] > size // 2:
                newest.with_name('v1.%d' % (int(newest.name[3:]) + 1)).mkdir(mode=0o700)
            if total > size:
                shutil.rmtree(newest)
                if size < self.size:
                    return 'the disk has little room left, so nothing is kept in the store of compiled files'
                return 'the store of compiled files holds %s, and this build alone filled %s of it, so nothing is kept. FLB_STORE=%dG makes it larger' % (in_words(size), in_words(total), 2 * total // 1024 ** 3 + 1)



@contextlib.contextmanager
def during(work, names, swift, say, env=os.environ):
    """Around a build in WORK: the store in $FL_STORE is ready before it and has its size after it. No trouble with it ends the build. NAMES as Store.page has them; SAY tells the
    user a sentence."""
    try:
        size, trouble = wanted(env) if env.get('FL_STORE') else 0, None
    except ValueError as error:
        size, trouble = 0, str(error)
    kept = Store(env.get('FL_STORE') or '/', swift, size)
    trouble = trouble or size and kept.ready()
    if trouble:
        say('warning: this build goes without the store of compiled files: %s' % trouble)
    on = bool(size) and not trouble
    kept.page(work, names, on)
    yield
    if on:
        did = tally(work)
        if did['hit']:
            say('%d of %d files of C++ and Objective-C++ came from the store of compiled files' % (did['hit'], sum(did.values())))
        trouble = kept.fit_in()
        if trouble:
            say('warning: ' + trouble)


def tally(work):
    """What the compiles of the last build in WORK did: {'hit': ..., 'miss': ..., 'without': ...}"""
    try:
        said = (work / 'store/tally').read_text().split()
    except OSError:
        said = []
    return {one: said.count(one) for one in ('hit', 'miss', 'without')}


def clear(folder):
    """Throw away all stores below FOLDER, at once for every build: one that runs now makes a new store, or goes without."""
    if folder.is_dir():
        gone = folder.with_name('%s-gone-%d' % (folder.name, os.getpid()))
        folder.rename(gone)
        shutil.rmtree(gone)
