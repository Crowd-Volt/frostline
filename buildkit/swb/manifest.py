"""A Package.swift, read as a Mac reads it.

SwiftPM runs a package's manifest on the machine that builds. There `#if os(Linux)` is true here, and a package with two sides gives its Linux side: other files,
other settings, sometimes a refusal. The app is for iOS all the same. So the questions about the machine are answered in the text before it is compiled:
`os(macOS)` is true, `os(Linux)` false, and canImport() of a module that a Mac certainly has, or certainly has not, likewise. Imports of modules that only a Mac
has are taken out; the manifest's own work with files keeps Linux's C library. Comments and strings are not touched. The package's files stay as they are:
manifest-swiftc gives the changed text to the compiler alone."""
import json
import os
import re

ELSEWHERE = ('Linux', 'Windows', 'Android', 'FreeBSD', 'OpenBSD', 'WASI', 'Cygwin', 'Haiku', 'PS4')
MAC_HAS = ('Darwin', 'ObjectiveC', 'Compression', 'CryptoKit', 'CommonCrypto', 'Security', 'AppKit', 'Cocoa', 'CoreFoundation', 'Combine', 'os', 'OSLog', 'Network', 'CoreServices')
MAC_HAS_NOT = ('Glibc', 'Musl', 'Bionic', 'Android', 'WinSDK', 'ucrt', 'WASILibc', 'FoundationNetworking', 'FoundationXML', 'FoundationEssentials', 'UIKit')
ONLY_ON_A_MAC = ('AppKit', 'AVFoundation', 'Cocoa', 'Combine', 'CommonCrypto', 'Compression', 'CoreData', 'CoreGraphics', 'CoreImage', 'CoreML', 'CoreServices', 'CoreText',
                 'CryptoKit', 'Metal', 'Network', 'OSLog', 'ObjectiveC', 'QuartzCore', 'Security', 'StoreKit', 'SwiftUI', 'UIKit', 'Vision', 'os')
C_LIBRARIES = {'Darwin', 'Glibc', 'Musl', 'Bionic', 'ucrt', 'WinSDK', 'WASILibc'}
KIND = r'(?:(?:typealias|struct|class|enum|protocol|let|var|func)\s+)?'
IMPORT = re.compile(r'(\s*(?:@\w+\s+)*import\s+)(' + KIND + r')(\w+)((?:\.\w+)*)\s*;?\s*(?://.*)?$')
QUESTION = [(re.compile(r'\bos\(\s*(?:%s)\s*\)' % '|'.join(ELSEWHERE)), 'false'), (re.compile(r'\bos\(\s*(?:macOS|OSX)\s*\)'), 'true'),
            (re.compile(r'\bcanImport\(\s*(?:%s)\s*\)' % '|'.join(MAC_HAS_NOT)), 'false'), (re.compile(r'\bcanImport\(\s*(?:%s)\s*\)' % '|'.join(MAC_HAS)), 'true')]


# What the system of a Mac says about an address, which Linux's C library keeps from Swift. "Not found" is an answer that every caller has to expect.
NO_DLADDR = '''#sourceLocation(file: "flb", line: 1)
fileprivate struct Dl_info { var dli_fname, dli_sname: UnsafePointer<CChar>?; var dli_fbase, dli_saddr: UnsafeMutableRawPointer? }
fileprivate func dladdr(_ address: UnsafeRawPointer?, _ found: UnsafeMutablePointer<Dl_info>?) -> Int32 { 0 }
'''


def code_lines(text):
    """The lines of TEXT with their ends, and for each whether it begins in code: not in a comment of several lines (they nest) nor in a string of several lines"""
    lines, starts = re.findall(r'[^\n]*\n|[^\n]+$', text), []
    depth, string = 0, None
    for line in lines:
        starts.append(depth == 0 and string is None)
        at = 0
        while at < len(line):
            if string:
                if '#' not in string and line[at] == '\\':
                    at += 2
                elif line.startswith(string, at):
                    at, string = at + len(string), None
                else:
                    at += 1
            elif line.startswith('/*', at):
                at, depth = at + 2, depth + 1
            elif depth:
                closes = line.startswith('*/', at)
                at, depth = at + (2 if closes else 1), depth - closes
            elif line.startswith('//', at):
                break
            else:
                found = re.compile(r'(#*)("""|")').match(line, at)
                if found and not (at and line[at - 1] == '#'):
                    string, at = found[2] + found[1], found.end()
                else:
                    at += 1
        if string and '"""' not in string:
            string = None                                       # a string of one line ends with it
    return lines, starts


def blocks_of_c_imports(lines, starts):
    """The #if blocks that hold nothing but imports of a C library: they are about the machine that runs the manifest, and keep its answer"""
    kept, open_blocks = set(), []
    for number, line in enumerate(lines):
        word = line.partition('//')[0].strip()
        if not starts[number] or not word:
            continue
        if re.match(r'#if\b', word):
            open_blocks.append(([number], []))
        elif not open_blocks:
            continue
        elif re.match(r'#(elseif|else|endif)\b', word):
            open_blocks[-1][0].append(number)
            if word.startswith('#endif'):
                marks, content = open_blocks.pop()
                if content and all(one in C_LIBRARIES for one in content):
                    kept.update(marks)
                if open_blocks:
                    open_blocks[-1][1].extend(content)
        else:
            found = IMPORT.match(line)
            open_blocks[-1][1].append(found[3] if found else '')
    return kept


def as_on_a_mac(text):
    lines, starts = code_lines(text)
    code = ''.join(re.sub(r'"(?:[^"\\]|\\.)*"|//.*', '', line) for line, begins in zip(lines, starts) if begins)
    kept, inside, made = blocks_of_c_imports(lines, starts), [], []
    for number, line in enumerate(lines):
        if not starts[number]:
            made.append(line)
            continue
        word = line.strip()
        if re.match(r'#if\b', word):
            inside.append(number in kept)
        elif re.match(r'#endif\b', word) and inside:
            inside.pop()
        elif not word.startswith('#') and not any(inside):
            found = IMPORT.match(line)
            if found and found[3] == 'Darwin':
                line = '%s%sGlibc%s\n' % (found[1], found[2], found[4] if found[2] else '')
            elif found and found[3] in ONLY_ON_A_MAC:
                line = '// not on this machine: %s\n' % word
        if re.match(r'#(if|elseif)\s', word) and number not in kept:
            asked, comment, rest = line.partition('//')
            for question, answer in QUESTION:
                asked = question.sub(answer, asked)
            line = asked + comment + rest
        made.append(line)
    if re.search(r'\bdladdr\s*\(', code) and not re.search(r'\bfunc\s+dladdr\b', code):
        made.append(('' if text.endswith('\n') else '\n') + NO_DLADDR)
    return ''.join(made)


# ---------------------------------------------------------------- names in other capitals
NAMED = re.compile(r'\bpath:\s*"([^"\\\n]+)"')
TARGET = re.compile(r'\.\w*[tT]arget\(\s*name:\s*"([^"\\\n]+)"')
PACKAGE = re.compile(r'^(?:let|var)\s+package\b', re.M)
FOLDERS = ('Sources', 'Source', 'src', 'srcs', 'Tests', 'Plugins')         # where SwiftPM looks for a target without a path
IN_DISK_CASE = '''
#sourceLocation(file: "flb", line: 1)
({ (top: String) in
    let files = FileManager.default
    func there(_ path: String) -> Bool { files.fileExists(atPath: top + "/" + path) }
    func onDisk(_ path: String) -> String? {
        var made: [String] = []
        for part in path.split(separator: "/").map(String.init) where part != "." {
            let above = made.joined(separator: "/")
            if part == ".." || there(above + "/" + part) { made.append(part); continue }
            let alike = ((try? files.contentsOfDirectory(atPath: top + "/" + above)) ?? []).filter { $0.lowercased() == part.lowercased() }
            guard alike.count == 1 else { return nil }
            made.append(alike[0])
        }
        return made.joined(separator: "/")
    }
    for target in package.targets {
        let kind = String(describing: target.type)
        if let path = target.path {
            if !path.hasPrefix("/") && !there(path), let found = onDisk(path) { target.path = found }
        } else if kind != "binary" && kind != "system" {
            let places = (kind == "test" ? ["Tests"] : kind == "plugin" ? ["Plugins"] : []) + (kind == "plugin" ? [] : ["Sources", "Source", "src", "srcs"])
            if !places.contains(where: { there($0 + "/" + target.name) }), let found = places.lazy.compactMap({ onDisk($0 + "/" + target.name) }).first { target.path = found }
        }
    }
})(%s)
'''


def alike(folder, path):
    """Whether PATH is not in FOLDER, but one is that differs from it only in capitals"""
    here, other = folder, False
    for part in path.split('/'):
        if part in ('', '.', '..') or os.path.lexists(os.path.join(here, part)):
            here = os.path.join(here, part)
            continue
        found = [one for one in (os.listdir(here) if os.path.isdir(here) else ()) if one.lower() == part.lower()]
        if len(found) != 1:
            return False
        here, other = os.path.join(here, found[0]), True
    return other


def in_disk_case(text, folder):
    """What goes behind the manifest TEXT of the package in FOLDER when it names a folder that has other capitals on this disk, which a Mac does not tell apart; else nothing.
    Two folders that differ only in capitals are left as they are: nobody can say which one is meant."""
    if not PACKAGE.search(text):
        return ''
    if any(alike(folder, path) for path in NAMED.findall(text) if not path.startswith('/')) or any(
            all(not os.path.exists(os.path.join(folder, place, name)) for place in FOLDERS) and any(alike(folder, place + '/' + name) for place in FOLDERS) for name in TARGET.findall(text)):
        return IN_DISK_CASE % json.dumps(folder, ensure_ascii=False)
    return ''
