"""xcodebuild -exportArchive: an .ipa out of an .xcarchive, as an options file (ExportOptions.plist) says. Nothing here asks Apple anything.

Each key of the options file is done, or named as one without an effect here, or it ends the export before anything is written. A key that nobody knows ends it too: with Xcode it would be
passed over, and its author would not hear of the mistake."""
import plistlib
import shutil
import tempfile
from pathlib import Path

import archive
import programs

METHODS = {'debugging': 'debugging', 'development': 'debugging', 'release-testing': 'release-testing', 'ad-hoc': 'release-testing', 'app-store-connect': 'app-store-connect',
           'app-store': 'app-store-connect', 'enterprise': 'enterprise'}                                 # the names of today, and those before Xcode 15.3
MAC = 'developer-id', 'mac-application', 'package'
TRUTH = 'YES or NO'
KINDS = {                                                                   # the keys that Xcode knows, and what may stand behind them
    'compileBitcode': bool, 'destination': str, 'distributionBundleIdentifier': str, 'embedOnDemandResourcesAssetPacksInBundle': bool, 'generateAppStoreInformation': bool,
    'iCloudContainerEnvironment': str, 'installerSigningCertificate': str, 'manageAppVersionAndBuildNumber': bool, 'manifest': dict, 'method': str,
    'onDemandResourcesAssetPacksBaseURL': str, 'provisioningProfiles': dict, 'signingCertificate': str, 'signingStyle': str, 'stripSwiftSymbols': bool, 'teamID': str,
    'testFlightInternalTestingOnly': bool, 'thinning': str, 'uploadBitcode': bool, 'uploadSymbols': bool}
SIGNING = 'iCloudContainerEnvironment', 'provisioningProfiles', 'signingCertificate', 'teamID'
IDLE = {                                                                    # {key: (the value that asks for something, why nothing comes of it)}
    'compileBitcode': (True, 'Apple takes no bitcode any more'), 'uploadBitcode': (True, 'Apple takes no bitcode any more'),
    'embedOnDemandResourcesAssetPacksInBundle': (None, 'these tools make no asset packs'), 'onDemandResourcesAssetPacksBaseURL': (None, 'these tools make no asset packs'),
    'installerSigningCertificate': (None, 'it is for an installer of a Mac'),
    'manageAppVersionAndBuildNumber': (True, 'the version and the build number stay as they are in the archive'),
    'stripSwiftSymbols': (False, "the app holds none of Swift's own libraries, or holds them as they are in the archive"),
    'uploadSymbols': (True, 'the names for crash reports stay in the archive, in the folder dSYMs')}


class NoExport(Exception):
    """In one sentence, why nothing is exported"""


class Options:
    """What an options file asks for. .method in today's name, .said the keys as they stand there, .without what has no effect here"""

    def __init__(self, path):
        try:
            data = Path(path).read_bytes()
        except OSError:
            raise NoExport("the options file '%s' does not exist" % path)
        self.said, self.without = programs.plist(data), []
        if self.said is None:
            raise NoExport('%s is no property list with keys in it' % path)
        for key, value in self.said.items():
            if key not in KINDS:
                raise NoExport('%s has the key %s, which Xcode does not know either. These it knows: %s' % (Path(path).name, key, ', '.join(sorted(KINDS))))
            if not isinstance(value, KINDS[key]):
                raise NoExport('%s in %s is %r; it takes %s' % (key, Path(path).name, value, {bool: TRUTH, str: 'a text', dict: 'names with values'}[KINDS[key]]))
        method = self.said.get('method', 'debugging')
        self.refuse(method)
        self.method = METHODS[method]
        self.without += ['%s (%s)' % (key, why) for key, (value, why) in IDLE.items() if key in self.said and (value is None or self.said[key] is value)]

    def refuse(self, method):
        """Raise for what nobody can do here"""
        if method in MAC:
            raise NoExport('the method %s is for an app of a Mac; the methods here are %s' % (method, ', '.join(sorted(set(METHODS.values())))))
        if method == 'validation':
            raise NoExport('the method validation asks Apple, and nothing here does: `flb ipa --check FILE` names the mistakes that can be read from the archive')
        if method not in METHODS:
            raise NoExport('the method %s is not known; the methods are %s' % (method, ', '.join(sorted(set(METHODS.values())))))
        said = self.said
        if said.get('destination', 'export') != 'export':
            raise NoExport('destination %s sends the app to Apple, and nothing here does: write export, and send the .ipa yourself' % said['destination'])
        if said.get('signingStyle', 'manual') != 'manual':
            raise NoExport('signingStyle %s makes certificates and profiles at Apple, and nothing here asks Apple: write manual' % said['signingStyle'])
        if said.get('thinning', '<none>') != '<none>':
            raise NoExport('thinning %s is not done here: write <none>, which makes one .ipa for all iPhones' % said['thinning'])
        for key, why in (('manifest', 'the file for an installation from a web page is not made here'), ('distributionBundleIdentifier', 'an app clip is not exported alone here'),
                         ('generateAppStoreInformation', "the file for Apple's Transporter is not made here"),
                         ('testFlightInternalTestingOnly', 'the mark for TestFlight is given at the upload, and nothing here uploads')):
            if said.get(key):
                raise NoExport('%s: %s. Leave the key out' % (key, why))
        if said.get('iCloudContainerEnvironment', 'Production') not in ('Development', 'Production'):
            raise NoExport('iCloudContainerEnvironment is Development or Production and not %s' % said['iCloudContainerEnvironment'])


def export(path, options, folder, pack, sign=None):
    """Make the .ipa of the archive PATH in FOLDER, as OPTIONS say. PACK(app, file, more) writes an .ipa. SIGN(app) signs the copy of the app that goes into it.
    Returns the path of the .ipa. FOLDER holds nothing new when anything fails."""
    try:
        app, _ = archive.app_of(path)
    except archive.NoArchive as error:
        raise NoExport(str(error))
    folder = Path(folder)
    if folder.exists() and not folder.is_dir():
        raise NoExport("'%s' is a file, and -exportPath takes a folder" % folder)
    there = next(one for one in (folder, *folder.absolute().parents) if one.is_dir())
    with tempfile.TemporaryDirectory(prefix='.flb-export-', dir=there) as room:                          # on the same disk, for nobody else to read, and gone after all that can happen
        room = Path(room)
        if sign:
            copy = room / app.name
            shutil.copytree(app, copy, symlinks=True)
            sign(copy)
            app = copy
        swift = Path(path) / 'SwiftSupport'                                                              # in an archive of Xcode's, when the app has Swift's libraries in it
        made = pack(app, room / (app.stem + '.ipa'), [swift] if options.method == 'app-store-connect' and swift.is_dir() else [])
        (room / 'ExportOptions.plist').write_bytes(plistlib.dumps({**options.said, 'method': options.method, 'destination': 'export'}))
        folder.mkdir(parents=True, exist_ok=True)
        for one in made, room / 'ExportOptions.plist':
            one.replace(folder / one.name)
    return folder / made.name
