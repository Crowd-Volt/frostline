"""asked.py LIVEDIFF SDK OUT: the names that Apple's protocols ask for, for livediff's --requirements. A declaration of such a name can be what a protocol wants,
and then more than the code that names it would notice when it comes or goes. Swift's protocols are read from the SDK's interface files, those of Objective-C from its headers."""
import re
import subprocess
import sys
from pathlib import Path

COMMENT = re.compile(r'/\*.*?\*/|//[^\n]*', re.S)
PROTOCOL = re.compile(r'^\s*@protocol\s+\w+[^;]*?$(.*?)^\s*@end', re.S | re.M)
NAMES = (re.compile(r'^\s*[-+]\s*\([^;]*?\)\s*(\w+)', re.M), re.compile(r'@property[^;]*?(\w+)\s*(?:[A-Z_]+[^;]*)?;'), re.compile(r'getter\s*=\s*(\w+)'), re.compile(r'NS_SWIFT_NAME\((\w+)'))


def main(tool, sdk, out):
    sdk = Path(sdk).resolve()
    faces = [str(one) for one in sdk.rglob('arm64*-simulator.swiftinterface')]
    swift = set(subprocess.run([tool, '--list-requirements', *faces], capture_output=True, text=True, check=True).stdout.split())
    objc = set()
    for folder in ('System/Library/Frameworks', 'usr/include/objc'):
        for header in (sdk / folder).rglob('*.h'):
            for body in PROTOCOL.findall(COMMENT.sub('', header.read_text(errors='replace'))):
                objc.update(name for one in NAMES for name in one.findall(body))
    Path(out).write_text('\n'.join([*sorted(swift), *('objc ' + name for name in sorted(objc))]) + '\n')


if __name__ == '__main__':
    main(*sys.argv[1:])
