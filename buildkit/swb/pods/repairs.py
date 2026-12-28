"""Statements in pods that Swift's open compilers refuse or crash on, written in another way that means the same.

Apps of older versions of React Native and Expo name packages that have such a line; their newer versions have another one. A repair is for one file of one pod, and it is
done only where that file has exactly this statement, once. The file is replaced and not written into, so that a store which links its files into node_modules (pnpm's)
keeps what it had. A file that has the statement in another form stays as it is and is named, because the build then stops there. `npm ci` brings the file of an npm
package back as it was, and `pod install` that of a pod whose folder in Pods was deleted; the next build changes it again.

  fmt                 fmt 11.0 checks its format strings while it is compiled, in a way that this clang does not take ("call to consteval function ... is not a constant
                      expression"). Its own switch turns the check off; what it formats in the app is the same. React Native 0.77 to 0.84 name that version. fmt 11.1 and
                      newer have the same two lines and compile as they are, so the version is asked for.
  RNScreens           `static constexpr auto X = @17;`: an NSNumber is no constant expression for the open clang. The same number, made when the program starts.
                      react-native-screens 4.11 to 4.23.
  ExpoModulesCore     Swift 6.4.2 crashes on `case .failure(let error as any Error)` in a `switch consume`. The error is one already, so it is named without the cast.
                      expo-modules-core 58.0.16 to 58.0.28.
  ExpoModulesJSI      Swift 6.4 refuses `condition ? nil : function` where a C function is asked for. The function first, in a constant with its type, as Expo wrote
                      it in 56.0.13 (expo/expo#46736, MIT)."""
import os
import re
import tempfile
from pathlib import Path
from typing import NamedTuple


class Repair(NamedTuple):
    pod: str
    file: str
    old: str
    new: str
    looks_like: str           # what a file has that has the statement in some form; without it the file is left alone


REPAIRS = (
    Repair('fmt', 'include/fmt/base.h', '#if FMT_USE_CONSTEVAL\n#  define FMT_CONSTEVAL consteval\n',
           '#undef FMT_USE_CONSTEVAL\n#define FMT_USE_CONSTEVAL 0  // flb: swb/pods/repairs.py\n#if FMT_USE_CONSTEVAL\n#  define FMT_CONSTEVAL consteval\n',
           r'#define FMT_VERSION 1100\d\d\b[\s\S]*#if FMT_USE_CONSTEVAL\s+#\s*define FMT_CONSTEVAL consteval\b'),
    Repair('RNScreens', 'ios/RNSScreenStackHeaderConfig.mm',
           'static constexpr auto DEFAULT_TITLE_FONT_SIZE = @17;\nstatic constexpr auto DEFAULT_TITLE_LARGE_FONT_SIZE = @34;\n',
           'static NSNumber *const DEFAULT_TITLE_FONT_SIZE = @17;  // flb: swb/pods/repairs.py\nstatic NSNumber *const DEFAULT_TITLE_LARGE_FONT_SIZE = @34;\n',
           r'constexpr\s+auto\s+DEFAULT_TITLE_FONT_SIZE\s*=\s*@'),
    Repair('ExpoModulesCore', 'ios/Core/Functions/AsyncFunctionDefinition.swift', '''        switch consume result {
        case .success(let value):
          promise.resolve(value)
        case .failure(let error as any Error):
          promise.reject(error)
        }
''', '''        switch consume result {
        case .success(let value):
          promise.resolve(value)
        case .failure(let error):
          let error: any Error = error
          promise.reject(error)
        }
''', r'switch\s+consume\s+result\s*\{[^}]*case\s*\.failure\s*\(\s*let\s+error\s+as\s+any\s+Error\s*\)'),
    Repair('ExpoModulesJSI', 'Sources/ExpoModulesJSI/Runtime/JavaScriptRuntime.swift', '''    let callbacks = expo.HostObjectCallbacks(
      context, getter, set == nil ? nil : setter, propertyNamesGetter, deallocate)
''', '''    let setterPointer: (@convention(c) (UnsafeMutableRawPointer, UnsafePointer<CChar>, UnsafeMutableRawPointer) -> Void)? = setter
    let callbacks = expo.HostObjectCallbacks(
      context, getter, set == nil ? nil : setterPointer, propertyNamesGetter, deallocate)
''', r'set\s*==\s*nil\s*\?\s*nil\s*:\s*setter\b'))


def places(folder):
    """{pod: its folder} for the Podfile in FOLDER: those that lie in the project, as npm packages do, and those that CocoaPods fetched"""
    lock = folder / 'Podfile.lock'
    text = lock.read_text(errors='replace') if lock.is_file() else ''
    outside = text.partition('EXTERNAL SOURCES:\n')[2].partition('\n\n')[0]
    found = {name: (folder / path).resolve() for name, path in re.findall(r'^  "?([^":\n]+)"?:\n    :path: "?([^"\n]+)"?$', outside, re.M)}
    return {**{one.pod: folder / 'Pods' / one.pod for one in REPAIRS}, **found}


def repair(folder):
    """Repair the pods of the Podfile in FOLDER. Returns a sentence for each file that was changed, and for each that should have been and was not."""
    said, pods = [], places(Path(folder))
    for one in REPAIRS:
        path = pods[one.pod] / one.file
        if not path.is_file():
            continue
        text = path.read_bytes().decode('utf-8', 'surrogateescape')          # as it is: a line may end in CRLF
        if one.new in text or not re.search(one.looks_like, text):
            continue
        if text.count(one.old) != 1:
            said.append('warning: %s has a statement that this compiler does not take, in a form that flb does not know; the build will stop there. A newer version of the package does not have it' % path)
            continue
        try:
            handle, part = tempfile.mkstemp(dir=path.parent, prefix='.%s.' % path.name)
            with os.fdopen(handle, 'wb') as out:
                out.write(text.replace(one.old, one.new).encode('utf-8', 'surrogateescape'))
            os.chmod(part, path.stat().st_mode & 0o777)
            os.replace(part, path)
        except OSError as error:
            said.append('warning: %s has a statement that this compiler does not take, and it cannot be replaced: %s' % (path, error.strerror))
            continue
        said.append('a statement in %s that this compiler does not take was written in another way; a newer version of the package does not need that' % path)
    return said
