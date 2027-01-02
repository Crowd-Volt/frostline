#!/usr/bin/env python3
"""alpha_doc_check.py (lab 4 L4-0189, dogfood 4.34 #6): every `frostline ...` command in the alpha docs exists in the CLI.

The 4.34 alpha docs told users `frostline data --erase NAME` and `frostline audio --stats`, which the CLI refuses. This check
extracts every command from the docs the kit ships (make_kit412.py's SHIPPED_DOCS, from canon/docs: fenced code lines and inline `frostline ...`
spans), and parses each with the CLI's own argparse parsers: frostline.py's, and setup's, update's and exec's (they build
their own). A command passes when the parser accepts it (subcommand, every flag, choices, required options). Nothing runs:
each parser stops right after parsing. A shipped doc that is missing is a failure, and so is a second copy under stack/kit/docs.

  python3 canon/stack/kit/alpha_doc_check.py            # one line per command, a summary, exit 1 on any mismatch
  python3 canon/stack/kit/alpha_doc_check.py --json

Placeholders in the docs (NAME, MyApp, /path/to/Xcode.app, HEX) are plain strings to argparse, so they parse; a doc that
needs a number writes one. Shell around a command (`< file`, `| ...`, `&& ...`, `# comment`) is cut off first.
"""
import argparse
import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

STACK = Path(__file__).resolve().parents[1]
TOOLS = STACK / 'tools'
CANON_DOCS = STACK.parent / 'docs'         # the one copy of every doc the kit ships
OLD_KIT_DOCS = STACK / 'kit/docs'          # the second copy the kit shipped until docs-trim PR 3: it must not come back
AGENT_DOCS = CANON_DOCS / 'agent'           # the kit ships these as docs/agent/ (frostline mcp skill --print prints SKILL.md)


def kit_doc_lists(recipe=STACK / 'kit/make_kit412.py'):
    """make_kit412.py's SHIPPED_DOCS and SHIPPED_AGENT_DOCS, read from its source: one list, never a copy of it"""
    found = {node.targets[0].id: ast.literal_eval(node.value) for node in ast.parse(recipe.read_text()).body
             if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
             and node.targets[0].id in ('SHIPPED_DOCS', 'SHIPPED_AGENT_DOCS')}
    if set(found) != {'SHIPPED_DOCS', 'SHIPPED_AGENT_DOCS'}:
        raise SystemExit('alpha_doc_check: %s has no SHIPPED_DOCS or SHIPPED_AGENT_DOCS list' % recipe)
    return tuple(found['SHIPPED_DOCS']), tuple(found['SHIPPED_AGENT_DOCS'])


COMMAND_DOCS, AGENT_NAMES = kit_doc_lists()
DOCS = tuple(name for name in COMMAND_DOCS if name.startswith('ALPHA-'))   # the user docs held to the internal-words rule

# Words an outside reader cannot know: who wrote a change, its ticket, our release train's name, the processes inside a
# device. The agent docs, every verb's help and every MCP tool text are checked against this (tests/test_surface.py).
INTERNAL = re.compile(
    r'\blabs? \d|\bthe labs\b|\bL\d-\d{3,4}\b|\b[CDP]\d{3}\b|\bcanon(?!ical)|LAUNCH\.lock|DisplayHost|darlingserver|\bDarling\b|\bmldr\b'
    r'|bgcache|\bdserver\b|\bnotifyd\b|\btccd\b|\bpkd\b|\bobserver\b|valtools|dogfood|DOGFOOD')
# the places the release train's name is what the user really types or reads: the installer and kit file names, and the
# release written as `canon N` or (canon N), as the box's `version --json` names it
_ALLOWED = re.compile(r'install-canon4?[\w.]*|frostline-kit-canon[\w.]*|`canon \d[\d.]*`|\(canon \d[\d.]*\)')


def internal_words(text):
    """[(line number, word)] for every internal word in TEXT"""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        for m in INTERNAL.finditer(_ALLOWED.sub('', line)):
            out.append((n, m.group(0)))
    return out

def _login(args):
    return None if args and not args[0].startswith('-') else 'login takes an invite or URL first'


def _connect(args):
    # go/cli/remote ParseSSH: one [user@]host, then -p PORT, -J JUMP or -i KEY; a bare `frostline connect` names the verb in prose
    if not args:
        return None
    if args[0].startswith('-'):
        return 'connect takes [user@]host first'
    rest = iter(args[1:])
    for word in rest:
        if word not in ('-p', '-J', '-i') or next(rest, None) is None:
            return 'connect takes only -p PORT, -J JUMP or -i KEY after the host'
    return None


def _serve(args):
    return 'serve invite is gone: frostline connect on the laptop' if args[:1] == ['invite'] else None


def _words(*allowed):
    def check(args):
        return None if args and args[0] in allowed else 'takes one of: %s' % ', '.join(allowed)
    return check


# `frostline rn` is Go: its verbs, the options each takes a value for, and its switches
RN_VERBS = {
    'up': ({'--port', '--host', '--minutes', '--wait-for', '--app-arg', '--up-option', '--forward'}, {'--attach'}),
    'push': ({'--project', '--shell', '--out', '--exporter', '--entry-file', '--hermesc', '--native-input'}, {'--no-warm'}),
    'stamp': ({'--project', '--native-input'}, set()),
    'reload': ({'--expect', '--settle'}, set()),
    'down': (set(), set()), 'devmenu': (set(), set()), 'tree': (set(), {'--all'}), 'renders': (set(), {'--all'}), 'status': (set(), set()), '_rn-adapter': (set(), set()),
}
# `frostline record analyze PATH` is Go too (go/cli/recordanalyze, a take read on the caller's machine): the same two sets
RECORD_ANALYZE = ({'--element', '--channel', '--plot', '--fields', '--every', '--top'}, {'--stutter', '--timeline'})


def _rn(args):
    if not args or args[0] not in RN_VERBS:
        return 'rn takes one of: %s' % ', '.join(RN_VERBS)
    return _options('rn ' + args[0], args[1:], *RN_VERBS[args[0]])


def _options(verb, args, valued, switches):
    rest = iter(args)
    for word in rest:
        name, has_value = word.split('=', 1)[0], '=' in word
        if not word.startswith('--'):
            continue
        if name in valued:
            if not has_value and next(rest, None) is None:
                return '%s needs a value' % name
        elif name not in switches:
            return '%s has no option %s' % (verb, name)
    return None


# verbs the Go front handles on the caller's machine or the box before any Python runs (a laptop login, connect, a team box's
# members, saved contexts, the serve and its tokens): only their first word is checked here, the front checks the rest
FRONT_ONLY = {
    'login': _login,
    'connect': _connect,
    'serve': _serve,
    'team': _words('add', 'invite', 'remove', 'ls', 'set', 'box'),
    'context': _words('ls', 'use', 'rm'),
    'token': _words('ls', 'create', 'revoke'),
    'rn': _rn,
    '_rn-adapter': lambda args: _rn(['_rn-adapter', *args]),   # the hidden step of the rn front
    'review': lambda args: _options('review', args, {'--flow', '--env', '-e', '--meant', '--times', '--name', '--out', '--check', '--wait'},
                                    {'--dark', '--large-text', '--slow-network', '--no-motion', '--json'}),   # go/cli/reviewflow
    'view': lambda args: _options('view', args, {'--listen'}, {'--drawn', '--no-scene', '--new-token', '--keep', '--stop', '--json', '--help'}),   # go/cli/view
    'appium': lambda args: _options('appium', args, {'--wda', '--app', '--port', '--minutes'}, set()),   # go/cli/appium
}

GLOBAL_FLAGS = {'--json', '-q', '--quiet', '-v', '--verbose'}
CUT = {'<', '>', '>>', '|', '||', '&&', ';', '&', '2>&1'}


class Parsed(Exception):
    """raised by the patched parse_args right after a successful parse (nothing after it runs)"""


class Refused(Exception):
    pass


def commands(text):
    """[(line number, command text, inline)] for every `frostline ...` in TEXT: lines of fenced blocks (inline False), and
    inline code spans (inline True: prose may name a command without its operands, so only flags and choices count)"""
    out, fence = [], False
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith('```'):
            fence = not fence
            continue
        if fence:
            s = line.strip()
            for part in re.split(r';\s+|\s&&\s', re.split(r'\s{2,}#|\s#\s', s)[0]):   # `frostline down; frostline up X`
                part = part.strip()
                if part.startswith('frostline ') or part == 'frostline':
                    out.append((n, part, False))
            continue
        for m in re.finditer(r'`(frostline(?: [^`]*)?)`', line):
            out.append((n, m.group(1).strip(), True))
    return out


def tokens(cmd):
    try:
        t = shlex.split(cmd, comments=False)
    except ValueError as e:
        raise Refused('cannot split: %s' % e)
    for i, x in enumerate(t):
        if x in CUT or x.startswith(('<', '>', '2>')):
            t = t[:i]
            break
    t = t[1:]   # 'frostline'
    out, k = [], 0
    device_is_local_option = t[:2] == ['mcp', 'install']
    if t[:1] == ['--context']:   # the Go front takes a saved box's name before the verb only
        t = t[2:]
    while k < len(t):   # global flags are accepted anywhere (frostline_human.strip_global_flags), --device takes a value
        if t[k] in GLOBAL_FLAGS:
            k += 1
            continue
        if not device_is_local_option and t[k] == '--device':
            k += 2
            continue
        if not device_is_local_option and t[k].startswith('--device='):
            k += 1
            continue
        out.append(t[k])
        k += 1
    return out


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CLI:
    """the CLI's parsers, loaded once with a throwaway FROSTLINE_HOME/STATE (nothing is read from or written to a real box)"""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.setdefault('FROSTLINE_HOME', self.tmp.name)
        os.environ.setdefault('FROSTLINE_STATE', self.tmp.name)
        os.environ['FROSTLINE_OUTPUT'] = 'json'
        sys.path.insert(0, str(TOOLS))
        argv0 = sys.argv
        sys.argv = ['frostline', '--help-all']   # build the --help-all options too (they exist; help only hides them)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                core = TOOLS / 'frostline_core.py'
                self.fl = _load('frostline_doccheck', core if core.is_file() else TOOLS / 'frostline.py')
        finally:
            sys.argv = argv0
        self.parser = self.fl.parser()

    def _guarded(self, fn):
        """run FN with every ArgumentParser raising Refused on an error and Parsed after a successful parse"""
        real_parse, real_error = argparse.ArgumentParser.parse_args, argparse.ArgumentParser.error

        def parse_args(p, args=None, namespace=None):
            ns = real_parse(p, args, namespace)
            raise Parsed(ns)

        def error(p, message):
            raise Refused(message)
        argparse.ArgumentParser.parse_args, argparse.ArgumentParser.error = parse_args, error
        self.fl.JsonParser.error = error
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                fn()
        except Parsed:
            return None
        except Refused as e:
            return str(e)
        except SystemExit as e:   # -h/--help, --version
            return None if not e.code else 'exit %s' % e.code
        finally:
            argparse.ArgumentParser.parse_args, argparse.ArgumentParser.error = real_parse, real_error
        return None

    def check(self, toks):
        """None when the CLI accepts TOKS (the words after `frostline`), else why not"""
        if not toks or toks[0] in ('--version', 'version', '--help', '-h', '--help-all'):
            return None
        cmd = toks[0]
        if toks[:2] == ['record', 'analyze']:   # the Go front reads a take itself: its words are go/cli/recordanalyze's
            return _options('record analyze', toks[2:], *RECORD_ANALYZE)
        if cmd in FRONT_ONLY:   # the Go front answers these itself: the Python parser has no grammar for them
            return FRONT_ONLY[cmd](toks[1:])
        if set(toks[1:]) & {'--help', '-h', '--help-all'}:   # help after any verb, anywhere on the line
            toks = [cmd]
            return None if cmd in set(self.parser._subparsers._group_actions[0].choices) | {'setup', 'update', 'exec', 'view', 'mcp'} \
                else 'no such verb: %s' % cmd
        if cmd == 'help':   # answered before the parser: a verb (or alias), time, --all, --json
            import frostline_cliux as CU
            import frostline_skill as SK
            known = set(CU.public_verbs(self.parser)) | set(CU.EXTRA_VERBS) | {'time', 'first-hour', 'loop', '--all', '--json'} | set(SK.GUIDE_TOPICS) | set(SK.GUIDE_ALIASES)
            known.add('team')   # the Go front answers `help team` itself (go/cmd/frostline/helpteam.go)
            bad = [t for t in toks[1:] if t not in known and not t.isupper()]   # VERB is a placeholder
            return 'help does not know %s' % ' '.join(bad) if bad else None
        if cmd == 'setup':
            m = _load('frostline_setup_doccheck', TOOLS / 'frostline_setup.py')
            return self._guarded(lambda: m.main(toks[1:]))
        if cmd == 'update':
            m = _load('frostline_update_doccheck', TOOLS / 'frostline_update.py')
            return self._guarded(lambda: m.main(toks[1:]))
        if cmd == 'exec':
            m = _load('frostline_exec_doccheck', TOOLS / 'frostline_exec.py')
            return self._guarded(lambda: m.parse(toks[1:]))
        if cmd in ('limits', 'usage'):   # kit-shipped extensions (libexec/frostline/frostline-NAME): their own parsers
            m = _load('frostline_%s_doccheck' % cmd, TOOLS / ('frostline_%s.py' % cmd))
            return self._guarded(lambda: m.parser().parse_args(toks[1:]))
        if cmd == 'net' and toks[1:2] == ['forward']:
            # The laptop transport creates and removes listeners: check the documented laptop forms
            # (go/cmd/frostline/forward_context.go forwardUsage).
            words = toks[2:]
            words = [w for w in words if w not in ('--end', '--localhost')]
            while '--to' in words:
                i = words.index('--to')
                if not (i + 1 < len(words) and re.fullmatch(r'[A-Za-z0-9._\[\]:-]+:[0-9]{1,5}', words[i + 1])):
                    return '--to takes localhost:PORT'
                del words[i:i + 2]
            if len(words) == 1 and re.fullmatch(r'([A-Za-z0-9.-]+:)?[0-9]{1,5}', words[0]):
                return None if 1 <= int(words[0].rsplit(':', 1)[-1]) <= 65535 else 'net forward needs a port from 1 to 65535'
            return 'net forward PORT [--to localhost:PORT] [--localhost] [--end]'
        if cmd == 'test' and toks[1:2] == ['xctest'] and '--headless' in toks:   # a logic bundle through exec: its own parser
            m = _load('frostline_exec_doccheck', TOOLS / 'frostline_exec.py')
            return self._guarded(lambda: m.test_main(toks[2:], self.fl))
        if cmd == 'mcp':
            if toks[1:] in ([], ['--connect']):
                return None
            if toks[1:2] == ['install'] and re.fullmatch(
                    r'( --client (claude|codex|cursor)| --device [A-Za-z0-9][A-Za-z0-9-]*| --dry-run| --diff)*', ''.join(' ' + t for t in toks[2:])):
                return None   # go/cli/mcpinstall parses it
            if toks[1:2] == ['skill'] and re.fullmatch(r'( --install| --print| --refresh| --dir \S+)*', ''.join(' ' + t for t in toks[2:])):
                return None   # go/cli/frontdocs parses it
            return 'use mcp --connect, mcp install [--client claude|codex|cursor] [--device NAME] [--dry-run] [--diff] or mcp skill [--install|--refresh|--print] [--dir D]'
        if cmd != 'add':   # lab 4 L4-0224: --force is the CLI's global owner override (add keeps its own --force)
            toks = [t for t in toks if t != '--force']
        toks = [t for t in toks if t != '--solo']   # lab 4 L4-0232: the CLI's global whole-box flag (taken before the parser)
        return self._guarded(lambda: self.parser.parse_args(toks))


def removed_verbs():
    """the verbs this kit removed on purpose (stack/tools/removed_verbs.json)"""
    try:
        return set(json.loads((TOOLS / 'removed_verbs.json').read_text())['verbs'])
    except (OSError, ValueError, KeyError):
        return set()


def missing_docs(docs=CANON_DOCS, names=COMMAND_DOCS, agent=AGENT_DOCS, agent_names=AGENT_NAMES, old=OLD_KIT_DOCS):
    """[(name, problem)]: a doc the kit ships that is not in canon/docs (make_kit stops on it too), or a second copy of the docs
    under stack/kit/docs"""
    out = [(name, 'the kit ships it, but %s is missing' % (d / name)) for d, name in
           [(Path(docs), n) for n in names] + [(Path(agent), n) for n in agent_names] if not (d / name).is_file()]
    for copy in sorted(Path(old).glob('*.md')):
        out.append((copy.name, '%s is a second copy: the kit ships the one in canon/docs (make_kit412.py SHIPPED_DOCS)' % copy))
    return out


_CLI = []
HISTORY_HEADING = re.compile(r'^#{2,3} (?:New in|Known in|Known at|Fixed in)\b')


def history_lines(text):
    """the line numbers of release notes that describe an old release (they keep their history, commands that were removed since)"""
    out, inside = set(), False
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith('## ') or line.startswith('### '):
            inside = bool(HISTORY_HEADING.match(line))
        if inside:
            out.add(n)
    return out


def run(docs_dir=CANON_DOCS, names=COMMAND_DOCS):
    if not _CLI:
        _CLI.append(CLI())   # the parsers are loaded once per process
    cli = _CLI[0]
    rows = []
    for name in names:
        p = Path(docs_dir) / name
        if not p.is_file():
            continue
        text = p.read_text()
        history, removed = history_lines(text), removed_verbs()
        for n, cmd, inline in commands(text):
            try:
                why = cli.check(tokens(cmd))
            except Refused as e:
                why = str(e)
            if why and inline and n in history and cmd.split()[1:2] and cmd.split()[1] in removed:
                why = None   # an old release's note names a command removed since (stack/tools/removed_verbs.json)
            if inline and why and why.startswith('the following arguments are required'):
                why = None   # a command named in prose (`frostline test xctest`), not a command line
            rows.append({'doc': name, 'line': n, 'command': cmd, 'ok': why is None, 'why': why})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(prog='alpha_doc_check.py', description=__doc__.split('\n\n')[0])
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--docs', default=str(CANON_DOCS), help='the docs directory (default: canon/docs, what the kit ships)')
    a = ap.parse_args(argv)
    rows = run(a.docs)
    missing = missing_docs() if Path(a.docs) == CANON_DOCS else []
    if Path(a.docs) == CANON_DOCS:   # the agent cheat sheet and AGENTS.md ship too
        rows += run(AGENT_DOCS, AGENT_NAMES)
        for d, name in [(AGENT_DOCS, n) for n in AGENT_NAMES] + [(CANON_DOCS, n) for n in DOCS]:
            if (d / name).is_file():
                rows += [{'doc': name, 'line': n, 'command': 'internal word: ' + w, 'ok': False,
                          'why': 'a reader outside the project cannot know it'} for n, w in internal_words((d / name).read_text())]
    bad = [r for r in rows if not r['ok']]
    if a.json:
        print(json.dumps({'ok': not bad and not missing, 'checked': len(rows), 'mismatches': bad,
                          'missing': [{'doc': d, 'why': w} for d, w in missing]}))
    else:
        for r in rows:
            print('%s %s:%d  %s%s' % ('ok ' if r['ok'] else 'BAD', r['doc'], r['line'], r['command'],
                                       '' if r['ok'] else '   <- ' + r['why']))
        for d, w in missing:
            print('BAD %s: %s' % (d, w))
        print('%d commands checked, %d mismatches, %d shipped docs missing' % (len(rows), len(bad), len(missing)))
    return 1 if bad or missing else 0


if __name__ == '__main__':
    sys.exit(main())
