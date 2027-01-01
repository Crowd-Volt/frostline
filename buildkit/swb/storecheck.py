"""Read a finished .ipa, .xcarchive or .app as an iPhone and Apple's upload would, and say in sentences what is wrong with it. Nothing is changed, and nothing is sent anywhere.

Three lists come out: what a real iPhone refuses, what Apple's upload is known to refuse, and what is worth knowing and no mistake. A number like ITMS-90717 is the one that Apple's
letters about such builds carry, as developers have reported them. An empty list is no yes of Apple's: UNSEEN says what nobody can read from a file."""
import re
import stat
import struct
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath

import archive
import catalogs
import programs
import seals

SDK, OLDEST = 26, 13                                                    # Apple's page, read on 2026-12-31: the SDK since 2026-04-28, the first iOS of an app since 2026-09-09
LARGEST = 4 * 10 ** 9                                                   # bytes of an app, unpacked
BESIDE = {'Payload', 'SwiftSupport', 'Symbols', 'WatchKitSupport', 'WatchKitSupport2', 'MessagesApplicationSupport', 'MessagesApplicationExtensionSupport', 'BCSymbolMaps', 'META-INF',
          'iTunesMetadata.plist', 'iTunesArtwork'}                      # what an .ipa may hold at its top
XCODE = 'DTCompiler', 'DTPlatformBuild', 'DTPlatformName', 'DTPlatformVersion', 'DTSDKBuild', 'DTSDKName', 'DTXcode', 'DTXcodeBuild'
TURN, TURNS = 'UIInterfaceOrientation', ('Portrait', 'PortraitUpsideDown', 'LandscapeLeft', 'LandscapeRight')
INTENTS = {'_$s10AppIntents0A6IntentMp', '_$s10AppIntents0A6EntityMp', '_$s10AppIntents0A4EnumMp', '_$s10AppIntents11EntityQueryMp'}
UNSEEN = ('whether Apple knows the identifier, gave the rights and trusts the certificate', 'calls that Apple keeps for itself', 'what the app does when it runs',
          "its page in the store and approval by Apple's team")

BOTH = {'_getattrlist', '_getattrlistbulk', '_fgetattrlist', '_getattrlistat'}                          # tell the times of a file and the room on a disk
REASONS = {                                                             # Apple's list of calls that need a reason: the group, its reasons, what a program takes from the system for it
    'FileTimestamp': (('DDA9.1', 'C617.1', '3B52.1', '0A2A.1'), {'_stat', '_fstat', '_fstatat', '_lstat', '_NSFileCreationDate', '_NSFileModificationDate', '_NSURLCreationDateKey',
                                                                 '_NSURLContentModificationDateKey'}),
    'SystemBootTime': (('35F9.1', '8FFB.1', '3D61.1'), {'_mach_absolute_time'}),
    'DiskSpace': (('85F4.1', 'E174.1', '7D9E.1', 'B728.1'), {'_statfs', '_statvfs', '_fstatfs', '_fstatvfs', '_NSFileSystemFreeSize', '_NSFileSystemSize', '_NSURLVolumeAvailableCapacityKey',
                                                             '_NSURLVolumeAvailableCapacityForImportantUsageKey', '_NSURLVolumeAvailableCapacityForOpportunisticUsageKey',
                                                             '_NSURLVolumeTotalCapacityKey'}),
    'ActiveKeyboards': (('3EC4.1', '54BD.1'), set()),
    'UserDefaults': (('CA92.1', '1C8F.1', 'C56D.1', 'AC6B.1'), {'_OBJC_CLASS_$_NSUserDefaults'}),
}
MESSAGES = {'SystemBootTime': (b'systemUptime', '_OBJC_CLASS_$_NSProcessInfo'), 'ActiveKeyboards': (b'activeInputModes', '_OBJC_CLASS_$_UITextInputMode')}       # calls by name, with their class
GROUP = 'NSPrivacyAccessedAPICategory'


class Unusable(Exception):
    """The file cannot be looked at"""


def order(version):
    """A version as numbers that can be compared"""
    return tuple(int(part) if part.isdigit() else 0 for part in (str(version or '0').split('.') + ['0', '0'])[:3])


def yes(value):
    return value is True or str(value).upper() in ('YES', 'TRUE', '1')


class Look:
    def __init__(self, path, reader=None):
        self.path, self.reader = Path(path), reader                     # READER: the program of the kit that takes the pictures out of an Assets.car
        self.phone, self.store, self.notes, self.unseen, self.what = [], [], [], list(UNSEEN), ''
        self.signed, self.identifiers = False, []
        with tempfile.TemporaryDirectory(prefix='flb-check-') as room:
            self.room, self.top = Path(room), None
            app = self.app()
            if app:
                self.bundle(app)

    def refuse(self, text, number=None, phone=False):
        """TEXT is a mistake that Apple's upload names NUMBER. PHONE: a real iPhone refuses it as well"""
        said, where = text + (' (ITMS-%d)' % number if number else ''), self.phone if phone else self.store
        if said not in where:
            where.append(said)

    # -------------------------------------------------- the container
    def app(self):
        """The folder of the app in the file, None when there is no use in going on"""
        if self.path.is_dir() and self.path.suffix == '.xcarchive':
            try:
                return archive.app_of(self.path)[0]
            except archive.NoArchive as error:
                raise Unusable(str(error))
        if self.path.is_dir() and self.path.suffix == '.app':
            return self.path.resolve()
        if not self.path.is_file() or not zipfile.is_zipfile(self.path):
            raise Unusable('%s is no .ipa, no .xcarchive and no .app' % self.path if self.path.exists() else "'%s' does not exist" % self.path)
        with zipfile.ZipFile(self.path) as packed:
            return self.unpacked(packed)

    def unpacked(self, packed):
        entries = packed.infolist()
        names = [one.filename for one in entries]
        odd = [name for name in names if name.startswith('/') or '..' in PurePosixPath(name).parts or '\\' in name or '\0' in name]
        if odd or len(set(names)) != len(names):
            self.refuse('it holds a file with the name %s, which does not stay in the folder it is unpacked into' % odd[0] if odd else 'it holds two files of one name', phone=True)
            return None
        if sum(one.file_size for one in entries) > LARGEST:
            self.refuse('it is larger than %d GB when it is unpacked' % (LARGEST // 10 ** 9))
            return None
        litter = [name for name in names if '__MACOSX' in name.split('/') or name.rstrip('/').endswith('.DS_Store')]
        beside = sorted({name.split('/')[0] for name in names} - BESIDE - {'__MACOSX'})
        if litter:
            self.refuse('it holds what the Finder of a Mac leaves behind: %s' % seals.named(litter))
        if beside:
            self.refuse('it holds %s beside Payload' % seals.named(beside))
        apps = sorted({name.split('/')[1] for name in names if name.startswith('Payload/') and name.count('/') > 1 and name.split('/')[1].endswith('.app')})
        if len(apps) != 1:
            self.refuse('it has to hold one app in the folder Payload, and holds %s' % (', '.join(apps) or 'none'), phone=True)
            return None
        links = {}
        for one in entries:
            if stat.S_ISLNK(one.external_attr >> 16):
                links[one.filename] = packed.read(one).decode(errors='replace')
        for name, target in links.items():
            deep = 0                                                    # how far below the app the link points, step by step
            for part in [*PurePosixPath(name).parent.parts[2:], *PurePosixPath(target).parts]:
                deep += -1 if part == '..' else part != '.'
                if deep < 0 or target.startswith('/'):
                    self.refuse('the link %s leads out of the app, to %s' % (name, target), phone=True)
                    return None
        if any(str(parent) in links for name in names for parent in PurePosixPath(name).parents):
            self.refuse('it holds a file below a link', phone=True)
            return None
        for one in entries:
            place = self.room / one.filename
            if one.is_dir():
                place.mkdir(parents=True, exist_ok=True)
            elif one.filename not in links:
                place.parent.mkdir(parents=True, exist_ok=True)
                with packed.open(one) as source, open(place, 'wb') as out:
                    while data := source.read(1 << 20):
                        out.write(data)
        for name, target in links.items():
            (self.room / name).parent.mkdir(parents=True, exist_ok=True)
            (self.room / name).symlink_to(target)
        self.top = self.room
        return self.room / 'Payload' / apps[0]

    # -------------------------------------------------- the app
    def step(self, name, look, *those):
        """What LOOK returns. Values of a kind that nobody expects are a mistake of the file NAME and no end of the check"""
        try:
            return look(*those)
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, struct.error) as error:
            self.refuse('%s holds something that cannot be read: %s' % (name, error), phone=True)
            return True

    def bundle(self, app):
        about = programs.info(app)
        if not about:
            return self.refuse('%s has no Info.plist that can be read' % app.name, phone=True)
        self.what = '%s, %s %s (%s)' % (app.name, *(about.get(key, '?') for key in ('CFBundleIdentifier', 'CFBundleShortVersionString', 'CFBundleVersion')))
        if not self.step(app.name, self.code, app, about):
            wrong = self.step(app.name, programs.wrong, app)
            self.phone += [one for one in wrong if one not in self.phone] if isinstance(wrong, list) else []
        inside = programs.bundles(app)[1:]
        self.identifiers = [str(programs.info(one).get('CFBundleIdentifier')) for one in [app, *inside]]
        for one in [app, *inside, *sorted(app.glob('Frameworks/*.framework'))]:
            if one != app and not programs.info(one):
                self.refuse('%s has no Info.plist that can be read' % one.relative_to(app), phone=True)
                continue
            self.step(one.name, self.says, app, one, about)
        self.step(app.name, self.screens, app, about)
        self.step(app.name, self.icon, app, about)
        for one in [app, *inside]:
            for said in catalogs.wrong((one / 'Assets.car').read_bytes()) if (one / 'Assets.car').is_file() else ():
                self.refuse('%s/Assets.car: %s' % (one.name, said))
        for one in inside:
            self.step(one.name, self.extension, app, one, about)
        if 'ITSAppUsesNonExemptEncryption' not in about:
            self.notes.append('its Info.plist does not say whether the app encrypts (ITSAppUsesNonExemptEncryption), so somebody has to answer that at Apple for each build')
        if 'BuildMachineOSBuild' not in about:
            self.notes.append('its Info.plist does not name the Mac that built it (BuildMachineOSBuild), as no Mac did. What Apple says to that is not known here')
        for folder in 'Watch', 'AppClips':
            if (app / folder).is_dir():
                self.unseen.insert(0, 'the app in the folder %s' % folder)

    def code(self, app, about):
        """The programs and libraries: where they lie, for what they are built, their reasons and their signatures. Returns whether one is broken"""
        main, broken, whole = str(about.get('CFBundleExecutable') or ''), False, None
        if not main or not (app / main).is_file() or (app / main).is_symlink():
            self.refuse('its program, %s, is not in it' % (main or 'which Info.plist has to name in CFBundleExecutable'), phone=True)
        own = {app / main: app}                                         # {the program of a bundle: the bundle}
        for one in [*programs.bundles(app)[1:], *app.glob('Frameworks/*.framework')]:
            own[one / str(programs.info(one).get('CFBundleExecutable') or one.stem)] = one
        privacy, unsigned, swift = Privacy(self, app), [], []
        for one in sorted(app.rglob('*')):
            name = one.relative_to(app).as_posix()
            if not one.is_file() or one.is_symlink() or name.startswith(('Watch/', 'AppClips/')):
                continue
            with open(one, 'rb') as file:
                head = file.read(8)
                if head[:4] not in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf', b'\x7fELF') and head != b'!<arch>\n':
                    if one in own:
                        self.refuse('%s is no program for an iPhone' % name, phone=True)
                    continue
                data = head + file.read()
            if head[:4] == b'\x7fELF' or head == b'!<arch>\n':
                self.refuse('%s is %s; an app holds none' % (name, 'a program for Linux' if head[:4] == b'\x7fELF' else 'a static library, which belongs into the program and not beside it'), 90171)
                continue
            try:
                there = programs.slices(data)
                if not there:                                           # a file of Java begins with the same four bytes
                    continue
                others = sorted({programs.PROCESSORS.get(kind, hex(kind)) for kind, _, _ in there if kind != programs.ARM64})
                mine = [(part, programs.Image(part)) for kind, _, part in there if kind == programs.ARM64]
                if others and mine:
                    self.refuse('%s is built for %s too; an app for an iPhone holds arm64 alone' % (name, ', '.join(others)), 90087)
                for part, image in mine[:1]:
                    whole = image if one == app / main else whole
                    self.one(app, one, name, own.get(one), image)
                    if 'libswift' not in one.name:
                        privacy.program(own.get(one, app), name, part)
                    (swift if one.parent == app / 'Frameworks' and one.name.startswith('libswift') else []).append(name)
                for part, image in mine:
                    if not image.signature:
                        unsigned.append(name)
                        continue
                    for said in seals.sums(own.get(one), one, part, image):
                        self.refuse('%s: %s' % (name, said), phone=True)
                    if one in own and seals.signed(image):
                        self.certified(app, own[one], image)
                if one in own and mine and mine[0][1].signature:
                    for said in seals.resources(own[one], one):
                        self.refuse('%s: %s' % (own[one].name, said), phone=True)
            except (ValueError, TypeError, AttributeError, KeyError, IndexError, struct.error) as error:
                broken = True
                self.refuse('%s is broken: %s' % (name, error), phone=True)
        privacy.manifests()
        if swift and self.top and not (self.top / 'SwiftSupport').is_dir():
            self.refuse("it holds Swift's own libraries (%s) and no folder SwiftSupport beside Payload" % seals.named(swift), 90426)
        self.signed = bool(whole and whole.signature and seals.signed(whole))
        if self.signed:
            if unsigned:
                self.refuse('not signed: %s' % seals.named(unsigned), phone=True)
        elif whole:
            self.unseen.insert(0, 'the certificate and the profile: it is signed for nobody, so no iPhone takes it yet. It needs a certificate of Apple\'s and a profile for each of its bundles')
        return broken

    def one(self, app, path, name, bundle, image):
        """One program or library at PATH, that of BUNDLE, None when it belongs to none"""
        library = bundle is not None and bundle.suffix == '.framework'
        if bundle is None and not (path.parent == app / 'Frameworks' and path.name.startswith('libswift')):
            inner = any(part.endswith('.appex') for part in PurePosixPath(name).parts) and '/Frameworks/' in name
            self.refuse('%s lies inside an extension; libraries belong into the folder Frameworks of the app' % name if inner else
                        '%s is a program in a place where an app has none; a library has to be a .framework in the folder Frameworks' % name, 90206 if inner else 90171)
        if bundle is not None and image.kind != (programs.SHARED if library else programs.PROGRAM):
            self.refuse('%s is %s' % (name, 'a static library, which belongs into the program and not beside it' if image.kind == programs.OBJECT else 'of the wrong kind (%d)' % image.kind), 90171)
        if bundle is not None and not library:
            if not image.moves:
                self.refuse('%s runs at one address only (it is linked without -pie)' % name)
            if order(image.sdk) < (SDK,):
                self.refuse('%s is built with the SDK of iOS %s; Apple takes %d or later since April 2026' % (name, image.sdk or '?', SDK), 90725)
        if image.bitcode:
            self.refuse('%s holds bitcode, which Apple does not take any more' % name, 90482)
        if not image.encryptable and image.kind in (programs.PROGRAM, programs.SHARED) and image.system == programs.IPHONE:
            self.refuse('%s has no place for the encryption of the App Store (LC_ENCRYPTION_INFO_64), which a linker for iPhones writes' % name, 90125)
        said = programs.info(bundle).get('MinimumOSVersion') if bundle else None
        if said and image.oldest and order(image.oldest) > order(said):
            self.refuse('%s needs iOS %s, and its Info.plist promises %s (MinimumOSVersion)' % (name, image.oldest.removesuffix('.0'), said), 90208, phone=True)

    def certified(self, app, bundle, image):
        """The program of BUNDLE is signed with a certificate"""
        if bundle.suffix == '.framework':
            return
        if (image.claims or {}).get('get-task-allow'):
            self.refuse('%s is signed for a debugger (get-task-allow), as for a phone of your own' % bundle.name)
        beside = bundle / 'embedded.mobileprovision'
        profile = seals.profile(beside) if beside.is_file() else None
        if profile is None:
            return self.refuse('%s has %s' % (bundle.name, 'a profile that cannot be read' if beside.is_file() else 'no profile (embedded.mobileprovision)'), phone=True)
        for said in seals.against(profile, str(programs.info(bundle).get('CFBundleIdentifier')), image):
            self.refuse('%s: %s' % (bundle.name, said), phone=True)
        if profile.get('ProvisionedDevices') or profile.get('ProvisionsAllDevices'):
            self.refuse('the profile of %s is for %s; the store needs one of its own' % (bundle.name, 'the phones of one company' if profile.get('ProvisionsAllDevices')
                                                                                    else '%d phones of your own' % len(profile['ProvisionedDevices'])))

    # -------------------------------------------------- what the Info.plists say
    def says(self, app, bundle, main):
        about, name = programs.info(bundle), bundle.name
        identifier, wanted = str(about.get('CFBundleIdentifier') or ''), {'.app': 'APPL', '.appex': 'XPC!'}.get(bundle.suffix, 'FMWK')
        if not re.fullmatch(r'[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*', identifier):
            self.refuse('the identifier of %s is %r; it may have letters, digits, hyphens and points' % (name, identifier), 90049)
        for key, number in ('CFBundleShortVersionString', 90060), ('CFBundleVersion', 90058):
            if not re.fullmatch(r'\d+(\.\d+){0,2}', str(about.get(key, ''))) or len(str(about[key])) > 18:
                self.refuse('%s of %s is %r; it has to be one, two or three numbers with points between them' % (key, name, about.get(key)), number)
        left = sorted(places(about))
        if left:
            self.refuse('the Info.plist of %s has a word that no build filled in: %s' % (name, seals.named(left)))
        if about.get('CFBundlePackageType') != wanted:
            self.refuse('CFBundlePackageType of %s is %r and not %s' % (name, about.get('CFBundlePackageType'), wanted))
        if about.get('CFBundleSupportedPlatforms') not in (['iPhoneOS'], None if bundle.suffix == '.framework' else ['iPhoneOS']):
            self.refuse('CFBundleSupportedPlatforms of %s is %r and not iPhoneOS' % (name, about.get('CFBundleSupportedPlatforms')), phone=True)
        first = about.get('MinimumOSVersion')
        if not first:
            self.refuse('the Info.plist of %s has no MinimumOSVersion' % name, 90360 if bundle.suffix == '.framework' else 90530)
        elif bundle.suffix != '.framework' and order(first) < (OLDEST,):
            self.refuse('%s is for iOS %s and later; Apple takes apps for iOS %d and later since September 2026' % (name, first, OLDEST))
        if bundle.suffix != '.framework':
            missing = [key for key in XCODE if key not in about]
            if missing:
                self.refuse('the Info.plist of %s lacks %s, which a build writes into it' % (name, ', '.join(missing)), 90507)
            if (INTENTS & self.names.get(bundle, set())) and not all((bundle / 'Metadata.appintents' / one).is_file() for one in ('extract.actionsdata', 'version.json')):
                self.notes.append('%s has App Intents and no description of them (Metadata.appintents), so Siri and Shortcuts do not find them' % name)

    def extension(self, app, bundle, main):
        about, name = programs.info(bundle), bundle.name
        if not about:
            return
        prefix, more = str(main.get('CFBundleIdentifier')) + '.', about.get('NSExtension') if isinstance(about.get('NSExtension'), dict) else {}
        if not str(about.get('CFBundleIdentifier')).startswith(prefix):
            self.refuse('the identifier of %s, %s, does not begin with that of the app, %s' % (name, about.get('CFBundleIdentifier'), prefix), phone=True)
        if not more and 'EXAppExtensionAttributes' not in about:
            self.refuse('the Info.plist of %s does not say what it extends (NSExtension)' % name, phone=True)
        for key in 'CFBundleShortVersionString', 'CFBundleVersion':
            if about.get(key) != main.get(key):
                self.notes.append('%s of %s is %s and that of the app %s; Apple warns about it (ITMS-90473)' % (key, name, about.get(key), main.get(key)))
        if 'arm64' not in (about.get('UIRequiredDeviceCapabilities') or ()):
            self.refuse('UIRequiredDeviceCapabilities of %s does not name arm64' % name, 90502)
        board, script = more.get('NSExtensionMainStoryboard'), (more.get('NSExtensionAttributes') or {}).get('NSExtensionJavaScriptPreprocessingFile')
        if board and not screen(bundle, board):
            self.refuse('%s names the storyboard %s (NSExtensionMainStoryboard), which is not in it' % (name, board), 90357, phone=True)
        if script and not (bundle / (script + '.js')).is_file():
            self.refuse('%s names the script %s.js, which is not in it' % (name, script), 90362)

    def screens(self, app, about):
        families = about.get('UIDeviceFamily') if isinstance(about.get('UIDeviceFamily'), list) else []
        if not families or set(families) - {1, 2}:
            self.refuse('UIDeviceFamily is %s; 1 stands for an iPhone and 2 for an iPad' % (families or 'missing'), 90100)
        for key in sorted(about):
            if key.split('~')[0] in ('UIMainStoryboardFile', 'UILaunchStoryboardName') and not screen(app, str(about[key])):
                self.refuse('Info.plist names the storyboard %s (%s), which is not in the app' % (about[key], key), 90029, phone=key.startswith('UIMain'))
        for scenes in ((about.get('UIApplicationSceneManifest') or {}).get('UISceneConfigurations') or {}).values():
            for name in sorted({str(one['UISceneStoryboardFile']) for one in scenes if isinstance(one, dict) and one.get('UISceneStoryboardFile')}):
                if not screen(app, name):
                    self.refuse('Info.plist names the storyboard %s (UISceneStoryboardFile), which is not in the app' % name, phone=True)
        if not {'UILaunchScreen', 'UILaunchScreens', 'UILaunchStoryboardName'} & set(about):
            self.refuse('Info.plist has no launch screen (UILaunchScreen or UILaunchStoryboardName)', 90475 if 2 in families else None)
        turns = about.get('UISupportedInterfaceOrientations~ipad', about.get('UISupportedInterfaceOrientations')) or []
        lacks = [one for one in TURNS if TURN + one not in turns]
        if 2 in families and not yes(about.get('UIRequiresFullScreen')) and lacks:
            self.refuse('the app is for an iPad too, and UISupportedInterfaceOrientations~ipad lacks %s. All four have to be there, or UIRequiresFullScreen'
                        % ', '.join(lacks), 90474)

    def icon(self, app, about):
        said = (about.get('CFBundleIcons') or {}).get('CFBundlePrimaryIcon') or {}
        said = said if isinstance(said, dict) else {}
        name, there = said.get('CFBundleIconName') or about.get('CFBundleIconName'), [one.name for one in app.iterdir()]
        for one in said.get('CFBundleIconFiles') or ():
            if not any(file.startswith(one) and file.endswith('.png') for file in there):
                self.refuse('Info.plist names the icon %s, and no such file is in the app' % one)
        if not name:
            return self.refuse('the app has no icon: Info.plist names none from an asset catalog (CFBundleIconName)', 90713)
        data = (app / 'Assets.car').read_bytes() if 'Assets.car' in there else b''
        found = catalogs.facet(data, name)
        if (1024, 1024) not in {(width, height) for _, width, height, _ in found}:
            return self.refuse('the icon %s of 1024 times 1024 points is not in the app\'s Assets.car' % name, 90704)
        small = {width for _, width, _, _ in found} & {120, 152, 167, 180}
        if small and 120 not in small:
            self.refuse('the icon %s lacks the size of 120 times 120 points' % name, 90022)
        files = [file for file, width, height, usual in found if usual and (width, height) == (1024, 1024)]
        seen = self.see_through(app / 'Assets.car', files)
        if seen is None:
            self.unseen.insert(0, 'whether the icon lets something show through')
        elif seen:
            self.refuse('the icon %s lets something show through; the one of 1024 points has to be opaque' % name, 90717)

    def see_through(self, catalog, files):
        """Whether one of the pictures FILES of 1024 points has a transparent spot. None when that cannot be told."""
        if not self.reader or not Path(self.reader).is_file():
            return None
        out = self.room / 'pictures'
        try:
            subprocess.run([self.reader, 'extract', str(catalog), str(out)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True)
        except (OSError, subprocess.SubprocessError):
            return None
        seen = None
        for one in sorted(out.glob('*.png')):
            if any(one.name.startswith(file.replace('/', '_') + '.') for file in files) and '.Appearance' not in one.name:
                try:
                    clear = transparent(one.read_bytes())
                except (ValueError, struct.error, zlib.error):
                    continue
                seen = seen if clear is None else bool(seen or clear)
        return seen


class Privacy:
    """The reasons that Apple wants for five groups of calls, in the PrivacyInfo.xcprivacy of the bundle whose program makes the call"""

    def __init__(self, look, app):
        self.look, self.app, look.names = look, app, {}

    def program(self, bundle, name, data):
        names = programs.taken(data)
        self.look.names.setdefault(bundle, set()).update(names)
        calls = {group: sorted(names & those) for group, (_, those) in REASONS.items() if names & those}
        for group, (message, kind) in MESSAGES.items():
            if kind in names and b'\0' + message + b'\0' in data:
                calls.setdefault(group, []).append(message.decode())
        own = self.given(bundle / 'PrivacyInfo.xcprivacy')
        near = set().union(*(self.given(one) for one in ([] if bundle.suffix == '.framework' else [self.app / 'PrivacyInfo.xcprivacy', *bundle.glob('*.bundle/PrivacyInfo.xcprivacy')])))
        if names & BOTH and not {'FileTimestamp', 'DiskSpace'} & (own | near | set(calls)):
            calls['FileTimestamp'] = sorted(names & BOTH)
        for group, those in calls.items():
            those = ', '.join(one.removeprefix('_OBJC_CLASS_$_').lstrip('_') for one in those[:3])
            if group in near and group not in own:
                self.look.notes.append('%s uses %s; the reason for it stands in a PrivacyInfo.xcprivacy beside it and not in that of %s itself' % (name, those, bundle.name))
            elif group not in own:
                self.look.refuse('%s uses %s, and %s has no PrivacyInfo.xcprivacy that gives a reason for it (%s%s)' % (name, those, bundle.name, GROUP, group), 91053)
        if '_kSecAttrAccessGroup' in names and bundle.suffix != '.framework':
            image = next((image for _, _, image in programs.programs_of(self.app / name)), None)
            if image and not {'keychain-access-groups', 'com.apple.security.application-groups'} & set(image.claims or {}):
                self.look.notes.append('%s can ask for a shared group of the keychain (kSecAttrAccessGroup) and its entitlements claim none (keychain-access-groups); '
                                       'an iPhone answers with the error -34018 when it does' % name)

    def given(self, path):
        """The groups for which the manifest at PATH gives a reason"""
        rows = (programs.plist(path.read_bytes()) or {}).get('NSPrivacyAccessedAPITypes') if path.is_file() else ()
        return {str(one.get('NSPrivacyAccessedAPIType')).removeprefix(GROUP) for one in rows or () if isinstance(one, dict) and one.get('NSPrivacyAccessedAPITypeReasons')}

    def manifests(self):
        for path in sorted(self.app.rglob('PrivacyInfo.xcprivacy')):
            name, about = path.relative_to(self.app), programs.plist(path.read_bytes())
            if about is None:
                self.look.refuse('%s cannot be read as a property list' % name, 91056)
                continue
            for one in about.get('NSPrivacyAccessedAPITypes') or ():
                group, reasons = (str(one.get('NSPrivacyAccessedAPIType')), one.get('NSPrivacyAccessedAPITypeReasons') or ()) if isinstance(one, dict) else (str(one), ())
                known = REASONS.get(group.removeprefix(GROUP)) if group.startswith(GROUP) else None
                if not known:
                    self.look.refuse('%s names %s, which is no group of Apple\'s list' % (name, group), 91054)
                elif not reasons or set(map(str, reasons)) - set(known[0]):
                    self.look.refuse('%s gives the reason %s for %s; Apple knows %s' % (name, ', '.join(sorted(set(map(str, reasons)) - set(known[0]))) or 'none', group, ', '.join(known[0])), 91055)


def places(value, where=''):
    """The words of a plist in which a $(NAME) is left, with the place"""
    if isinstance(value, dict):
        return [one for key, each in value.items() for one in [*places(each, str(key)), *(['$(' + key.partition('$(')[2]] if '$(' in str(key) else [])]]
    if isinstance(value, list):
        return [one for each in value for one in places(each, where)]
    return ['%s = %s' % (where, value)] if isinstance(value, str) and re.search(r'\$\([A-Za-z_][\w:.]*\)|\$\{[A-Za-z_][\w:.]*\}', value) else []


def screen(bundle, name):
    """Whether the compiled storyboard or nib NAME lies in BUNDLE"""
    name = name.removesuffix('.storyboard')
    return any((bundle / folder / (name + ending + kind)).exists() for folder in ['', *(one.name for one in bundle.glob('*.lproj'))]
               for ending in ('', '~iphone', '~ipad') for kind in ('.storyboardc', '.nib'))


def transparent(data, size=1024):
    """Whether the PNG file DATA, SIZE points wide and high, has a spot that is not opaque. None when it is of another size or form."""
    width, height, depth, colour, _, _, woven = struct.unpack_from('>IIBBBBB', data, 16)
    if (width, height) != (size, size):
        return None
    if data[:4] != b'\x89PNG' or depth != 8 or colour != 6 or woven:
        raise ValueError('a form of PNG that is not read here')
    at, packed = 8, b''
    while at + 8 <= len(data):
        length, kind = struct.unpack_from('>I4s', data, at)
        packed += data[at + 8:at + 8 + length] if kind == b'IDAT' else b''
        at += 12 + length
    rows, above, step = zlib.decompress(packed), bytes(width), 4 * width + 1
    for start in range(0, step * height, step):                         # a filter works on each of the four values of a point alone, so the others are left out
        way, row = rows[start], bytearray(rows[start + 4:start + step:4])
        if way == 1 and row == b'\xff' + bytes(width - 1) or way == 2 and not any(row) or way == 0:
            row = bytearray(above) if way == 2 else row if way == 0 else bytearray(b'\xff' * width)
        else:
            left = corner = 0
            for one, up in enumerate(above):
                if way == 4:
                    near = left + up - corner
                    guess = min((left, up, corner), key=lambda value: abs(near - value))
                    corner = up
                else:
                    guess = (0, left, up, (left + up) // 2)[way]
                left = row[one] = (row[one] + guess) & 255
        if min(row) < 255:
            return True
        above = bytes(row)
    return False
