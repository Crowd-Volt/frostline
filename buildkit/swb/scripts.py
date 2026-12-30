"""The shell scripts of a project, as this machine can run them.

On a Mac /bin/sh is bash; on Ubuntu it is dash, which stops at `set -o pipefail`, `source` and arrays. The scripts of a build find a Mac's `sh`, `cp` and a few others
first on their PATH (script-bin). What names /bin/sh or /bin/cp with its full path is changed here to the plain name. In the files of bash that a phase starts, and
which stay as they are, pods/mac.bash does the same for the others.

Two phases that CocoaPods writes for Expo and React Native make source files anew in every build. The files keep their times when nothing in them changed (bin/keep-times),
or every build would compile them again and link the app. The same is done for what CocoaPods' phase in each pod with Swift says it writes. A phase runs again when the PATH is
another one, as in another terminal or for an agent, and this one writes a module map, which all that imports the pod reads. No other phase gets that: one that ends with
`touch` of a stamp says with the new time that something else is new, and a phase that waits for the stamp would not run, and the app would have the old files.

One phase of Expo builds a framework inside of its npm package, and leaves a sum of all that it is made from beside it. Every `yarn add` puts the package back as it came, without
the framework, so with the next build all Swift that imports it was compiled again, for a new package of plain JavaScript too. A copy stays in the build folder now and is
put back when the framework is gone. Expo's own script then compares the sums, and builds it when they differ.

The pods of SwiftLint and SwiftFormat bring a program for the Mac. A phase that runs one of them would stop the build; bin/mac-linter takes its place.

Crashlytics, and Fabric before it, send the debug symbols of a build to Google in a phase of the app, with a program for the Mac too. The app does not need that, and nobody asks
for the symbols of a build for the simulator; bin/mac-upload takes its place."""
import re

# A phase that is nothing but the path of a script: CocoaPods copies resources and embeds frameworks so. The script's own first line would choose dash.
ONE_FILE = re.compile(r'\s*("[^"\n]+\.sh")\s*')
HERE_DOCUMENT = re.compile(r'(?<!<)<<(?!<)(-?)[ \t]*([\'"]?)([A-Za-z_][A-Za-z0-9_]*)\2')
PLAIN = {'/bin/sh': 'sh', '/bin/cp': 'cp'}
BEFORE_A_COMMAND = {'then', 'do', 'else', 'elif', 'if', 'while', 'until', '!', 'exec', 'time'}
WRITES_SOURCES = {'[Expo] Configure project': '"${PODS_ROOT}/Target Support Files/Pods-${TARGET_NAME}"', '[CP-User] Generate Specs': '"${PODS_ROOT}/../build/generated/ios"'}
LINTERS = re.compile(r'''(?<![\w/${}])(?:[^\s"'();|&=]*/)?(?:Pods|\$PODS_ROOT|\$\{PODS_ROOT\})/(?:SwiftLint/swiftlint|SwiftFormat/CommandLineTool/swiftformat)\b''')
UPLOADS = re.compile(r'''(?<![\w/${}])(?:[^\s"'();|&=]*/(?:(?:Firebase)?Crashlytics|Fabric)(?:\.framework)?/(?:run|upload-symbols|uploadDSYM)(?![\w.-])|flutterfire\s+upload-crashlytics-symbols\b)''')
KEEP_TIMES = '''kept_times=$(mktemp); keep-times save "$kept_times" %s
trap 'keep-times restore "$kept_times"; rm -f "$kept_times"' EXIT
'''
BUILDS_FRAMEWORK = '[CP-User] Build ExpoModulesJSI xcframework'
KEEP_FRAMEWORK = '''kept=$TARGET_TEMP_DIR/kept-framework made=$PODS_TARGET_SRCROOT/Products/ExpoModulesJSI.xcframework
take() { # take FROM TO: the slices of FROM that are built, where TO has none ($3 = "") or another one
  for slice in "$1"/*/; do
    one=$2/$(basename "$slice")
    [ -s "$slice/.build-hash" ] && { [ ! -s "$one/.build-hash" ] || [ -n "$3" ] && ! cmp -s "$slice/.build-hash" "$one/.build-hash"; } || continue
    rm -rf "$one" "$one.part"; mkdir -p "$2"; cp -a "$slice" "$one.part" && mv "$one.part" "$one"
  done
}
take "$kept" "$made" ""
trap 'take "$made" "$kept" newer' EXIT
'''
COPIES_HEADERS = 'Copy generated compatibility header'
KEEP_OUTPUTS = 'if [ -e "${SCRIPT_OUTPUT_FILE_0:-}" ]; then ' + KEEP_TIMES % '--outputs' + 'fi\n'       # not in the first build, where there is none


def plain_sh(text):
    """TEXT with `/bin/sh` as `sh`, and `/bin/cp` as `cp`, where it is the command: not inside quotes, not in a here-document, not as an argument"""
    plain = {path: name for path, name in PLAIN.items() if not re.search(r'(?m)^[ \t]*(function[ \t]+%s\b|%s[ \t]*\(\))' % (name, name), text)}      # one of its own would call itself
    lines, waiting = [], []                                             # the here-documents that begin on a line come one after the other behind it
    for line in text.split('\n'):
        if waiting:
            lines.append(line)
            dash, word = waiting[0]
            if (line.lstrip('\t') if dash else line) == word:
                waiting.pop(0)
            continue
        made, at, quote, command = '', 0, None, True
        while at < len(line):
            one = line[at]
            if quote:
                step = 2 if one == '\\' and quote == '"' else 1
                quote = None if one == quote else quote
            elif one in '\'"':
                quote, command, step = one, False, 1
            elif one == '#' and (at == 0 or line[at - 1] in ' \t'):
                step = len(line) - at
            elif one in ' \t;&|(`':
                command, step = command or one not in ' \t', 1
            else:
                word = re.match(r'[^\s;&|()`\'"]+', line[at:])
                step = len(word[0]) if word else 1
                if command and word and word[0] in plain:
                    made, at = made + plain[word[0]], at + step
                    command = False
                    continue
                command = bool(word) and (word[0] in BEFORE_A_COMMAND or command and '=' in word[0] and not word[0].startswith('='))        # NAME=value command
            made, at = made + line[at:at + step], at + step
        lines.append(made)
        waiting += [(bool(dash), word) for dash, _, word in HERE_DOCUMENT.findall(line)]
    return '\n'.join(lines)


def for_linux(text, name=''):
    """The script TEXT of the phase NAME"""
    whole = ONE_FILE.fullmatch(text)
    text = 'sh %s\n' % whole[1] if whole else plain_sh(UPLOADS.sub('mac-upload', LINTERS.sub('mac-linter', text)))
    return (KEEP_TIMES % WRITES_SOURCES[name] if name in WRITES_SOURCES else KEEP_OUTPUTS if name == COPIES_HEADERS else KEEP_FRAMEWORK if name == BUILDS_FRAMEWORK else '') + text
