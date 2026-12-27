"""A Package.swift, read as a Mac reads it.

SwiftPM runs a package's manifest on the machine that builds. There `#if os(Linux)` is true here, and a package with two sides gives its Linux side: other files,
other settings, sometimes a refusal. The app is for iOS all the same. So the questions about the machine are answered in the text before it is compiled:
`os(macOS)` is true, `os(Linux)` false, and canImport() of a module that a Mac certainly has, or certainly has not, likewise. Imports of modules that only a Mac
has are taken out; the manifest's own work with files keeps Linux's C library. Comments and strings are not touched. The package's files stay as they are:
manifest-swiftc gives the changed text to the compiler alone."""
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
            code, comment, rest = line.partition('//')
            for question, answer in QUESTION:
                code = question.sub(answer, code)
            line = code + comment + rest
        made.append(line)
    return ''.join(made)
