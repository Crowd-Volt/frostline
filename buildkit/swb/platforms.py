"""The two platforms that these tools build for, the iOS simulator and a real iPhone, and what differs between them. An SDK says itself which one it is for."""
import collections
import json
from pathlib import Path

# name: as in SDKROOT. folder: as in Xcode. calls: how Xcode calls it. family: its word in a platform's Info.plist. end: of the target's name. system: the processor for which
# the SDK's libraries are, as their stubs write it. runtime, excluded: compiler-rt's names for the helper functions, and for the list of those that the system has.
Platform = collections.namedtuple('Platform', 'name folder calls family end system runtime excluded')
SIMULATOR = Platform('iphonesimulator', 'iPhoneSimulator', 'iOS Simulator', 'ios', '-simulator', 'arm64-ios-simulator', 'iossim', 'iossim.txt')
IPHONE = Platform('iphoneos', 'iPhoneOS', 'iOS', 'iphoneos', '', 'arm64e-ios', 'ios', 'ios.txt')


def of(sdk):
    """The platform of the SDK in the folder SDK"""
    name = json.loads((Path(sdk) / 'SDKSettings.json').read_text())['CanonicalName']
    for one in (SIMULATOR, IPHONE):
        if name.startswith(one.name):
            return one
    raise ValueError('%s is neither the SDK of the iOS simulator nor that of an iPhone: %s' % (sdk, name))
