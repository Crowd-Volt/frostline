"""coverage.py FL-IBTOOL: which settings of a storyboard come out as Xcode's ibtool writes them: pages/settings.tsv, and the page buildkit/docs/storyboards.md from it.
coverage.py alone writes only the page again.

Each setting that the sources of pages/ have is taken out, or given another value, in up to four places, and the page is compiled again. Beside what Xcode wrote for the page as it stands:
same     with the setting our file is nearer to Xcode's than without it, and the setting brings nothing that Xcode's file does not have
other    the setting brings something that Xcode's file does not have
told     nothing is written for it, and a warning names it
unsaid   nothing is written for it, and nobody says so, in a page where something of Xcode's is missing: a fault, or a setting that Xcode passes over too
A setting that changes nothing in a page that is wholly the same as Xcode's is `same`. What a setting lacks beside something it does write is seen only in pages/gaps.tsv."""
import collections
import concurrent.futures
import functools
import os
import pathlib
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

import pages

ROOT = pathlib.Path(__file__).resolve().parents[2]
SETTINGS, PAGE = pages.PAGES / 'settings.tsv', ROOT / 'docs/storyboards.md'
NAMES = {'id', 'key', 'destination', 'reference', 'firstItem', 'secondItem', 'sceneID', 'userLabel', 'sceneMemberID', 'customModuleProvider', 'propertyAccessControl', 'colorLabel', 'storyboardIdentifier', 'identifier', 'fixedFrame'}
OUTSIDE = {'document', 'device', 'adaptation', 'dependencies', 'deployment', 'plugIn', 'capability', 'scenes', 'scene', 'objects', 'placeholder', 'resources', 'classes', 'simulatedMetricsContainer',
           'simulatedStatusBarMetrics', 'simulatedOrientationMetrics', 'simulatedScreenMetrics', 'simulatedTabBarMetrics', 'simulatedNavigationBarMetrics', 'simulatedToolbarMetrics', 'point', 'size', 'image', 'namedColor', 'systemColor'}


def places():
    """{(element, setting): [(case, number of the element, value)]}, at most four, no value and no page twice while there are others."""
    found = collections.defaultdict(list)
    for case in pages.cases():
        if case[0] != '17.0' or case[1]:
            continue
        for at, one in enumerate(ET.parse(pages.PAGES / case[3]).getroot().iter()):
            if one.tag in OUTSIDE:
                continue
            for name, value in one.attrib.items():
                if name not in NAMES:
                    found[(one.tag, name)].append((case, at, value))
            for child in one:
                if child.get('key') and child.tag not in OUTSIDE and not child.get('id'):
                    found[(one.tag, '<%s>' % child.get('key'))].append((case, at, child.tag))
    for key, some in found.items():
        seen, chosen = collections.Counter(), []
        for _ in range(min(4, len(some))):
            best = min((one for one in some if one not in chosen), key=lambda one: seen[one[0][3]] + 2 * seen[one[2]])
            chosen.append(best)
            seen.update((best[0][3], best[2]))
        found[key] = chosen
    return found


def others(value, known):
    if value in ('YES', 'NO'):
        return ['NO' if value == 'YES' else 'YES']
    try:
        return [str(float(value) + 1) if '.' in value else str(int(value) + 1)]
    except ValueError:
        return [one for one in sorted(known) if one != value][:2] or [value + 'x']


def one_page(program, job):
    case, tries = job
    target, folder, module, source = case
    text, theirs, verdicts = (pages.PAGES / source).read_text(), pages.wanted(source)[(target, folder or '-')], []
    with tempfile.TemporaryDirectory() as work:
        def run(root):
            return pages.compiled(program, pathlib.Path(work), 'page/' + source, ET.tostring(root, encoding='unicode'), target, module)

        def far(files):
            return collections.Counter(one[:3] for one in pages.differences(files, theirs))
        base, said = run(ET.fromstring(text))
        now = far(base)
        for (tag, name), at, known in tries:
            words = name[1:-1] if name[0] == '<' else name
            verdict = 'told' if re.search(r'%s\S* (?:of|in) <%s\b' % (re.escape(words), re.escape(tag)) if name[0] != '<' else r'key="%s"> in <%s\b' % (re.escape(words), re.escape(tag)), said) else None
            touched = False
            for change in [None, *known]:
                root = ET.fromstring(text)
                one = list(root.iter())[at]
                if name[0] == '<':
                    if change is not None:
                        break
                    one.remove(next(child for child in one if child.get('key') == words))
                elif change is None:
                    del one.attrib[name]
                else:
                    one.set(name, change)
                files, _ = run(root)
                if files is None or files == base:
                    continue
                then, touched = far(files), True
                worse, better = {one for one in then - now}, {one for one in now - then if one[0] in ('value', 'extra', 'class', 'form')}
                # Without it a wrong value is gone: nothing else got worse, or the same key is now missing.
                if better and (not worse or any(('missing', *one[1:]) in worse for one in better if one[0] == 'value')):
                    verdict = 'other'
                elif worse:
                    verdict = verdict or 'same'
                else:
                    continue
                break
            verdicts.append(((tag, name), verdict or ('other' if touched else 'unsaid' if any(one[0] in ('missing', 'value') for one in now) else 'same'), source))
    return verdicts


def count(program):
    found, known = places(), collections.defaultdict(set)
    for key, some in found.items():
        known[key[1]].update(value for _, _, value in some)
    jobs = collections.defaultdict(list)
    for key, some in found.items():
        for case, at, value in some:
            jobs[case].append((key, at, others(value, known[key[1]])))
    with concurrent.futures.ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        rows = [row for some in pool.map(functools.partial(one_page, program), jobs.items()) for row in some]
    by = collections.defaultdict(dict)
    for key, verdict, source in rows:
        by[key].setdefault(verdict, set()).add(source)
    lines = []
    for key, some in sorted(by.items()):
        # written in one place is written: then a place where it changes nothing says little
        verdict = 'other' if 'other' in some else 'told' if 'told' in some else 'same' if 'same' in some else 'unsaid'
        lines.append('\t'.join((*key, verdict, ' '.join(sorted(some[verdict])))))
    SETTINGS.write_text('\n'.join(lines) + '\n')


AREAS = (      # the first that a part of the element's name fits
    ('Size classes', r'variation'),
    ('Gestures', r'Gesture|pressTypeMask|eventButtonMask|rectEdge'),
    ('Bars and their buttons', r'[bB]ar(?!ber)(Item|Button|Appearance|$)|navigationItem|toolbar|barButton|searchBar|textAttributes'),
    ('Tables and collections', r'^(table|collection)View|Cell|sectionIndex|Reusable|listContent|swipeActions'),
    ('Screens and segues', r'Controller|segue|modalPageSheet|popover|window|navigationController'),
    ('Menus', r'menu|command|keyCommand|action$'),
    ('Texts and fonts', r'font|attributedString|fragment|attributes|paragraph|[sS]tring|textInputTraits|shadow|dataDetector|^bool$|integer|url|textAttachment|textTab'),
    ('Colours and pictures', r'[cC]olor|image|symbol|Symbol'),
    ('Places and constraints', r'constraint|rect|frame|inset|Insets|autoresizing|LayoutGuide|offset|cgPoint|cgSize'),
    ('Controls', r'button|slider|switch|stepper|segment|Picker|control|Control|progress|activityIndicator|textField|textView|label|state|colorWell|pasteControl|menuSystem'),
    ('Other views and things', r''))


def table(rows):
    wide = [max(len(row[at]) for row in rows) for at in range(len(rows[0]))]
    lines = ['| ' + ' | '.join(one.ljust(size) if not at else one.rjust(size) for at, (one, size) in enumerate(zip(row, wide))) + ' |' for row in rows]
    return [lines[0], '|' + '|'.join('-' * (size + 2) if not at else '-' * (size + 1) + ':' for at, size in enumerate(wide)) + '|', *lines[1:]]


def page():
    """The page of the docs, from settings.tsv and gaps.tsv alone."""
    settings = [line.split('\t') for line in SETTINGS.read_text().splitlines()]
    kinds, left = {}, collections.Counter()
    for line in (pages.PAGES / 'gaps.tsv').read_text().splitlines():
        target, output, kind, _, _, number = line.split('\t')
        kinds.setdefault((target, output), set()).add(kind)
        left['lacks' if kind == 'missing' else 'other' if kind in ('value', 'class') else ''] += int(number) * (kind != 'told')
    made = collections.Counter()
    for target, folder, _, source in pages.cases():
        some = kinds.get((target, os.path.join(folder, source)), set())
        made['refused' if 'refused' in some else 'lacks' if 'missing' in some else 'other' if some - {'told'} else 'same'] += 1
    by = collections.defaultdict(collections.Counter)
    for tag, _, verdict, _ in settings:
        by[next(area for area, form in AREAS if re.search(form, tag))][verdict] += 1
    rows = [('', 'settings', *HEADS.values())]
    for area, _ in AREAS:
        rows.append((area, str(sum(by[area].values())), *(str(by[area][one]) for one in HEADS)))
    rows.append(('**All**', str(len(settings)), *(str(sum(one[verdict] for one in by.values())) for verdict in HEADS)))

    def named(verdict):
        names = collections.defaultdict(list)
        for tag, name, one, _ in settings:
            if one == verdict:
                names[tag].append(name.strip('<>'))
        return ['- `%s`: %s' % (tag, ', '.join('`%s`' % one for one in some)) for tag, some in sorted(names.items())]
    return '\n'.join([
        '# Storyboards and xibs: what comes out as on a Mac', '',
        '<!-- Written by fl-ibtool/tests/coverage.py. Do not edit it: a test fails when it is not what the program writes. -->', '',
        '`fl-ibtool` compiles storyboards and xibs on Linux. This page counts how near it comes to `ibtool` of Xcode 27.2.', '',
        '**How it is counted.** We keep %d storyboards and xibs that hold many rare settings, and the values that `ibtool` wrote for them. Each setting in them is taken out, or given another value, '
        'and the page is compiled again. The result shows what the setting does in our file, and whether Xcode has the same there.' % len({case[3] for case in pages.cases()}), '',
        *table(rows), '',
        '- **as Xcode**: the setting brings our file nearer to the one of Xcode.',
        '- **another value**: it is written, with a value that Xcode does not have.',
        '- **left out, told**: it is not written, and a warning names it.',
        '- **no effect, not told**: nothing is written, and no warning says so. Some of these Xcode passes over too. The others are faults of ours.', '',
        'Settings that are in none of these pages are not counted.', '',
        '**Whole files.** The pages were compiled %d times, for iOS 17 and iOS 16.4. One wrong value is enough to leave the first group.' % sum(made.values()), '',
        *table([('', 'outputs'), ('every value as in Xcode', str(made['same'])), ('everything there, a value or an order is another', str(made['other'])),
                ('something of Xcode is missing', str(made['lacks'])), ('refused', str(made['refused']))]), '',
        'The pages are a hard test, not a picture of usual apps. Nothing here says how a page looks on a phone.', '',
        *(line for verdict, title in (('other', 'Another value than Xcode'), ('unsaid', 'No effect, and not told'), ('told', 'Left out, with a warning')) for line in ('## ' + title, '', *named(verdict), '')),
        '## For contributors', '',
        'After a change of the compiler: `python3 fl-ibtool/tests/pages.py FL-IBTOOL --write`, then `python3 fl-ibtool/tests/coverage.py FL-IBTOOL`. Look at what changes in '
        '`fl-ibtool/tests/pages/gaps.tsv`: a new line there is a step back.', ''])


HEADS = {'same': 'as Xcode', 'other': 'another value', 'told': 'left out, told', 'unsaid': 'no effect, not told'}

if __name__ == '__main__':
    if len(sys.argv) > 1:
        count(str(pathlib.Path(sys.argv[1]).resolve()))
    PAGE.write_text(page())
