#!/usr/bin/env -S python3 -I -B
"""coremlc: Core ML models (.mlmodel, .mlpackage), as swift-build calls Xcode's tool of that name.

  coremlc compile A.mlmodel DIR [--platform ios] [--deployment-target 17.0] [--output-partial-info-plist FILE]     DIR/A.mlmodelc, made by Core ML's own compiler on a phone
  coremlc generate A.mlmodel DIR --language Swift|Objective-C [--swift-version 5] [--public-access]                the classes that an app uses the model with, written here"""
# The engine looks into this file for its version, as `what` does with a program of Apple's:
# @(#)PROGRAM:coremlc  PROJECT:coremlc-1.0
import argparse
import os
import plistlib
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / 'bin')]
import generate  # noqa: E402
import model  # noqa: E402
import onphone  # noqa: E402
import publish  # noqa: E402


def words():
    p = argparse.ArgumentParser(prog='coremlc', allow_abbrev=False)
    p.add_argument('action', choices=['compile', 'generate'])
    p.add_argument('input', type=Path)
    p.add_argument('output', type=Path)
    for one in ('deployment-target', 'sdkroot', 'platform', 'container', 'swift-version', 'language', 'print-diagnostic-categories', 'module', 'encrypt'):
        p.add_argument('--' + one)
    p.add_argument('--dry-run', choices=['yes', 'no'], default='no')
    p.add_argument('--public-access', action='store_true')
    p.add_argument('--globalmodule', action='store_true')
    p.add_argument('--output-partial-info-plist', type=Path)
    return p


def write(path, content):
    """PATH with CONTENT, readable for everybody, in one step"""
    with tempfile.TemporaryDirectory(prefix='coremlc-') as stage:
        part = Path(stage) / path.name
        part.write_bytes(content if isinstance(content, bytes) else content.encode())
        publish.publish(str(part), str(path))


def classes(args, source):
    """{name of a file: its text}"""
    interface, language = model.load(source), args.language or 'Objective-C'
    if language == 'Swift':
        major = (args.swift_version or '5').split('.')[0]
        return {source.stem + '.swift': generate.swift(source.stem, interface, public=args.public_access, swift6=major.isdigit() and int(major) >= 6, global_module=args.globalmodule)}
    if language != 'Objective-C':
        raise ValueError('classes in %s are not known' % language)
    header, implementation = generate.objc(source.stem, interface)
    return {generate.ident(source.stem) + ending: text for ending, text in (('.h', header), ('.m', implementation))}


def compiled(source, target):
    """(the folder with the compiled model and what the compiler said) from this machine's memory, or made on a phone now"""
    def make(folder):
        with tempfile.TemporaryDirectory(prefix='coremlc-') as into:
            status, said, err = onphone.run('flcoreml', ['{model}', '{out}', 'ios', target or '-'], {'model': source}, Path(into))
            lines = [line.partition(' ')[::2] for line in said.splitlines()]
            wrong = [text for kind, text in lines if kind == 'error']
            if status or wrong or not (Path(into) / (source.stem + '.mlmodelc')).is_dir():
                raise ValueError("Core ML's compiler: %s" % (wrong[-1] if wrong else err.strip()[-600:] or 'exit status %d, and no word why' % status))
            (Path(into) / (source.stem + '.mlmodelc')).rename(folder / 'mlmodelc')
            (folder / 'warnings').write_text('\n'.join(text for kind, text in lines if kind == 'warning'))
    return onphone.once('coreml-' + onphone.content(source.name, target, onphone.tool('flcoreml'), source), make)


def main(argv):
    if argv in (['--version'], ['-version']):
        print('coremlc: Frostline 1.0')
        return 0
    args = words().parse_args(argv)
    try:
        source = args.input.resolve()
        if not ((source.suffix == '.mlmodel' and source.is_file()) or (source.suffix == '.mlpackage' and source.is_dir())):
            raise ValueError('no .mlmodel file and no .mlpackage folder')
        if args.platform not in (None, 'ios') or args.container not in (None, 'bundle-resources'):
            raise ValueError('models are made for apps on iOS only, not for %s' % (args.container or args.platform))
        if args.action == 'generate':
            files, plist = classes(args, source), {}
            for name, text in files.items():
                if args.dry_run == 'yes':
                    print(args.output / name)
                else:
                    write(args.output / name, text)
        else:
            if args.encrypt:
                raise ValueError("an encrypted model needs a key of Apple's, which there is none of here. Take --encrypt out of the target's COREML_COMPILER_FLAGS for the simulator")
            plist, out = {'LSBundleContainsCoreMLmlmodelc': True}, args.output / (source.stem + '.mlmodelc')
            if args.dry_run == 'yes':
                print(out)
                return 0
            made = compiled(source, args.deployment_target)
            for text in (made / 'warnings').read_text().splitlines():
                print('%s: warning: %s' % (args.input, text), file=sys.stderr)
            publish.publish(str(made / 'mlmodelc'), str(out))
            for folder, _, names in os.walk(out):
                for name in names:
                    print(Path(folder) / name)
        if args.output_partial_info_plist and args.dry_run == 'no':
            write(args.output_partial_info_plist, plistlib.dumps(plist))
        return 0
    except onphone.NoPhone as error:
        print("%s: error: a Core ML model is compiled by iOS itself, on a phone of Frostline's: %s" % (args.input, error), file=sys.stderr)
    except (ValueError, OSError) as error:
        print('%s: error: %s' % (args.input, error), file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
