"""flb new NAME: a folder with a small SwiftUI app."""
import json
import plistlib
import re
import struct
import zlib
from pathlib import Path

from listen import Fail

NAME = re.compile(r'[A-Za-z][A-Za-z0-9]*')
TURNS = 'Portrait', 'PortraitUpsideDown', 'LandscapeLeft', 'LandscapeRight'                              # Apple takes no app for an iPad that lacks one
APP = '''import SwiftUI

@main
struct %sApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}
'''
VIEW = '''import SwiftUI

struct ContentView: View {
    @State private var count = 0

    var body: some View {
        VStack(spacing: 16) {
            Text("Hello from %s").font(.title)
            Text("Count: \\(count)")
            Button("Add one") { count += 1 }
                .buttonStyle(.borderedProminent)
        }
        .padding()
    }
}
'''


def square(size, colour):
    """A PNG file, SIZE pixels wide and high, of one colour"""
    def part(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rows = (b'\0' + bytes(colour) * size) * size
    return b'\x89PNG\r\n\x1a\n' + part(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0)) + part(b'IDAT', zlib.compress(rows, 9)) + part(b'IEND', b'')


def run(options):
    name = options.name
    if not NAME.fullmatch(name):
        raise Fail('the name is a letter and then letters and digits: %r is not' % name)
    folder = Path(name)
    if folder.exists():
        raise Fail('%s is there already' % folder)
    about, catalog = {'author': 'xcode', 'version': 1}, folder / 'Assets.xcassets'
    icon = {'images': [{'filename': 'icon.png', 'idiom': 'universal', 'platform': 'ios', 'size': '1024x1024'}], 'info': about}
    files = {folder / (name + 'App.swift'): (APP % name).encode(), folder / 'ContentView.swift': (VIEW % name).encode(),
             folder / 'Info.plist': plistlib.dumps({'CFBundleIdentifier': 'dev.example.' + name, 'CFBundleDisplayName': name, 'ITSAppUsesNonExemptEncryption': False,
                                                    'UISupportedInterfaceOrientations~ipad': ['UIInterfaceOrientation' + one for one in TURNS]}),
             catalog / 'Contents.json': json.dumps({'info': about}).encode(), catalog / 'AppIcon.appiconset/Contents.json': json.dumps(icon, indent=1).encode(),
             catalog / 'AppIcon.appiconset/icon.png': square(1024, (52, 120, 246))}
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    print('made %s. Next: flb run %s' % (folder, folder))


def add(commands):
    one = commands.add_parser('new', help='make a folder with a small SwiftUI app')
    one.add_argument('name')
    one.set_defaults(call=run)
