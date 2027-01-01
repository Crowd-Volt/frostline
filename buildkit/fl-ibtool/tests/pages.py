"""pages.py FL-IBTOOL [--write]: the pages of pages/ against what Xcode 27.2's ibtool made of them, by value.

pages/NAME.storyboard and .xib are the sources, pages/values/NAME.txt what Xcode wrote, in words (values.py), pages/gaps.tsv what ours still does otherwise, counted:
deployment target, output, kind, class, key, how often. A page that differs in another way than gaps.tsv says is red, also when it got better: then --write writes the list again.
kinds: missing (Xcode has it, ours does not), extra, value, class, form, order, shared, as in compare.py. `told` is the number of our warnings.
Not counted: the order of constraints, of the keys of a dictionary and of awakeFromNib, and how often a plain value is stored."""
import collections
import concurrent.futures
import functools
import json
import os
import pathlib
import plistlib
import re
import subprocess
import sys
import tempfile

import compare
import values

PAGES = pathlib.Path(__file__).resolve().parent / 'pages'
QUIET = ('corder', 'dorder', 'copies', 'awake', 'number')


def cases():
    """(target, folder of the source or '', module or '', source) for each time a source was compiled."""
    for file in sorted((PAGES / 'values').glob('*.txt')):
        for line in file.read_text().splitlines():
            if line.startswith('== made '):
                target, folder, module = line.split()[2:5]
                yield target, folder.strip('-'), module.strip('-'), file.stem


@functools.lru_cache(maxsize=4)
def wanted(source):
    """What Xcode wrote for a source: {(target, folder): {file: words}}."""
    made, at, file = {}, None, None
    for line in (PAGES / 'values' / (source + '.txt')).read_text().splitlines(keepends=True):
        if line.startswith('== made '):
            at = tuple(line.split()[2:4])
            made[at] = {}
        elif line.startswith('== same '):
            target, folder, name = line.rstrip('\n').split(' ', 4)[2:]
            made[at][name] = made[(target, folder)][name]
        elif line.startswith('== file '):
            file = line.rstrip('\n').split(' ', 2)[2]
            made[at][file] = []
        else:
            made[at][file].append(line)
    for at in made:
        made[at] = {name: ''.join(one) for name, one in made[at].items()}
    return made


def compiled(program, work, name, text, target, module):
    """({file: bytes} or None, the words) of a page compiled by ours."""
    page, out = work / name, work / 'out'
    page.parent.mkdir(exist_ok=True)
    page.write_text(text)
    out.mkdir(exist_ok=True)
    made = out / (page.stem + ('.nib' if page.suffix == '.xib' else '.storyboardc'))
    done = subprocess.run([program, 'ibtool', '--errors', '--warnings', '--output-format', 'human-readable-text', '--minimum-deployment-target', target,
                           *(['--module', module] if module else []), '--compile', str(made), str(page)], capture_output=True, text=True, timeout=60)
    files = None
    if not done.returncode and made.exists():
        files = {one.name: one.read_bytes() for one in made.iterdir()} if made.is_dir() else {made.name: made.read_bytes()}
    subprocess.run(['rm', '-r', str(out)], check=True)
    return files, done.stdout + done.stderr


def plist(words):
    return json.dumps(plistlib.loads(words), sort_keys=True, indent=1, ensure_ascii=False) + '\n'


def differences(ours, theirs):
    """(kind, class, key, words, path) between the files of ours and the words of Xcode's."""
    found = [('missing', 'FILE', '', name, '') for name in sorted(theirs.keys() - ours.keys())] + [('extra', 'FILE', '', name, '') for name in sorted(ours.keys() - theirs.keys())]
    for name in sorted(ours.keys() & theirs.keys()):
        if name.endswith('.plist'):
            if plist(ours[name]) != theirs[name]:
                found.append(('value', name, '', '', ''))
        else:
            found += compare.compare(compare.Nib(ours[name]), values.Page(theirs[name]))
    return [one for one in found if one[0] not in QUIET]


def judged(program, case):
    target, folder, module, source = case
    file = PAGES / source
    with tempfile.TemporaryDirectory() as work:
        ours, words = compiled(program, pathlib.Path(work), os.path.join(folder or 'page', source), file.read_text(), target, module)
    name = '\t'.join((target, os.path.join(folder, source)))
    if ours is None:
        return [name + '\trefused\t\t\t1']
    count = collections.Counter(one[:3] for one in differences(ours, wanted(source)[(target, folder or '-')]))
    told = len(re.findall(r'warning: ', words))
    return ['%s\t%s\t%d' % (name, '\t'.join(key), number) for key, number in sorted(count.items())] + (['%s\ttold\t\t\t%d' % (name, told)] if told else [])


def main():
    program = str(pathlib.Path(sys.argv[1]).resolve())
    with concurrent.futures.ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        rows = sorted(row for one in pool.map(functools.partial(judged, program), cases(), chunksize=4) for row in one)
    gaps = PAGES / 'gaps.tsv'
    if '--write' in sys.argv[2:]:
        gaps.write_text('\n'.join(rows) + '\n')
        return print('%d lines in %s' % (len(rows), gaps))
    known = gaps.read_text().splitlines()
    for mark, some in (('new: ', sorted(set(rows) - set(known))), ('gone:', sorted(set(known) - set(rows)))):
        for row in some[:20]:
            print(mark, row.replace('\t', ' '))
        if len(some) > 20:
            print(mark, '%d more' % (len(some) - 20))
    if rows != known:
        sys.exit('pages.py: ours and pages/gaps.tsv do not agree. When every `new:` line is meant, run pages.py FL-IBTOOL --write, and coverage.py FL-IBTOOL after it.')
    return None


if __name__ == '__main__':
    main()
