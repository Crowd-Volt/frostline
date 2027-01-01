"""What the tests share: a kit made of this checkout's scripts and of stand-ins for the compiled tools, and small Mach-O files and archives made by hand.

The scripts find their kit by the place where they lie, so a copy of them in a temporary folder uses the stand-ins there. A stand-in writes down the words it
was called with."""
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
RECORD = '''#!/usr/bin/env python3
import json, sys
with open(%r, 'a') as out:
    out.write(json.dumps(sys.argv) + '\\n')
%s
'''


def load(path, name=None):
    """A script of this checkout as a module. There is one `flb` for all tests, because the files of swb/commands use it too."""
    if path == 'flb' and 'flb' in sys.modules:
        return sys.modules['flb']
    path = ROOT / path
    name = name or 'buildkit_' + path.stem.replace('-', '_')
    sys.path.insert(0, str(path.parent))
    try:
        loader = SourceFileLoader(name, str(path))
        module = sys.modules[name] = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
        loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(path.parent))


def names():
    """The programs that have a second name: (that name, the program)"""
    return [line.split() for line in (ROOT / 'swb/names.txt').read_text().splitlines() if line.startswith('swb/')]


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='buildkit-test-')).resolve()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def file(self, name, content=b''):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path

    def kit(self, iphone=False):
        """A kit in the test's folder: our scripts, and an SDK that is nothing but its description, with IPHONE that of an iPhone too"""
        kit = self.dir / 'kit'
        shutil.copytree(ROOT / 'swb', kit / 'swb', symlinks=True, ignore=shutil.ignore_patterns('patches', '__pycache__'))
        shutil.copytree(ROOT / 'toolchain/lib', kit / 'lib', ignore=shutil.ignore_patterns('__pycache__'))
        for name, real in names():
            (kit / name).symlink_to(real)
        (kit / 'bin').mkdir()
        (kit / 'RELEASE').write_text('999.0.0\n')                  # never older than a Frostline on the machine that runs the tests
        for name, platform, link in (('iPhoneSimulator', 'iphonesimulator', 'default'), ('iPhoneOS', 'iphoneos', 'iphone'))[:1 + iphone]:
            (kit / 'sdk' / (platform + '27.3')).mkdir(parents=True)
            (kit / 'sdk' / (platform + '27.3') / 'SDK').symlink_to(self.sdk(name + '.sdk', name))
            (kit / 'sdk' / link).symlink_to(platform + '27.3')
        return kit

    def sdk(self, name, platform='iPhoneSimulator'):
        import plistlib
        sdk = self.dir / ('Platforms/%s.platform/Developer/SDKs' % platform) / name
        self.file(sdk / 'SDKSettings.json', json.dumps({'CanonicalName': platform.lower() + '27.3', 'Version': '27.3'}))
        self.file(sdk / 'System/Library/CoreServices/SystemVersion.plist', plistlib.dumps({'ProductBuildVersion': '24A1'}))
        return sdk

    def stand_in(self, path, does=''):
        """A program at PATH that writes its words into PATH.said and then does DOES, a piece of Python"""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(RECORD % (str(path) + '.said', does))
        path.chmod(0o755)
        return path

    def said(self, path):
        """The words of every call of the stand-in at PATH, without its own name"""
        record = Path(str(path) + '.said')
        return [json.loads(line)[1:] for line in record.read_text().splitlines()] if record.exists() else []

    def run_tool(self, *command, code=0, env=None, cwd=None):
        done = subprocess.run([str(word) for word in command], capture_output=True, text=True, env=dict(os.environ, **(env or {})), cwd=cwd, timeout=60)
        if code is not None:
            self.assertEqual(done.returncode, code, done.stderr)
        return done


def archive(members, bsd=False):
    """The bytes of an archive with MEMBERS, {name: bytes}, with the long names of GNU or of BSD"""
    def member(name, size):
        return (name.ljust(16) + '0'.ljust(12) + '0'.ljust(6) + '0'.ljust(6) + '644'.ljust(8) + str(size).ljust(10)).encode() + b'`\n'
    out, names = b'!<arch>\n', b''
    if not bsd:
        names = b''.join(name.encode() + b'/\n' for name in members if len(name) > 15)
        if names:
            out += member('//', len(names)) + names + b'\n' * (len(names) & 1)
    for name, body in members.items():
        if bsd:
            body, head = name.encode() + body, '#1/%d' % len(name)
        else:
            head = '/%d' % names.index(name.encode() + b'/\n') if len(name) > 15 else name + '/'
        out += member(head, len(body)) + body + b'\n' * (len(body) & 1)
    return out


def macho(kind=1, commands=b'', count=0, processor=0x100000c, rest=b''):
    """A 64-bit Mach-O file: KIND 1 is an object, 2 a program, 6 a library"""
    return struct.pack('<IiiIIIII', 0xfeedfacf, processor, 0, kind, count, len(commands), 0, 0) + commands + rest


def universal(*slices):
    """A universal file with SLICES, each at a place that a page of memory can begin at"""
    head, places, at = struct.pack('>II', 0xcafebabe, len(slices)), [], 0x4000
    for one in slices:
        places.append(at)
        at = (at + len(one) + 0x3fff) & ~0x3fff
    for place, one in zip(places, slices):
        head += struct.pack('>iiIII', 0x100000c, 0, place, len(one), 14)
    data = head
    for place, one in zip(places, slices):
        data = data.ljust(place, b'\0') + one
    return data
