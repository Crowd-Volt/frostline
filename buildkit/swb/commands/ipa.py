"""flb ipa PATH: build the app for a real iPhone and put it into an .ipa. The last line is the path of the file. flb ipa --check FILE: read a finished one as an iPhone and Apple would.

What comes out is signed ad hoc, for nobody: an iPhone takes it only after somebody signed it with a certificate of Apple's and a profile. The signatures of the app and of
its extensions hold what the project's entitlements claim, so a machine that runs an iPhone's software can say which right is missing. Nothing here asks Apple anything."""
import json
import plistlib
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import flb
from listen import Fail, run, say

SDK = flb.KIT / 'sdk/iphone/SDK'
WITHOUT = ('the kit %s has no SDK of an iPhone. setup.sh takes it, and makes only what is missing: `toolchain/setup.sh --iphone-sdk PATH/iPhoneOS.sdk`, or with '
           '`--from-xip Xcode.xip --iphone` (buildkit/docs/iphone.md)')


class Iphone(flb.Project):
    """A project whose app is built for an iPhone. It has a folder of its own beside the one for the simulator."""
    sdk, end = 'iphoneos', ''

    def __init__(self, path, options):
        options.config = options.config or archived(path, options.scheme) or 'Release'
        super().__init__(path, options)
        if self.kind == 'flutter':
            raise Fail("a Flutter app for a real iPhone cannot be made here: Flutter's compiler for it runs on a Mac alone. `flb build` makes the one for the simulator")
        self.work = self.work.with_name(self.work.name + '-iphone')
        self.derived, self.archive = self.derived if vars(options).get('data') else self.work / 'xcode/dd', None
        if vars(options).get('words') is None and self.kind not in ('package', 'swift'):               # not for a line of xcodebuild, which says itself what it makes
            self.archive = self.work / 'App.xcarchive'
            self.words = ['--for', 'Archiving', '--archive', self.archive]

    def build(self):
        if self.kind not in ('package', 'swift') and flb.ours('kotlin.phases').Part(self.root, self.options.target, self.base):
            raise Fail('the Kotlin of this app is made for the simulator alone here, so there is no app for a real iPhone. `flb build` makes the one for the simulator')
        return super().build()

    def product(self, work, name):
        """The app as Xcode would archive it, without the symbols that lie beside it then"""
        if not self.archive:
            return super().product(work, name)
        app = self.archive / 'Products/Applications' / json.loads((work / 'product.json').read_text())['name']
        if app.suffix != '.app' or not app.is_dir():
            raise Fail('%s was built, but it is no app that is installed. An app needs SKIP_INSTALL = NO, and INSTALL_PATH = /Applications' % name)
        return app

    def environment(self, info=None):
        return dict(super().environment(info), BKIT_SDK=str(SDK.resolve()))

    # -------------------------------------------------- a package or a folder of .swift files
    def info(self, name):
        build = plistlib.loads((SDK / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())['ProductBuildVersion']
        ours = {'CFBundleSupportedPlatforms': ['iPhoneOS'], 'DTPlatformName': 'iphoneos', 'DTPlatformVersion': version(), 'DTPlatformBuild': build, 'DTSDKName': 'iphoneos' + version(), 'DTSDKBuild': build,
                'DTCompiler': 'com.apple.compilers.llvm.clang.1_0', **dict(zip(('DTXcode', 'DTXcodeBuild'), flb.ours('platforms').xcode(version(), flb.KIT)))}
        info = {**super().info(name), **ours}
        oldest = [one['version'] for one in vars(self).get('described', {}).get('platforms', ()) if one['platformName'] == 'ios']         # what Package.swift says
        if oldest and 'MinimumOSVersion' not in (plistlib.loads((self.root / 'Info.plist').read_bytes()) if (self.root / 'Info.plist').is_file() else {}):
            info['MinimumOSVersion'] = oldest[0]
        return info

    def entitlements(self, info, option='-Xlinker'):
        """An iPhone reads them from the signature, so nothing of them goes into the program (sign)"""
        self.claims = {'application-identifier': 'FAKETEAMID.' + info['CFBundleIdentifier']}
        return []

    def versions(self, info, option='-Xlinker'):
        return [part for word in ('-platform_version', 'ios', info['MinimumOSVersion'], version()) for part in (option, word)]

    def sign(self, app):
        claims = self.work / 'claims.plist'
        claims.write_bytes(plistlib.dumps(self.claims))
        run([flb.KIT / 'swb/bin/codesign', '--force', '--sign', '-', '--entitlements', claims, app], self.work / 'sign.log')
        return app


def version():
    return json.loads((SDK / 'SDKSettings.json').read_text())['Version']


def ready():
    """Raise when the kit cannot build for an iPhone"""
    if not SDK.is_dir():
        raise Fail(WITHOUT % flb.KIT)
    if not (flb.KIT / 'darwin-resource/iphoneos/CxxStdlib.swiftmodule').exists():
        raise Fail('the kit %s has an SDK of an iPhone and not all that is made of it. Its setup was stopped. Run toolchain/setup.sh again; it makes only what is missing' % flb.KIT)


def archived(path, scheme):
    """The configuration that the SCHEME archives with, None without one"""
    if not scheme:
        return None
    schemes, folder = flb.ours('schemes'), flb.kind_of(Path(path).resolve())[1]
    return schemes.configured(folder, scheme, 'archive')


def pack(app, out, more=()):
    """Write the .ipa OUT: a zip archive with APP in its folder Payload, and beside that the folders MORE. The same app gives the same file."""
    part = out.with_name(out.name + '.part')
    rows = [(one, start + one.relative_to(top.parent).as_posix()) for top, start in [(app, 'Payload/'), *((folder, '') for folder in more)] for one in sorted([top, *top.rglob('*')])]
    with zipfile.ZipFile(part, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as made:
        for one, name in rows:
            mode = one.lstat().st_mode
            entry = zipfile.ZipInfo(name + '/' * (one.is_dir() and not one.is_symlink()), (1980, 1, 1, 0, 0, 0))
            entry.external_attr, entry.create_system = mode << 16, 3
            if one.is_symlink():
                made.writestr(entry, str(one.readlink()))
            elif one.is_dir():
                made.writestr(entry, b'')
            else:
                entry.compress_type = zipfile.ZIP_DEFLATED
                made.writestr(entry, one.read_bytes())
    part.replace(out)
    return out


def look(path):
    storecheck = flb.ours('storecheck')
    try:
        return storecheck.Look(path, flb.KIT / 'bin/accord')
    except storecheck.Unusable as error:
        raise Fail(str(error))


def check(path):
    """Say what an iPhone and Apple's upload would refuse in the finished file PATH. Returns 1 when there is something"""
    seen = look(path)
    say('looked at %s%s' % (Path(path).name, seen.what and ': ' + seen.what))
    for title, those in (('a real iPhone refuses', seen.phone), ("Apple's upload is known to refuse", seen.store), ('worth knowing, and no mistake', seen.notes),
                         ('not looked at, because the file does not tell', seen.unseen)):
        if those:
            say('%s:' % title)
            for one in those:
                say('  - ' + one)
    say("%d for an iPhone, %d for the upload. This is not Apple's word: nothing was sent anywhere, and Apple looks at more than this%s"
        % (len(seen.phone), len(seen.store), '' if seen.phone or seen.store else '. No mistake that is known here was found'))
    return int(bool(seen.phone or seen.store))


def command(options):
    if options.check and Path(options.path).suffix in ('.ipa', '.xcarchive', '.app'):
        if options.out:
            raise Fail('--out is for a build. `flb ipa --check FILE` writes nothing')
        return check(options.path)
    began = time.monotonic()
    ready()
    project, app, _ = flb.build(options, Iphone)
    programs = flb.ours('programs')
    out = Path(options.out).resolve() if options.out else project.work / (app.stem + '.ipa')
    if out.suffix != '.ipa' or out.is_dir():
        out = out / (app.stem + '.ipa')
    out.parent.mkdir(parents=True, exist_ok=True)
    pack(app, out)
    seen = None if options.check else look(out)
    for text in seen.phone if seen else ():
        say('warning: ' + text)
    if seen and seen.store:
        say("Apple's upload is known to refuse %d thing%s in it, which does not matter for a phone of your own: `flb ipa --check %s` names them" % (len(seen.store), 's' * (len(seen.store) > 1), out))
    for one, claims in programs.claims(app):
        say('%s claims: %s' % (one, ', '.join(claims) or 'nothing'))
    if project.archive:
        say('the names for its crash reports (.dSYM): %s' % (project.archive / 'dSYMs'))
    say('built for a real iPhone in %.1f s, %.2f MB. It is signed for nobody: an iPhone takes it only when it is signed again with a certificate and a profile of yours'
        % (time.monotonic() - began, out.stat().st_size / 1e6))
    print(out)
    return check(out) if options.check else 0


def add(commands):
    one = flb.project_words(commands.add_parser('ipa', help='build the app for a real iPhone; the last line is the path of the .ipa'))
    one.add_argument('--out', metavar='PATH', help='where it goes: a name that ends in .ipa, or a folder (the cache)')
    one.add_argument('--check', action='store_true', help='read the .ipa as an iPhone and Apple would, and name each mistake; with a finished .ipa, .xcarchive or .app as PATH nothing is built')
    one.set_defaults(call=command)
