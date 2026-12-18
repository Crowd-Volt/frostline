#!/usr/bin/env python3
"""public_guard.py: what a lane may push or post to the public repository. One set of checks with four callers: the pre-push
hook (canon/ci/hooks/pre-push), the gh shim and the sweeper of the ops tree, and anyone by hand.

  public_guard.py [OPTIONS] branch NAME...           branch or tag names
  public_guard.py [OPTIONS] text [--what LABEL] [FILE|-]   PR or issue text, a comment (stdin when no FILE)
  public_guard.py [OPTIONS] commits REV...           every commit `git rev-list REV...` gives: message, author and committer
  public_guard.py [OPTIONS] files [--base REF] [--head REF]   every file version the commits base..head bring (default
                                                     origin/main..HEAD)
  public_guard.py [OPTIONS] pre-push REMOTE URL      git's pre-push protocol on stdin; a push to the ops repository passes

OPTIONS: --words FILE (the private word list; default the ops tree's canon/valtools/common/scrub-words.json next to this
tree), --scanners DIR (the pinned gitleaks and trufflehog), --archive-git DIR and --public-git DIR (the object stores the
private-sha check reads), --ops-git DIR (the ops repository: every path it tracks is ops).

What it refuses:
  - a scrub word of the private list (allows applied as the export applies them), and the export's own secret rules;
  - an address that is not a GitHub noreply, a model vendor's noreply or a reserved domain, in any text;
  - author and committer: a name outside the list's `published` names, an address outside its `published` addresses and
    the model vendors' noreply addresses;
  - a `-by:` trailer other than a model's under its vendor's noreply or a published identity, and any text that still
    reads as one;
  - a private review or note id: SEC-<n>, REV-<n>, a path into the private notes folder (inbox);
  - a 7 to 40 character hex token that names an object in the archive's store and not in the public one;
  - a branch or tag name the export's label rules refuse (with / allowed), with a word, or with a segment that names
    security work;
  - a changed file that is ops (outside the WHITELIST, dropped by the transform, under an ops-only folder or tracked in the
    ops repository), that the export transform would change (public text must be written clean), that the export's changed
    file scan refuses, or a workflow its check 6 refuses; and an added line with a private id or a private sha.

It prints the class of each finding and where it is (line, commit, file), never the matched text.
Exit 0 = nothing found, 1 = a finding, 2 = CANNOT RUN (no word list, no scanners, git cannot answer): never a pass."""

import argparse
import collections
import difflib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
WORDS = 'canon/valtools/common/scrub-words.json'
EMAILS_PATH = 'canon/ci/export/EMAILS-REVIEWED'
FINDINGS_PATH = 'canon/ci/export/FINDINGS-REVIEWED'
WHITELIST_PATH = 'canon/ci/export/WHITELIST'
MSG_PATH = 'COMMIT_MSG.md'   # what text is scanned as: a .md is comment text throughout
ZERO = re.compile(r'0{40}|0{64}')

# The addresses and trailers the export's history rules publish. export_history.py reads these same objects.
NOREPLY = re.compile(r'(?:\d+\+)?([A-Za-z0-9-]+)@users\.noreply\.github\.com')
KEEP_EMAILS = ('noreply@github.com', 'noreply@anthropic.com', 'noreply@openai.com')
# every `<key>-by: Name <address>` line (Co-authored-by, Signed-off-by, Reviewed-by, ...): each names a person or a machine
TRAILER = re.compile(r'(?im)^[ \t]*[a-z][a-z-]*-by[ \t]*:[ \t]*(.*?)[ \t]*<([^<>\n]*)>([^\n]*)\n?')
# what still reads as a trailer key after that pass, anywhere in a line, once the line is folded (by_key_fold): a trailer in
# mid-line, folded, with no address, with a lookalike letter, an NBSP or another colon, `Co_authored_by:`, `-by2:`,
# `-b\u0335y:`. A key of two letters after `-` or `_` reads as `by` when it is `by` in any case or holds a letter outside
# ASCII (a Cyrillic `у`); any punctuation stands for the colon, a `-` only when no word goes on after it (`opened-by-path` is a
# name; `Co-authored-by- lane4` is a key)
BY_KEY = re.compile(r'(?=\w[-_]([^\W\d_]{2})\w*\s*(?:[^\w\s-]|-+(?![\w-])))')   # a lookahead: `Co-authored-by:` holds two keys
# A trailer word, with `by` after it in a shape BY_KEY does not read: joined or after `-`/`_` and no separator
# (`Helped-by lane4`, `Co-authored -by:`, `Co-authored-\nby:`, `Coauthoredby`), or after a space or other non-word run, which may
# hold one line break, and then a separator or a name and an address in `<>` or `()` (`Co-authored by: lane4`,
# `Co-authored.by:`, `Co-authored\nby: lane4`, `Tested by lane4 (lane4@…)`). Prose (`tested by hand`, `stand by:`) has no
# trailer word or no separator after `by`. `Co-authored by <name>` is never prose.
TRAILER_WORD = re.compile(r'(?i)(?<![^\W\d_])(?:co[-_ ]?authored[ \t]+by[ \t]+\w|'
                          r'(?:co[-_ ]?authored|signed[-_ ]?off|reviewed|helped|reported|tested|acked|suggested)'
                          r'(?:[ \t]*[-_][ \t]*\n?[ \t]*by(?![^\W\d_]|-\w)|by(?![^\W\d_])'
                          r'|(?:[^\w\n]+|[^\w\n]*\n[^\w\n]*)by[ \t]*'
                          r'(?:[^\w\s-]|-+(?![\w-])|[ \t]+[^\n<(]*(?:<[^>\n]*>|\([^()\n]*@[^()\n]*\)))))')
# (a model's whole name, the vendor's own noreply): a name with more in it (`Claude on <a box>`) is not a model's
AGENTS = ((re.compile(r'claude(?: (?:opus|sonnet|haiku|fable))?(?: \d+(?:\.\d+)*)?'), 'noreply@anthropic.com'),
          (re.compile(r'gpt-\d+(?:\.\d+)*(?: sol)?'), 'noreply@openai.com'))

# A private review or note: its id, or a path into the notes folder. Upper-case SEC- before a word is a review's name too.
PRIVATE_IDS = (('sec', re.compile(r'(?<![A-Za-z0-9])(?:(?i:sec)-\d+|SEC-[A-Za-z][A-Za-z0-9]*)')),
               ('rev', re.compile(r'(?i)(?<![a-z0-9])rev-\d+')),
               ('inbox', re.compile(r'(?i)(?<![a-z0-9_.-])inbox[/]')))
HEX = re.compile(r'(?<![0-9A-Za-z_])[0-9a-fA-F]{7,40}(?![0-9A-Za-z_])')
# a branch segment, split at - _ . +, that names security work: a public branch announces what it fixes before the release
SECURITY_SEGMENT = re.compile(r'(?i)t?sec|security|vulns?|vulnerabilit(?:y|ies)|cve\d*|exploits?|leaks?|leaky|poc|'
                              r'advisor(?:y|ies)|ghsa\w*')
LABEL_SEGMENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,63}')   # export.check_label's rule, for each part between slashes
OPS_REPO = re.compile(r'(?i)(?:^|[/:])frostline-ops(?:\.git)?/?$')


class CannotRun(Exception):
    found = ()   # what was found before the guard stopped: printed too, the result is still CANNOT RUN


Finding = collections.namedtuple('Finding', 'cls where')


def _load(name, path):
    if not path.is_file():
        raise CannotRun('%s is not in this tree' % path.name)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def by_key_fold(ln):
    """LN as BY_KEY reads it: compatibility forms folded, format characters (zero-width space and joiner, soft hyphen) and
    combining marks taken out, and every dash (Pd, the minus sign) a `-`. An HTML colon (`&#58;`) needs nothing: its `&` is
    the punctuation BY_KEY reads"""
    t = unicodedata.normalize('NFKD', ln)
    t = ''.join('-' if unicodedata.category(c) == 'Pd' or c in '\u2212\u2043' else c for c in t
                if unicodedata.category(c) not in ('Cf', 'Mn'))
    return unicodedata.normalize('NFKC', t)


def by_key_line(text, kept):
    """The line number of the first line (other than a trailer KEPT(match) keeps) that still holds a `-by:` key once folded,
    or of a trailer word with `by` in the text of those lines (soft line breaks, `=` at a line's end, joined); None when none"""
    left, at = [], []
    for n, ln in enumerate(text.split('\n'), 1):
        mo = TRAILER.match(ln)
        if mo and kept(mo):
            continue
        ln = by_key_fold(ln)
        if any(k.group(1).lower() == 'by' or not k.group(1).isascii() for k in BY_KEY.finditer(ln)):
            return n
        left.append(ln)
        at.append(n)
    joined = '\n'.join(left)
    m = TRAILER_WORD.search(re.sub(r'=\n', '', joined))
    if not m:
        return None
    return at[min(joined[:m.start()].count('\n'), len(at) - 1)] if at else 1


def line_of(text, at):
    return text.count('\n', 0, at) + 1


def git_env():
    """the environment for git: nothing a caller set for git (GIT_DIR, GIT_INDEX_FILE, GIT_CONFIG_*, ...) reaches it"""
    return {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}


class Git:
    def __init__(self, git_dir):
        self.dir = str(git_dir)

    def run(self, *args, inp=None, check=True):
        r = subprocess.run(['git', '--git-dir', self.dir, '-c', 'core.quotepath=off', *args], input=inp, capture_output=True,
                           env=git_env())
        if check and r.returncode:
            raise CannotRun('git %s: %s' % (args[0], r.stderr.decode('utf-8', 'replace').strip()[:200]))
        return r

    def out(self, *args):
        return self.run(*args).stdout.decode('utf-8', 'surrogateescape')

    def blob(self, sha):
        return self.run('cat-file', 'blob', sha).stdout

    def show(self, rev, path):
        r = self.run('cat-file', 'blob', '%s:%s' % (rev, path), check=False)
        return r.stdout if r.returncode == 0 else None

    def batch_check(self, names):
        """{name: (oid, type)} for each name that resolves, 'ambiguous' for one that names more than one object"""
        if not names:
            return {}
        r = self.run('cat-file', '--batch-check=%(objectname) %(objecttype)', inp=''.join(n + '\n' for n in names).encode())
        got = {}
        for name, line in zip(names, r.stdout.decode().splitlines()):
            parts = line.split()
            if len(parts) == 2 and parts[1] in ('missing', 'ambiguous'):
                if parts[1] == 'ambiguous':
                    got[name] = 'ambiguous'
                continue
            if len(parts) == 2:
                got[name] = (parts[0], parts[1])
        return got

    def remotes(self):
        """{name: url} of every remote this store names"""
        r = self.run('config', '--get-regexp', r'^remote\..*\.url$', check=False)
        out = {}
        for line in r.stdout.decode('utf-8', 'replace').splitlines():
            key, _, url = line.partition(' ')
            out[key[len('remote.'):-len('.url')]] = url
        return out


def git_dir_of(path):
    """the git dir of the work tree or store at PATH: a linked worktree's own (its HEAD is that tree's, its objects and refs
    the clone's), never the clone's common dir, whose HEAD is another tree's"""
    r = subprocess.run(['git', '-C', str(path), 'rev-parse', '--absolute-git-dir'], capture_output=True, env=git_env())
    if r.returncode:
        raise CannotRun('%s is not in a git repository' % path)
    return r.stdout.decode().strip()


class Guard:
    def __init__(self, words=None, repo=REPO, scanners=False, archive_git=None, public_git=None, ops_git=None, git_dir=None):
        """WORDS: the private word list (CANNOT RUN without it). REPO: the work tree whose export inputs (EMAILS-REVIEWED,
        FINDINGS-REVIEWED, WHITELIST) are read when a commit does not carry them. SCANNERS: the folder of the pinned
        gitleaks and trufflehog, None for none, False for the user's cache (filled on first use). GIT_DIR: the store the
        commits and files come from (default REPO's). ARCHIVE_GIT, PUBLIC_GIT: the stores the private-sha check reads
        (default the commits' store for both; then a commit is public when a remote of the public repository holds it).
        OPS_GIT: the ops repository's store, when there is one."""
        self.repo = Path(repo)
        self.X = _load('export_for_public_guard', HERE / 'export.py')
        self.sc = self.X.load_scrub()
        words = Path(words) if words else self.repo / WORDS
        try:
            doc, (self.kinds, self.rx) = self.sc.load_words(words)
        except self.sc.CannotRun as e:
            raise CannotRun(str(e)) from None
        self.words = words
        pub = doc.get('published') or {}
        self.names = frozenset(pub.get('names') or ())
        self.emails = frozenset(e.lower() for e in pub.get('emails') or ())
        self.public_repo = (pub.get('repository') or '').strip().lower()
        if not self.names or not self.emails or not re.fullmatch(r'[\w.-]+/[\w.-]+', self.public_repo):
            raise CannotRun('%s has no `published` names, emails and repository (the identities a public commit may carry, '
                            'and the public repository as OWNER/NAME)' % words)
        try:
            self.spec = self.X.load_spec(str(words))
        except self.X.Refuse as e:
            raise CannotRun(str(e)) from None
        self.git = Git(git_dir or archive_git or git_dir_of(self.repo))
        self.archive = Git(archive_git) if archive_git else self.git
        self.public = Git(public_git) if public_git else None
        self.ops = Git(ops_git) if ops_git else None
        self.scanners = scanners
        emails = self.repo / EMAILS_PATH
        self.reviewed_emails = self.X.parse_emails(emails.read_text()) if emails.is_file() else (frozenset(), frozenset())
        self._public_refs = None

    def is_public_url(self, url):
        """URL names the public repository (the word list's `published` repository, as https or ssh), never another"""
        u = url.strip().rstrip('/')
        return bool(re.search(r'(?i)github\.com[/:]%s(?:\.git)?$' % re.escape(self.public_repo), u))

    # ------------------------------------------------------------------------------------------------------------ text

    def ok_address(self, addr):
        a = addr.lower()
        return bool(NOREPLY.fullmatch(a)) or a in KEEP_EMAILS or self.X.is_reserved(a.rsplit('@', 1)[-1])

    def kept_trailer(self, mo):
        """a trailer that may be published: a model under its vendor's noreply, or a published name under a published address,
        and nothing after the address on its line"""
        name, addr = mo.group(1).strip(), mo.group(2).strip().lower()
        if mo.group(3).strip():
            return False
        return any(p.fullmatch(name.lower()) and addr == e for p, e in AGENTS) or (name in self.names and addr in self.emails)

    def masked(self, data):
        """DATA as the word scan reads it: the allows applied as in a commit message, and each publishable address (a noreply,
        a reserved domain) replaced by a reserved one"""
        data = self.spec.mask(data, MSG_PATH)
        return self.X.EMAIL.sub(lambda mo: b'kept@address.invalid' if self.ok_address(mo.group(0).decode('utf-8', 'replace'))
                                else mo.group(0), data)

    def words_in(self, data):
        """[(kind, offset in the masked bytes)] of every word in DATA"""
        return [(self.kinds[int(m.lastgroup[1:])], m.start()) for m in self.rx.finditer(self.masked(data))]

    def text(self, text, where, private_shas=True):
        """[Finding] in TEXT (a PR title or body, a comment, a commit message). WHERE names it in the output."""
        out = []
        data = text.encode('utf-8', 'surrogateescape')
        masked = self.masked(data)
        for kind, at in self.words_in(data):
            out.append(Finding('word:' + kind, '%s line %d' % (where, masked.count(b'\n', 0, at) + 1)))
        for f in self.X.own_scan({MSG_PATH: masked}, self.reviewed_emails):
            out.append(Finding('secret:' + f['rule'], '%s line %s' % (where, f['line'])))
        for mo in TRAILER.finditer(text):
            if not self.kept_trailer(mo):
                out.append(Finding('trailer', '%s line %d' % (where, line_of(text, mo.start()))))
        n = by_key_line(text, lambda mo: True)   # the trailers themselves are judged above
        if n:
            out.append(Finding('trailer-word', '%s line %d' % (where, n)))
        out += self.ids(text, where, private_shas)
        return sorted(set(out), key=lambda f: (f.where, f.cls))

    def ids(self, text, where, private_shas=True, lines=None):
        """private ids and private shas in TEXT; LINES: report line numbers from this list (the added lines of a file)"""
        out = []

        def at(pos):
            n = line_of(text, pos)
            return '%s line %d' % (where, lines[n - 1] if lines else n)
        for name, rx in PRIVATE_IDS:
            out += [Finding('private-id:' + name, at(m.start())) for m in rx.finditer(text)]
        if private_shas:
            tokens = [(m.start(), m.group(0).lower()) for m in HEX.finditer(text)]
            private = self.private_shas(sorted({t for _, t in tokens}))
            out += [Finding('private-sha', at(pos)) for pos, t in tokens if t in private]
        return out

    def public_refs(self):
        """the remote-tracking refs of every remote of the commits' store that is the public repository"""
        if self._public_refs is None:
            names = [n for n, u in self.archive.remotes().items() if self.is_public_url(u)]
            self._public_refs = ['refs/remotes/%s/' % n for n in names]
        return self._public_refs

    def private_shas(self, tokens):
        """the TOKENS (lower-case hex) that name an object in the archive's store and none the public repository holds"""
        found = self.archive.batch_check(tokens)
        if not found:
            return set()
        private = set()
        if self.public is not None:
            there = self.public.batch_check(sorted(found))
            return {t for t in found if t not in there}
        refs = self.public_refs()
        for t, got in found.items():
            if got == 'ambiguous' or got[1] not in ('commit', 'tag') or not refs:
                private.add(t)   # a blob or tree in a store that holds both is not provably public: the stricter answer
                continue
            r = self.archive.run('for-each-ref', '--count=1', '--contains', got[0], *refs, check=False)
            if r.returncode or not r.stdout.strip():
                private.add(t)
        return private

    # --------------------------------------------------------------------------------------------------------- branches

    def branch(self, name, where=None):
        """[Finding] for a branch or tag NAME (refs/heads/ and refs/tags/ taken off)"""
        where = where or 'branch'
        out = []
        short = re.sub(r'^refs/(?:heads|tags)/', '', name)
        parts = short.split('/')
        if re.fullmatch(r'[0-9a-fA-F]{7,40}', short.replace('/', '')):
            out.append(Finding('branch:commit-id', where))
        for i, part in enumerate(parts, 1):
            if not LABEL_SEGMENT.fullmatch(part):
                out.append(Finding('branch:shape', '%s segment %d' % (where, i)))
            if any(SECURITY_SEGMENT.fullmatch(t) for t in re.split(r'[-_.+]', part) if t):
                out.append(Finding('branch:security', '%s segment %d' % (where, i)))
        for kind, _ in self.words_in(short.encode('utf-8', 'surrogateescape')):
            out.append(Finding('word:' + kind, where))
        for f in self.ids(short.replace('/', ' '), where):
            out.append(Finding(f.cls, where))
        return sorted(set(out))

    # ---------------------------------------------------------------------------------------------------------- commits

    def commit(self, sha):
        """[Finding] for one commit: its message, and the names and addresses of its author and committer"""
        short = sha[:12]
        raw = self.git.out('log', '-1', '--format=%an%x00%ae%x00%cn%x00%ce%x00%B', sha)
        an, ae, cn, ce, msg = raw.split('\0', 4)
        out = []
        for role, name, addr in (('author', an, ae), ('committer', cn, ce)):
            if name not in self.names:
                out.append(Finding('identity:%s-name' % role, 'commit %s' % short))
            if addr.lower() not in self.emails and addr.lower() not in KEEP_EMAILS:
                out.append(Finding('identity:%s-email' % role, 'commit %s' % short))
        return out + self.text(msg.rstrip('\n'), 'commit %s message' % short)

    def rev_list(self, *revs):
        r = self.git.out('rev-list', '--topo-order', '--reverse', *revs, '--')
        return [c for c in r.split() if c]

    # ------------------------------------------------------------------------------------------------------------ files

    def versions(self, commits):
        """{path: [(blob, mode, the blob it replaced or None)]} every file version COMMITS bring, in order, deletions left out"""
        out = collections.defaultdict(list)
        for c in commits:
            parents = self.git.out('rev-list', '--parents', '-n', '1', c).split()[1:]
            args = ['diff-tree', '-r', '-z', '--no-renames', '--raw', '--full-index']
            raw = self.git.run(*args, *(parents[:1] or ['--root']), c).stdout.decode('utf-8', 'surrogateescape')
            fields = raw.split('\0')
            i = 0
            while i < len(fields) - 1:
                meta = fields[i]
                if not meta.startswith(':'):
                    i += 1
                    continue
                _om, nm, osha, nsha, status = meta[1:].split()
                path = fields[i + 1]
                i += 2
                if status.startswith('D'):
                    continue
                seen = [b for b, _, _ in out[path]]
                if nsha not in seen:
                    out[path].append((nsha, nm, None if ZERO.fullmatch(osha) else osha))
        return out

    def ops_rules(self, head):
        """-> is_ops(path): a path the public tree never holds, by the rules at HEAD"""
        whitelist = self.git.show(head, WHITELIST_PATH)
        try:
            rules = self.X.parse_whitelist(whitelist.decode()) if whitelist is not None else None
        except self.X.Refuse as e:
            raise CannotRun('the WHITELIST at the pushed commit: %s' % e) from None
        ops_paths = frozenset()
        if self.ops is not None:
            ops_paths = frozenset(p for p in self.ops.out('ls-tree', '-r', '-z', '--name-only', 'HEAD').split('\0') if p)

        def is_ops(path):
            if self.X.never_exported(path) or path in ops_paths:
                return True
            if any(self.X.covers(g, path) for g, _ in self.spec.drop):
                return True
            return rules is not None and not any(self.X.covers(r, path) for r in rules)
        return is_ops

    def reviewed_input(self, head, path):
        got = self.git.show(head, path)
        if got is None and (self.repo / path).is_file():
            got = (self.repo / path).read_bytes()
        return got or b''

    def files(self, commits, head):
        """[Finding] for every file version COMMITS bring, judged by the rules at HEAD"""
        versions = self.versions(commits)
        if not versions:
            return []
        is_ops = self.ops_rules(head)
        tracked = frozenset(p for p in self.git.out('ls-tree', '-r', '-z', '--name-only', head).split('\0') if p)
        order = sorted(versions)
        out, scan = [], []

        def name(path):
            """PATH as printed: a path that itself holds a word is named by its place in the list"""
            return 'changed file %d (its path holds a word)' % (order.index(path) + 1) if self.rx.search(
                self.spec.mask(path.encode('utf-8', 'surrogateescape'), path)) else path
        # what the export writes into the public tree itself (its record, and suites.json's public section): public, never ops
        generated = (self.X.MANIFEST, self.X.SERIES_AT_PATH, self.X.SUITES_PATH)
        for path in order:
            if path in generated:
                scan += [(path, mode, self.git.blob(blob)) for blob, mode, _ in versions[path] if mode not in ('120000', '160000')]
                continue
            if is_ops(path):
                out.append(Finding('ops-path', name(path)))
                continue
            for blob, mode, before in versions[path]:
                if mode in ('120000', '160000'):
                    out.append(Finding('file:link-or-submodule', name(path)))
                    continue
                data = self.git.blob(blob)
                out += self.converged(path, mode, data, tracked, name(path))
                out += [Finding('workflow:' + reason(f['what']), '%s line %s' % (name(path), f.get('line', '?')))
                        for f in self.X.check_workflows({path: data})['findings']]
                old = self.git.blob(before) if before else b''
                added, numbers = added_lines(old, data)
                if b'\0' not in data:
                    out += self.ids('\n'.join(added), name(path), lines=numbers)
                scan.append((path, mode, data))
        try:
            out += self.scan(scan, head, name)
        except CannotRun as e:
            e.found = sorted(set(out) | set(e.found), key=lambda f: (f.where, f.cls))
            raise
        return sorted(set(out), key=lambda f: (f.where, f.cls))

    def converged(self, path, mode, data, tracked, shown):
        """the export transform is the identity on a public file: public text is written clean, never cleaned on the way out"""
        try:
            got, _src, _gen, _res = self.X.transform_files({path: (mode, data)}, {}, self.spec, tracked)
        except self.X.Refuse:
            return [Finding('transform:refused', shown)]
        if list(got) != [path]:
            return [Finding('transform:path', shown)]
        new = got[path][1]
        if new == data:
            return []
        a, b = data.split(b'\n'), new.split(b'\n')
        first = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        return [Finding('transform:text', '%s line %d' % (shown, first + 1))]

    def scan(self, versions, head, name):
        """the export's changed-file scan (export_changed_scan.findings) over VERSIONS, each path's versions in turn"""
        if not versions:
            return []
        S = _load('export_changed_scan_for_public_guard', HERE / 'export_changed_scan.py')
        scanners = S.scanners_dir(self.X) if self.scanners is False else self.scanners
        batches = []
        for path, mode, data in versions:
            for b in batches:
                if path not in b:
                    b[path] = (mode, data)
                    break
            else:
                batches.append({path: (mode, data)})
        out = []
        for batch in batches:
            with tempfile.TemporaryDirectory(prefix='public-guard-') as tmp:
                root = Path(tmp)
                lines = []
                for path, (mode, data) in batch.items():
                    if any(c in path for c in '*?[\\') or path.startswith(('/', './')):
                        out.append(Finding('file:path-shape', name(path)))
                        continue
                    f = root / path
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(data)
                    if mode == '100755':
                        f.chmod(0o755)
                    lines.append(path)
                for p in (FINDINGS_PATH, EMAILS_PATH):
                    (root / p).parent.mkdir(parents=True, exist_ok=True)
                    (root / p).write_bytes(self.reviewed_input(head, p))
                (root / WHITELIST_PATH).write_text(''.join(p + '\n' for p in lines))
                (root / S.WORDS).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.words, root / S.WORDS)
                notrun = []
                try:
                    found = S.findings(root, lines, self.X, scanners, notrun)
                except self.X.Refuse:
                    raise CannotRun('the export scan refused its inputs') from None
                if notrun:
                    raise CannotRun('%s not run (python3 canon/ci/export_changed_scan.py --install-scanners)' % ' and '.join(
                        sorted(set(notrun))))
                out += [Finding('file:' + f['rule'], '%s line %s' % (name(f['path']), f.get('line', '?'))) for f in found]
        return out

    # --------------------------------------------------------------------------------------------------------- pre-push

    def push(self, remote, url, lines):
        """[Finding] for git's pre-push lines (`<local ref> <local sha> <remote ref> <remote sha>`) to REMOTE at URL"""
        known = self.git.remotes()
        tracking = []
        names = [remote] if remote in known else [n for n, u in known.items() if u == url]
        for n in names:
            tracking.append('--remotes=%s' % n)
        out, cannot = [], None
        for n, ln in enumerate(lines, 1):
            parts = ln.split()
            if len(parts) != 4:
                raise CannotRun('pre-push line %d is not `<local ref> <local sha> <remote ref> <remote sha>`' % n)
            _lref, lsha, rref, rsha = parts
            if ZERO.fullmatch(lsha):
                continue   # a delete
            out += self.branch(rref, 'pushed ref %d' % n)
            nots = ['--not', *tracking] + ([rsha] if not ZERO.fullmatch(rsha) and self.git.batch_check([rsha]) else [])
            commits = self.rev_list(lsha, *nots) if len(nots) > 1 else self.rev_list(lsha)
            for c in commits:
                out += self.commit(c)
            try:
                out += self.files(commits, lsha)
            except CannotRun as e:
                out += e.found
                cannot = cannot or e
        out = sorted(set(out), key=lambda f: (f.where, f.cls))
        if cannot:
            cannot.found = out
            raise cannot
        return out


def added_lines(old, new):
    """(the lines NEW adds to OLD as text, their line numbers in NEW)"""
    a = old.decode('utf-8', 'replace').split('\n')
    b = new.decode('utf-8', 'replace').split('\n')
    added, numbers = [], []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ('replace', 'insert'):
            added += b[j1:j2]
            numbers += range(j1 + 1, j2 + 1)
    return added, numbers


def reason(what):
    """a workflow finding's kind, never its value"""
    for key in ('runs-on', 'pull_request_target', 'workflow_run', 'self-hosted', 'permission'):
        if key in what:
            return key.replace('_', '-')
    return 'other'


def report(findings, out=None):
    out = out or sys.stdout
    for f in findings:
        print('PUBLIC GUARD FINDING %s %s' % (f.cls, f.where), file=out)
    if findings:
        print('PUBLIC GUARD FAIL %d finding(s): change the text and try again (classes: %s)' % (
            len(findings), ' '.join(sorted({f.cls for f in findings}))), file=out)
        return 1
    print('PUBLIC GUARD PASS', file=out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--words', help='the private word list (default: %s in the tree)' % WORDS)
    ap.add_argument('--scanners', help='the folder of the pinned gitleaks and trufflehog (default: the user cache)')
    ap.add_argument('--archive-git')
    ap.add_argument('--public-git')
    ap.add_argument('--ops-git')
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('branch')
    b.add_argument('names', nargs='+')
    t = sub.add_parser('text')
    t.add_argument('--what', default='text')
    t.add_argument('file', nargs='?', default='-')
    c = sub.add_parser('commits')
    c.add_argument('revs', nargs='+')
    f = sub.add_parser('files')
    f.add_argument('--base', default='origin/main')
    f.add_argument('--head', default='HEAD')
    p = sub.add_parser('pre-push')
    p.add_argument('remote')
    p.add_argument('url')
    a = ap.parse_args(argv)
    if a.cmd == 'pre-push' and OPS_REPO.search(a.url.strip()):
        print('PUBLIC GUARD PASS (a push to the ops repository)')
        return 0
    try:
        g = Guard(a.words, REPO, a.scanners if a.scanners is not None else False, a.archive_git, a.public_git, a.ops_git,
                  git_dir_of(Path.cwd()) if a.cmd in ('commits', 'files', 'pre-push') else None)
        if a.cmd == 'branch':
            found = [x for n in a.names for x in g.branch(n, 'name %d' % (a.names.index(n) + 1))]
        elif a.cmd == 'text':
            raw = sys.stdin.buffer.read() if a.file == '-' else Path(a.file).read_bytes()
            found = g.text(raw.decode('utf-8', 'surrogateescape'), a.what)
        elif a.cmd == 'commits':
            found = [x for cm in g.rev_list(*a.revs) for x in g.commit(cm)]
        elif a.cmd == 'files':
            head = g.git.out('rev-parse', '--verify', a.head + '^{commit}').strip()
            found = g.files(g.rev_list(head, '--not', a.base), head)
        else:
            found = g.push(a.remote, a.url, sys.stdin.read().splitlines())
    except (CannotRun, OSError, UnicodeDecodeError) as e:
        for f in getattr(e, 'found', ()):
            print('PUBLIC GUARD FINDING %s %s' % (f.cls, f.where))
        print('PUBLIC GUARD CANNOT RUN: %s' % str(e)[:300])
        return 2
    return report(found)


if __name__ == '__main__':
    sys.exit(main())
