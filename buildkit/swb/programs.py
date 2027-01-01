"""What the programs in an app say about themselves: for which system and processor they are, what they need, and what their signatures claim. Only reading.

An iPhone refuses an app for some of these things at its installation or at its start, with words that seldom name the file. wrong() says them after the build, with the file."""
import os
import plistlib
import struct
from pathlib import Path

ARM64, ARM64E = 0x100000c, 2
PROCESSORS = {ARM64: 'arm64', 0x1000007: 'x86_64', 7: 'i386', 12: 'armv7', 0x200000c: 'arm64_32'}
IPHONE = 2
SYSTEMS = {1: 'the Mac', 3: 'Apple TV', 4: 'Apple Watch', 6: 'Mac Catalyst', 7: 'the iOS simulator', 8: 'the simulator of Apple TV', 9: 'the simulator of Apple Watch', 11: 'Vision Pro'}
LIBRARY, WEAK, RPATH, SIGNATURE, ENCRYPTION, VERSION, OLD_VERSION, SYMBOLS, UUID, SEGMENT = 0xc, 0x80000018, 0x8000001c, 0x1d, 0x2c, 0x32, 0x25, 0x2, 0x1b, 0x19
OBJECT, PROGRAM, SHARED = 1, 2, 6                                       # kinds of Mach-O files
SPAN = '@rpath/libswiftCompatibilitySpan.dylib'
ASKS = {                                                                # the classes with which an app asks a person for something, what for, and the texts of which one must be there
    'AVCaptureDevice': ('the camera or the microphone', 'NSCameraUsageDescription', 'NSMicrophoneUsageDescription'),
    'AVAudioRecorder': ('the microphone', 'NSMicrophoneUsageDescription'),
    'PHPhotoLibrary': ('the photos', 'NSPhotoLibraryUsageDescription', 'NSPhotoLibraryAddUsageDescription'),
    'CNContactStore': ('the contacts', 'NSContactsUsageDescription'),
    'EKEventStore': ('the calendar or the reminders', 'NSCalendarsFullAccessUsageDescription', 'NSCalendarsWriteOnlyAccessUsageDescription', 'NSRemindersFullAccessUsageDescription',
                     'NSCalendarsUsageDescription', 'NSRemindersUsageDescription'),
    'CLLocationManager': ('the place', 'NSLocationWhenInUseUsageDescription', 'NSLocationAlwaysAndWhenInUseUsageDescription'),
    'CMMotionActivityManager': ('the movement', 'NSMotionUsageDescription'),
    'CMPedometer': ('the steps', 'NSMotionUsageDescription'),
    'CBCentralManager': ('Bluetooth', 'NSBluetoothAlwaysUsageDescription'),
    'SFSpeechRecognizer': ('speech recognition', 'NSSpeechRecognitionUsageDescription'),
    'HKHealthStore': ('Health', 'NSHealthShareUsageDescription', 'NSHealthUpdateUsageDescription'),
}
RIGHTS = {                                                              # calls that an iPhone refuses without a claim in the signature: what the app calls, what that is for, the claim
    'registerForRemoteNotifications': ('push messages', 'aps-environment'),
    'containerURLForSecurityApplicationGroupIdentifier:': ('the folder of an app group', 'com.apple.security.application-groups'),
    '_OBJC_CLASS_$_HKHealthStore': ('Health', 'com.apple.developer.healthkit'),
    '_OBJC_CLASS_$_HMHomeManager': ('the devices of a home', 'com.apple.developer.homekit'),
    '_OBJC_CLASS_$_NFCNDEFReaderSession': ('NFC tags', 'com.apple.developer.nfc.readersession.formats'),
    '_OBJC_CLASS_$_NFCTagReaderSession': ('NFC tags', 'com.apple.developer.nfc.readersession.formats'),
}
BEHIND = 'setAllowsBackgroundLocationUpdates:'                          # iOS ends an app that calls it without the word for it in its Info.plist
WHOLE, BLOB, CLAIMS = 0xfade0cc0, 5, 0xfade7171                         # of a signature: the whole, the place of the entitlements in it, and their mark


def slices(data):
    """[(processor, its variant, the bytes)] of the Mach-O file DATA, one for each processor. Empty for what is none."""
    if data[:4] == b'\xcf\xfa\xed\xfe' and len(data) >= 32:
        kind, variant = struct.unpack_from('<iI', data, 4)
        return [(kind, variant & 0xffffff, data)]
    if data[:4] not in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf') or not 0 < struct.unpack_from('>I', data, 4)[0] < 32:       # a Java class begins with the same four bytes
        return []
    (form, step), found = ('>iIII', 20) if data[3] == 0xbe else ('>iIQQ', 32), []
    for number in range(struct.unpack_from('>I', data, 4)[0]):
        kind, variant, at, size = struct.unpack_from(form, data, 8 + number * step)
        found.append((kind, variant & 0xffffff, data[at:at + size]))
    return found


def text(data, at, end):
    return data[at:end].split(b'\0', 1)[0].decode(errors='replace')


def commands(data):
    """(kind, where it begins in DATA, size) of each load command"""
    at = 32
    for _ in range(struct.unpack_from('<I', data, 16)[0]):
        kind, size = struct.unpack_from('<II', data, at)
        if size < 8 or at + size > len(data):
            raise ValueError('a broken load command')
        yield kind, at, size
        at += size


def taken(data):
    """The names that the program DATA takes from libraries and from the system"""
    for kind, at, _ in commands(data):
        if kind == SYMBOLS:
            table, count, names, size = struct.unpack_from('<IIII', data, at + 8)
            rows = struct.iter_unpack('<IBBHQ', data[table:table + 16 * count])
            return {text(data, names + name, names + size) for name, form, _, _, _ in rows if form & 0xe0 == 0 and form & 0xf == 1}     # not for the debugger, undefined, seen by others
    return set()


class Image:
    """The program or library for one processor"""

    def __init__(self, data):
        self.system, self.sdk, self.encrypted, self.needs, self.rpaths, self.claims, self.uuid = None, None, False, [], [], None, None
        self.kind, self.moves = struct.unpack_from('<I', data, 12)[0], bool(struct.unpack_from('<I', data, 24)[0] & 0x200000)          # MOVES: it runs at any address
        self.oldest, self.encryptable, self.bitcode, self.signature = None, False, False, b''               # OLDEST: the first iOS that it says it runs on
        self.loose = False                                                  # the names of its symbols do not begin at a multiple of eight
        self.asks = [name for name in ASKS if b'\0_OBJC_CLASS_$_%s\0' % name.encode() in data]              # the names of what it takes from the system stand in it
        self.calls = [name for name in (*RIGHTS, BEHIND) if b'\0%s\0' % name.encode() in data]
        for kind, at, size in commands(data):
            if kind in (VERSION, OLD_VERSION):
                self.system, oldest, sdk = struct.unpack_from('<III', data, at + 8) if kind == VERSION else (IPHONE, *struct.unpack_from('<II', data, at + 8))
                self.sdk, self.oldest = '%d.%d' % (sdk >> 16, sdk >> 8 & 255), '%d.%d.%d' % (oldest >> 16, oldest >> 8 & 255, oldest & 255)
            elif kind == UUID:
                self.uuid = data[at + 8:at + 24].hex()
            elif kind == SEGMENT and data[at + 8:at + 24].rstrip(b'\0') == b'__LLVM':
                self.bitcode = True
            elif kind in (LIBRARY, WEAK):
                self.needs.append((text(data, at + struct.unpack_from('<I', data, at + 8)[0], at + size), kind == WEAK))
            elif kind == RPATH:
                self.rpaths.append(text(data, at + struct.unpack_from('<I', data, at + 8)[0], at + size))
            elif kind == ENCRYPTION:
                self.encrypted, self.encryptable = struct.unpack_from('<I', data, at + 16)[0] != 0, True
            elif kind == SYMBOLS:
                self.loose = struct.unpack_from('<I', data, at + 16)[0] % 8 != 0 != struct.unpack_from('<I', data, at + 20)[0]
            elif kind == SIGNATURE:
                start, length = struct.unpack_from('<II', data, at + 8)
                self.signature = data[start:start + length]
                self.claims = self.claimed(self.signature)

    @staticmethod
    def claimed(signature):
        """The entitlements in SIGNATURE, {} when it has none"""
        if len(signature) < 12 or struct.unpack_from('>I', signature)[0] != WHOLE:
            return None
        for number in range(min(struct.unpack_from('>I', signature, 8)[0], 64)):
            place, at = struct.unpack_from('>II', signature, 12 + number * 8)
            if place == BLOB and struct.unpack_from('>I', signature, at)[0] == CLAIMS:
                said = plist(signature[at + 8:at + struct.unpack_from('>I', signature, at + 4)[0]])
                if said is None:
                    raise ValueError('its entitlements cannot be read')
                return said
        return {}


def programs(app):
    """{path in APP: [(processor, variant, Image)]} of all its programs and libraries, but for an app for a watch in it"""
    found = {}
    for one in sorted(Path(app).rglob('*')):
        if one.is_file() and not one.is_symlink() and one.relative_to(app).parts[0] != 'Watch':
            with open(one, 'rb') as file:
                head = file.read(4)
                data = head + file.read() if head in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf') else b''
            parts = slices(data)
            if parts:
                found[str(one.relative_to(app))] = [(kind, variant, Image(part) if part[:4] == b'\xcf\xfa\xed\xfe' else None) for kind, variant, part in parts]
    return found


def plist(data):
    """The property list DATA, None when it is broken or no table of names. The reader of Python raises errors of many kinds for a broken one"""
    try:
        said = plistlib.loads(data)
    except Exception:
        return None
    return said if isinstance(said, dict) else None


def info(bundle):
    try:
        return plist((Path(bundle) / 'Info.plist').read_bytes()) or {}
    except OSError:
        return {}


def bundles(app):
    """APP itself and the extensions in it"""
    return [Path(app), *sorted(one for one in Path(app).glob('*/*.appex') if one.is_dir())]


def claims(app):
    """[(name of the app or of an extension, [what its signature claims])], but for the identifier that every app has"""
    found = []
    for one in bundles(app):
        program = one / str(info(one).get('CFBundleExecutable') or one.stem)
        images = [image for _, _, image in programs_of(program)] if program.is_file() else []
        said = next((image.claims for image in images if image and image.claims), {})
        found.append((one.name, ['%s (%s)' % (name, ', '.join(map(str, value))) if isinstance(value, list) else name for name, value in sorted(said.items()) if name != 'application-identifier']))
    return found


def programs_of(path):
    return [(kind, variant, Image(part)) for kind, variant, part in slices(Path(path).read_bytes()) if part[:4] == b'\xcf\xfa\xed\xfe']


def wrong(app):
    """Sentences about what a real iPhone would refuse in APP"""
    app, said, all_of_them = Path(app), [], programs(app)
    for name, parts in all_of_them.items():
        mine = [image for kind, variant, image in parts if kind == ARM64 and variant != ARM64E and image]
        if not mine:
            others = sorted({'arm64e' if kind == ARM64 else PROCESSORS.get(kind, hex(kind)) for kind, _, _ in parts})
            said.append('%s is only for %s; %s' % (name, ', '.join(others), 'iPhones before the XS need arm64' if 'arm64e' in others else 'an iPhone needs arm64'))
            continue
        one = mine[0]
        if one.system != IPHONE:
            said.append('%s is built for %s; an iPhone does not load it' % (name, SYSTEMS.get(one.system, 'a system that it does not name')))
        if one.loose and int((one.sdk or '0').split('.')[0]) >= 27:              # iOS 27 loads one that was built with an older SDK
            said.append('%s has the names of its symbols at a place where iOS 27 does not take them, as some versions of llvm-strip leave it; such an iPhone ends the app at its start '
                        '("mis-aligned LINKEDIT string pool")' % name)
        if one.encrypted:
            said.append('%s is encrypted, as apps from the App Store are; nothing here can read it' % name)
        for path, weak in one.needs:
            if path.startswith('/') and not path.startswith(('/usr/lib/', '/System/')) and not weak:
                said.append('%s needs %s, a file of the machine that built it; an iPhone ends the app at its start ("Library not loaded")' % (name, path))
            if not path.startswith('@rpath/') or weak or found(app, name, path[7:], one.rpaths, all_of_them):
                continue
            if path == SPAN:
                said.append('%s needs %s, which Xcode puts into the app and these tools do not; before iOS 26 an iPhone ends the app at its start' % (name, path))
            elif not os.path.basename(path).startswith('libswift'):                 # those are a part of iOS
                said.append('%s needs %s, which is not in the app; an iPhone ends the app at its start ("Library not loaded")' % (name, path))
    main = next((image for _, _, image in all_of_them.get(str(info(app).get('CFBundleExecutable')), []) if image), None)
    if main and int((main.sdk or '0').split('.')[0]) >= 27 and 'UIApplicationSceneManifest' not in info(app):
        said.append('%s is built with the SDK of iOS %s and has no UIApplicationSceneManifest in its Info.plist; iOS 27 ends such an app at its start ("UIScene life cycle is required")' % (app.name, main.sdk))
    for one in bundles(app):
        texts, program = {**info(app), **info(one)}, str((one / str(info(one).get('CFBundleExecutable') or one.stem)).relative_to(app))
        image = next((image for _, _, image in all_of_them.get(program, []) if image), None)
        for name in image.asks if image else ():
            what, *keys = ASKS[name]
            if not any(str(texts.get(key) or '').strip() for key in keys):
                said.append('%s can ask for %s (%s) and its Info.plist has no %s; iOS ends an app that asks without this text, or does not ask' % (one.name, what, name, ' or '.join(keys[:2])))
        for name in image.calls if image else ():
            what, right = RIGHTS.get(name, (None, None))
            if right and right not in (image.claims or {}):
                said.append('%s can ask for %s (%s) and its entitlements do not claim %s; an iPhone refuses it' % (one.name, what, name.removeprefix('_OBJC_CLASS_$_'), right))
            elif name == BEHIND and 'location' not in (texts.get('UIBackgroundModes') or ()):
                said.append('%s can ask for the place in the background (allowsBackgroundLocationUpdates) and its Info.plist has no "location" in UIBackgroundModes; iOS ends an app that asks so' % one.name)
    names = {}
    for one in [app, *sorted(each for ending in ('appex', 'framework') for each in app.rglob('*.' + ending))]:
        name = info(one).get('CFBundleIdentifier')
        if name and names.setdefault(name, one) != one:
            said.append('%s and %s have the same identifier, %s; an iPhone installs no app with two of a name' % (names[name].name, one.name, name))
    return said


def found(app, name, library, rpaths, all_of_them):
    """Whether LIBRARY, needed by the program NAME of APP, lies where the program looks, or where the app's own program looks for it"""
    start, main = (app / name).parent, app / str(info(app).get('CFBundleExecutable') or app.stem)
    main_paths = all_of_them.get(main.name, [(0, 0, None)])[0][2]
    for rpath in [*rpaths, *(main_paths.rpaths if main_paths else [])]:
        for mark, folder in (('@executable_path', app if '.appex' not in name else start), ('@loader_path', start)):
            if rpath.startswith(mark) and os.path.exists(os.path.normpath(str(folder) + rpath[len(mark):] + '/' + library)):
                return True
    return False
