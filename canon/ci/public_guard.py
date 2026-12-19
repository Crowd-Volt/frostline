#!/usr/bin/env python3
"""public_guard.py: what a lane may push or post to the public repository. One set of checks with four callers: the pre-push
hook (canon/ci/hooks/pre-push), the gh shim and the sweeper of the ops tree, and anyone by hand.

It runs only from its pinned install (canon/valtools/public-guard/install.py writes it from main's blobs, outside every work
tree): the code, the word list, the WHITELIST and the reviewed lists it judges by are never the lane's own, so no edit and no
pushed commit changes what that same push is judged by. A push that changes one of them is refused (`guard-input`) until root
has read that version (a `<path> <blob>` line in the install's GUARD-CHANGES-REVIEWED). A live install is root's: every file
must match the blob id its record names, and no file or folder up to / may be writable by anyone but root (CANNOT RUN
otherwise). Root ownership is there against accidental edits: it stops accidents, not a determined local user (the user who
runs the lanes can sudo). Git is /usr/bin/git, never one from PATH. A rehearsal install says REHEARSAL on every run. Git reads objects with no replace refs (a refs/replace/* twin
is never what a push sends). Lanes reach it through install.py's stubs, <base>/hooks/pre-push and <base>/bin/gh, which
never move and fail when the install is missing.

  public_guard.py [OPTIONS] branch NAME...           branch or tag names
  public_guard.py [OPTIONS] text [--what LABEL] [--title TITLE] [FILE|-]...   PR or issue text, a comment (stdin when no
                                                     FILE); `--text` is the same verb. Run it on any text a tool posts
                                                     without the gh shim.
  public_guard.py [OPTIONS] commits REV...           every commit `git rev-list REV...` gives: message, author and committer
  public_guard.py [OPTIONS] files [--base REF] [--head REF]   every file version the commits base..head bring (default
                                                     origin/main..HEAD)
  public_guard.py [OPTIONS] pre-push REMOTE URL      git's pre-push protocol on stdin; a push to the ops repository
                                                     (`published.ops_repository`, its exact GitHub URL) passes

OPTIONS: --words FILE (the private word list; default the install's canon/valtools/common/scrub-words.json), --scanners DIR
(the pinned gitleaks and trufflehog), --archive-git DIR and --public-git DIR (the object stores the private-sha check reads),
--ops-git DIR (the ops repository: every path it tracks is ops).

What is public is what a fresh fetch of the public repository's main holds (into refs/public-guard/ of the store), never a
remote-tracking ref the lane's store keeps: a push is read from public main up, whatever the remote holds under its name.

What it refuses:
  - a scrub word of the private list (allows applied as the export applies them), also before `@` in an address, and the
    export's own secret rules;
  - an address that is not a GitHub noreply, a model vendor's noreply or a reserved domain, in any text;
  - author, committer and tagger: a name outside the list's `published` names, an address outside its `published`
    addresses and the model vendors' noreply addresses;
  - a `-by:` trailer other than a model's under its vendor's noreply or a published identity, and any text that still
    reads as one; a `Co-authored-by:` may also name an outside contributor under a GitHub noreply address
    (`<id>+<login>@...`) or under an address a commit of public main or of a public pull request already carries;
  - a private review or note id: SEC-<n>, REV-<n>, a path into the private notes folder (inbox);
  - a 7 to 40 character hex token that names an object in the archive's store and not in public main;
  - a branch or tag name the export's label rules refuse (with / allowed), with a word, or with a segment that names
    security work; a pushed ref that is not a commit or an annotated tag of one (a blob, a tree);
  - an annotated tag's message like a commit message;
  - a changed file that is ops (outside the WHITELIST, dropped by the transform, under an ops-only folder or tracked in the
    ops repository), that the export transform would change (public text must be written clean), that the export's changed
    file scan refuses, a binary whose format FORMATS-ALLOWED does not pin, or a workflow its check 6 refuses; an added
    line with a private id or a private sha; a binary or UTF-16 file read whole for ids and shas (UTF-16 for words too).

It prints the class of each finding and where it is (line, commit, file), never the matched text, and names a path that
holds a word, an id or a hex token by its place in the list.
Exit 0 = nothing found, 1 = a finding, 2 = CANNOT RUN (no install, no word list, no scanners, git cannot answer or the
fresh fetch fails, any internal error): never a pass."""

import argparse
import collections
import difflib
import hashlib
import importlib.util
import json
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
FORMATS_PATH = 'canon/ci/export/FORMATS-ALLOWED'
# The guard runs only from its pinned install (canon/valtools/public-guard/install.py writes it from main's blobs), never from a
# lane's work tree: an edit there, committed or not, would change what the edit itself is judged by.
INSTALL_MARK = 'PUBLIC-GUARD-INSTALL.json'
REVIEWED_CHANGES = 'GUARD-CHANGES-REVIEWED'   # in the install: `<path> <blob>` lines root has read
# what the guard runs and judges by: a push that changes one is refused unless root has read that version
GUARD_INPUTS = ('canon/ci/public_guard.py', 'canon/ci/export.py', 'canon/ci/scrub_check.py', 'canon/ci/export_changed_scan.py',
                'canon/ci/export/SCANNERS.json', WHITELIST_PATH, FINDINGS_PATH, EMAILS_PATH, FORMATS_PATH, WORDS)
GUARD_FOLDERS = ('canon/ci/hooks/', 'canon/valtools/public-guard/')
# What is public is what a fresh fetch of the public repository holds, never a remote-tracking ref of the lane's store (stale,
# or another repository's under the same remote name). Main for commits and shas; pull request heads for co-author addresses.
FRESH_MAIN = 'refs/public-guard/main'
FRESH_PULLS = 'refs/public-guard/pull/'
GIT_TIMEOUT = 300        # s: a git call that has not answered by then is CANNOT RUN, never a hang the lane gets round
MAX_COMMITS = 5000       # commits one push may bring past public main: more is a history the hook does not walk
MSG_PATH = 'COMMIT_MSG.md'   # what text is scanned as: a .md is comment text throughout
ZERO = re.compile(r'0{40}|0{64}')

# The addresses and trailers the export's history rules publish. export_history.py reads these same objects.
NOREPLY = re.compile(r'(?:\d+\+)?([A-Za-z0-9-]+)@users\.noreply\.github\.com')
# a contributor's GitHub noreply address in its current form, `<id>+<login>@users.noreply.github.com`: a co-author may be named
# under it (the account id ties it to one account; the old form without an id does not)
NOREPLY_ID = re.compile(r'\d+\+[A-Za-z0-9-]+@users\.noreply\.github\.com')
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
# a GitHub repository URL as git and gh write it: https (a user before the host allowed), ssh, scp form
GITHUB_URL = re.compile(r'(?i)(?:https://(?:[^@/\s]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)'
                        r'([\w.-]+/[\w.-]+?)(?:\.git)?/?')
SHA = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')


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


GIT = '/usr/bin/git'   # never git from PATH: the gh shim runs with its caller's PATH


def git_env():
    """the environment for git: nothing a caller set for git (GIT_DIR, GIT_INDEX_FILE, GIT_CONFIG_*, ...) reaches it, and no
    replace ref or graft changes what an object reads as (pack transfer sends the object itself, never its refs/replace/*
    twin, and never an info/grafts line, so the guard reads what is sent)"""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_NO_REPLACE_OBJECTS'] = '1'
    env['GIT_GRAFT_FILE'] = '/nonexistent'
    return env


class Git:
    def __init__(self, git_dir):
        self.dir = str(git_dir)

    def run(self, *args, inp=None, check=True, timeout=GIT_TIMEOUT):
        try:
            r = subprocess.run([GIT, '--git-dir', self.dir, '-c', 'core.quotepath=off', *args], input=inp, capture_output=True,
                               env=git_env(), timeout=timeout)
        except subprocess.TimeoutExpired:
            raise CannotRun('git %s: no answer in %d s' % (args[0], timeout)) from None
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


ROOT_UID = 0   # who owns a live install; a test names its own uid
REHEARSAL = 'PUBLIC GUARD REHEARSAL: a trial install (install.py --rehearsal); it is not the live guard'


def blob_id(data, size):
    """git's object id of DATA as a blob: sha1, or sha256 for a 64-character id"""
    return (hashlib.sha1 if size == 40 else hashlib.sha256)(b'blob %d\0' % len(data) + data).hexdigest()


def require_install(tree):
    """-> the install's mark. CANNOT RUN unless TREE is the guard's pinned install: its mark, no git work tree around it, every
    file the mark lists present as a regular file with the blob id the mark records (an edited install is
    refused, never run), and, unless the mark says rehearsal, every file and every folder up to / owned by root and writable
    by no one else. That ownership is there against accidental edits: it stops accidents, not a determined local user (the
    user who runs the lanes can sudo)."""
    tree = Path(tree)
    if not (tree / INSTALL_MARK).is_file():
        raise CannotRun('the guard runs only from its pinned install, never from a work tree '
                        '(canon/valtools/public-guard/install.py writes it)')
    r = subprocess.run([GIT, '-C', str(tree), 'rev-parse', '--is-inside-work-tree'], capture_output=True, env=git_env(),
                       timeout=GIT_TIMEOUT)
    if r.returncode == 0 and r.stdout.strip() == b'true':
        raise CannotRun('the pinned install is inside a git work tree')
    info = install_info(tree)
    files = info.get('files')
    if not isinstance(files, dict) or not files:
        raise CannotRun('the install record lists no files: reinstall (install.py)')
    checked = [tree / INSTALL_MARK] + ([tree / REVIEWED_CHANGES] if (tree / REVIEWED_CHANGES).exists() else [])
    for rel, blob in sorted(files.items()):
        parts = rel.split('/') if isinstance(rel, str) else ['']
        if not isinstance(blob, str) or not SHA.fullmatch(blob) or any(x in ('', '.', '..') for x in parts):
            raise CannotRun('the install record is malformed: reinstall (install.py)')
        f = tree / rel
        if f.is_symlink() or not f.is_file():
            raise CannotRun('installed file %s is missing or not a regular file: reinstall (install.py)' % rel)
        if blob_id(f.read_bytes(), len(blob)) != blob:
            raise CannotRun('installed file %s differs from the install record: reinstall (install.py), never edit the install' % rel)
        checked.append(f)
    if info.get('rehearsal') is True:
        return info
    seen = set()
    for f in checked:
        for p in [f, *f.parents]:
            if p in seen:
                continue
            seen.add(p)
            st = os.lstat(p)
            if st.st_uid != ROOT_UID or st.st_mode & 0o022:
                raise CannotRun('%s can be changed by someone other than root: a live install is written by root '
                                '(sudo install.py), with no group or other write' % p)
    return info


def is_rehearsal(info):
    """the mark says rehearsal, or "public main" is read from anywhere but GitHub"""
    url = info.get('public_url')
    return info.get('rehearsal') is not False or (url is not None and not GITHUB_URL.fullmatch(str(url)))


def install_info(tree):
    """the install's mark: {} when absent or unreadable"""
    try:
        got = json.loads((Path(tree) / INSTALL_MARK).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def as_text(data):
    """(DATA as text for the id and sha checks, how it was read): UTF-16 by its byte order mark or its NULs, else UTF-8, and
    a binary as Latin-1 so every byte is a character"""
    if data[:2] in (b'\xff\xfe', b'\xfe\xff'):
        return data.decode('utf-16', 'replace'), 'utf-16'
    sample = data[:4096]
    if len(sample) >= 4 and sample.count(b'\0') * 2 >= len(sample) - 1:
        odd_nul = sample[1::2].count(b'\0') >= len(sample[1::2]) * 0.9
        even_nul = sample[0::2].count(b'\0') >= len(sample[0::2]) * 0.9
        if odd_nul != even_nul:
            return data.decode('utf-16-le' if odd_nul else 'utf-16-be', 'replace'), 'utf-16'
    if b'\0' in data:
        return data.decode('latin-1'), 'binary'
    try:
        return data.decode('utf-8'), 'utf-8'
    except UnicodeDecodeError:
        return data.decode('latin-1'), 'binary'


def git_dir_of(path):
    """the git dir of the work tree or store at PATH: a linked worktree's own (its HEAD is that tree's, its objects and refs
    the clone's), never the clone's common dir, whose HEAD is another tree's"""
    r = subprocess.run([GIT, '-C', str(path), 'rev-parse', '--absolute-git-dir'], capture_output=True, env=git_env(),
                       timeout=GIT_TIMEOUT)
    if r.returncode:
        raise CannotRun('%s is not in a git repository' % path)
    return r.stdout.decode().strip()


class Guard:
    def __init__(self, words=None, repo=REPO, scanners=False, archive_git=None, public_git=None, ops_git=None, git_dir=None,
                 public_url=None):
        """WORDS: the private word list (CANNOT RUN without it). REPO: the work tree whose export inputs (EMAILS-REVIEWED,
        FINDINGS-REVIEWED, WHITELIST) are read when a commit does not carry them. SCANNERS: the folder of the pinned
        gitleaks and trufflehog, None for none, False for the user's cache (filled on first use). GIT_DIR: the store the
        commits and files come from (default REPO's). ARCHIVE_GIT, PUBLIC_GIT: the stores the private-sha check reads
        (default the commits' store for both; then a commit is public when a remote of the public repository holds it).
        OPS_GIT: the ops repository's store, when there is one. PUBLIC_URL: where the fresh fetch of the public repository reads
        from (default its GitHub URL; a rehearsal install's mark may name a local copy)."""
        self.repo = Path(repo)
        self.X = _load('export_for_public_guard', HERE / 'export.py')
        self.sc = self.X.load_scrub()
        words = Path(words) if words else self.repo / WORDS
        try:
            doc, (self.kinds, self.rx) = self.sc.load_words(words)
        except self.sc.CannotRun as e:
            raise CannotRun(str(e)) from None
        self.words = words
        pub = doc.get('published')
        lists = isinstance(pub, dict) and all(isinstance(pub.get(k), list) and pub.get(k)
                                              and all(isinstance(x, str) for x in pub[k]) for k in ('names', 'emails'))
        repos = isinstance(pub, dict) and all(isinstance(pub.get(k, ''), str) for k in ('repository', 'ops_repository'))
        if not lists or not repos or not re.fullmatch(r'[\w.-]+/[\w.-]+', pub.get('repository', '').strip()):
            raise CannotRun('%s has no `published` names, emails and repository (the identities a public commit may carry, '
                            'and the public repository as OWNER/NAME)' % words)
        self.names = frozenset(pub['names'])
        self.emails = frozenset(e.lower() for e in pub['emails'])
        self.public_repo = pub['repository'].strip().lower()
        # the ops repository as OWNER/NAME: a push there is not judged. None until it is set: then every push is.
        self.ops_repo = pub.get('ops_repository', '').strip().lower() or None
        if self.ops_repo and not re.fullmatch(r'[\w.-]+/[\w.-]+', self.ops_repo):
            raise CannotRun('%s: `published.ops_repository` is not OWNER/NAME' % words)
        try:
            self.spec = self.X.load_spec(str(words))
        except self.X.Refuse as e:
            raise CannotRun(str(e)) from None
        self.git = Git(git_dir or archive_git or git_dir_of(self.repo))
        self.archive = Git(archive_git) if archive_git else self.git
        self.public = Git(public_git) if public_git else None
        self.ops = Git(ops_git) if ops_git else None
        self.scanners = scanners
        # the reviewed lists come from the guard's own tree (the install), never from the commit being pushed: a push that
        # adds a finding and its review line together is judged by the lists as they were
        emails = self.repo / EMAILS_PATH
        self.reviewed_emails = self.X.parse_emails(emails.read_text()) if emails.is_file() else (frozenset(), frozenset())
        formats = self.repo / FORMATS_PATH
        self.formats = self.X.load_allowed(formats.read_text()) if formats.is_file() else {}
        changes = self.repo / REVIEWED_CHANGES
        self.reviewed_changes = frozenset(tuple(ln.split()[:2]) for ln in (changes.read_text().splitlines()
                                          if changes.is_file() else ()) if len(ln.split()) >= 2 and not ln.startswith('#'))
        self.public_url = public_url or install_info(self.repo).get('public_url') or 'https://github.com/%s.git' % self.public_repo
        self._fresh = {}
        self._public_emails = None

    def is_public_url(self, url):
        """URL names the public repository (the word list's `published` repository, as https or ssh), never another"""
        m = GITHUB_URL.fullmatch(url.strip())
        return bool(m) and m.group(1).lower() == self.public_repo

    def is_ops_url(self, url):
        """URL names the ops repository exactly: owner and name on GitHub, as https or ssh; never a folder or another host"""
        m = GITHUB_URL.fullmatch(url.strip())
        return bool(self.ops_repo) and bool(m) and m.group(1).lower() == self.ops_repo

    # ------------------------------------------------------------------------------------------------------------ text

    def ok_address(self, addr):
        a = addr.lower()
        return (bool(NOREPLY.fullmatch(a)) or a in KEEP_EMAILS or self.X.is_reserved(a.rsplit('@', 1)[-1])
                or a in self.public_emails())   # an address a public commit carries is already published

    def kept_trailer(self, mo):
        """a trailer that may be published: a model under its vendor's noreply, or a published name under a published address,
        and nothing after the address on its line"""
        name, addr = mo.group(1).strip(), mo.group(2).strip().lower()
        if mo.group(3).strip():
            return False
        if any(p.fullmatch(name.lower()) and addr == e for p, e in AGENTS) or (name in self.names and addr in self.emails):
            return True
        if not re.match(r'(?i)[ \t]*co-authored-by[ \t]*:', mo.group(0)):
            return False   # Signed-off-by, Reviewed-by, ...: only the identities above
        return bool(NOREPLY_ID.fullmatch(addr)) or addr in self.public_emails()

    def masked(self, data, for_words=False):
        """DATA with the allows applied as in a commit message. For the secret scan each publishable address (a noreply, a
        reserved domain, one a public commit carries) is replaced by a reserved one. For the word scan only a published or model
        address is: the word scan still reads a lab host before `@example.com` and a handle in a noreply address."""
        data = self.spec.mask(data, MSG_PATH)

        def keep(mo):
            a = mo.group(0).decode('utf-8', 'replace').lower()
            ok = (a in self.emails or a in KEEP_EMAILS) if for_words else self.ok_address(a)
            return b'kept@address.invalid' if ok else mo.group(0)
        return self.X.EMAIL.sub(keep, data)

    def words_in(self, data):
        """[(kind, line)] of every word in DATA"""
        masked = self.masked(data, for_words=True)
        return [(self.kinds[int(m.lastgroup[1:])], masked.count(b'\n', 0, m.start()) + 1) for m in self.rx.finditer(masked)]

    def text(self, text, where, private_shas=True):
        """[Finding] in TEXT (a PR title or body, a comment, a commit message). WHERE names it in the output."""
        out = []
        data = text.encode('utf-8', 'surrogateescape')
        masked = self.masked(data)
        for kind, n in self.words_in(data):
            out.append(Finding('word:' + kind, '%s line %d' % (where, n)))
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

    def fresh(self, pulls=False):
        """fetch the public repository's main (with PULLS also its pull request heads) into refs/public-guard/ of the archive's
        store, once per run; CANNOT RUN when the fetch fails or the store's config sends the URL elsewhere"""
        key = 'pulls' if pulls else 'main'
        if key not in self._fresh:
            got = self.archive.run('ls-remote', '--get-url', self.public_url).stdout.decode('utf-8', 'replace').strip()
            if got != self.public_url:
                raise CannotRun('the store rewrites the public repository URL (url.*.insteadOf): what is public is unknown')
            spec = ['+refs/heads/main:' + FRESH_MAIN] + (['+refs/pull/*/head:%s*' % FRESH_PULLS] if pulls else [])
            self.archive.run('fetch', '-q', '--no-tags', '--no-write-fetch-head', '--no-recurse-submodules', self.public_url,
                             *spec)
            self._fresh[key] = True
            if pulls:
                self._fresh['main'] = True
        return [FRESH_MAIN] + (['--glob=%s*' % FRESH_PULLS] if pulls else [])

    def public_refs(self):
        """the refs of the commits' store that hold the public repository's main, fresh: [refs/public-guard/main]"""
        return self.fresh()

    def public_emails(self):
        """every author and committer address of a commit the public repository holds (the public store's refs, else the refs
        of the public remotes): GitHub already shows each one, so naming it again publishes nothing new"""
        if self._public_emails is None:
            if self.public is not None:
                store, refs = self.public, ['--all']
            else:
                store, refs = self.archive, self.fresh(pulls=True)
            got = set()
            if refs:
                r = store.run('log', '--format=%ae%n%ce', *refs, '--', check=False)
                got = {a.strip().lower() for a in r.stdout.decode('utf-8', 'replace').splitlines() if '@' in a}
            self._public_emails = frozenset(got)
        return self._public_emails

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
            if got == 'ambiguous' or got[1] not in ('commit', 'tag'):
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
        out = self.identity('author', an, ae, 'commit %s' % short) + self.identity('committer', cn, ce, 'commit %s' % short)
        return out + self.text(msg.rstrip('\n'), 'commit %s message' % short)

    def identity(self, role, name, addr, where):
        out = []
        if name not in self.names:
            out.append(Finding('identity:%s-name' % role, where))
        if addr.lower() not in self.emails and addr.lower() not in KEEP_EMAILS:
            out.append(Finding('identity:%s-email' % role, where))
        return out

    def tag(self, sha):
        """([Finding], the object it points at, that object's type) for an annotated tag: its tagger like a committer, its
        message (a signature included) like a commit message"""
        short = sha[:12]
        raw = self.git.run('cat-file', 'tag', sha).stdout.decode('utf-8', 'surrogateescape')
        head, _, msg = raw.partition('\n\n')
        target = re.search(r'(?m)^object ([0-9a-f]+)$', head)
        kind = re.search(r'(?m)^type (\w+)$', head)
        if not target or not kind:
            raise CannotRun('tag %s has no object or type line' % short)
        tagger = re.search(r'(?m)^tagger (.*?) ?<([^<>\n]*)>', head)
        out = (self.identity('tagger', tagger.group(1), tagger.group(2), 'tag %s' % short) if tagger
               else [Finding('identity:tagger-missing', 'tag %s' % short)])
        return out + self.text(msg.rstrip('\n'), 'tag %s message' % short), target.group(1), kind.group(1)

    def peel(self, sha, where):
        """([Finding], the commit SHA names): each annotated tag on the way is checked; a ref to a blob or a tree is a
        finding (the commit is then None)"""
        out = []
        kind = self.git.out('cat-file', '-t', sha).strip()
        for _ in range(16):
            if kind != 'tag':
                break
            found, sha, kind = self.tag(sha)
            out += found
        if kind != 'commit':
            return out + [Finding('ref:not-a-commit', where)], None
        return out, sha

    def rev_list(self, *revs):
        r = self.git.out('rev-list', '--topo-order', '--reverse', *revs, '--')
        return [c for c in r.split() if c]

    def new_commits(self, sha):
        """the commits SHA brings that public main (fresh) lacks; CANNOT RUN past MAX_COMMITS"""
        nots = ['--not', *self.public_refs()]
        n = int(self.git.out('rev-list', '--count', sha, *nots, '--').strip() or 0)
        if n > MAX_COMMITS:
            raise CannotRun('%d commits not on public main: more than one push may bring (%d); push work based on public main'
                            % (n, MAX_COMMITS))
        return self.rev_list(sha, *nots)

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

    def ops_rules(self):
        """-> is_ops(path): a path the public tree never holds, by the guard's own rules (the install's WHITELIST, never the
        pushed one: a push that adds a path and its WHITELIST line together is judged by the list as it was)"""
        f = self.repo / WHITELIST_PATH
        try:
            rules = self.X.parse_whitelist(f.read_text()) if f.is_file() else None
        except self.X.Refuse as e:
            raise CannotRun('the WHITELIST: %s' % e) from None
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

    def reviewed_input(self, path):
        f = self.repo / path
        return f.read_bytes() if f.is_file() else b''

    def tree_versions(self, head):
        """{path: [(blob, mode, None)]} every file of HEAD's tree, as if each were new"""
        out = {}
        for entry in self.git.out('ls-tree', '-r', '-z', '--full-tree', head).split('\0'):
            if entry:
                meta, path = entry.split('\t', 1)
                mode, _kind, blob = meta.split()
                out[path] = [(blob, mode, None)]
        return out

    def files(self, commits, head, tree=False):
        """[Finding] for every file version COMMITS bring (TREE: every file of HEAD's tree), judged by the guard's rules"""
        versions = self.tree_versions(head) if tree else self.versions(commits)
        if not versions:
            return []
        is_ops = self.ops_rules()
        tracked = frozenset(p for p in self.git.out('ls-tree', '-r', '-z', '--name-only', head).split('\0') if p)
        # the files of HEAD's tree the export leaves out (ops). The converge check runs the transform on one file at a time, so
        # it hands the unpin only these: given every tracked path, the unpin of a recipe (canon/stack/core.json) would drop the
        # pins of every exported file but the one being judged, and call the recipe not converged
        left_out = frozenset(p for p in tracked if is_ops(p))
        order = sorted(versions)
        out, scan = [], []

        def name(path):
            """PATH as printed: a path that itself holds a word, a private id or a hex token is named by its place in the list"""
            hidden = (self.rx.search(self.spec.mask(path.encode('utf-8', 'surrogateescape'), path))
                      or any(rx.search(path) for _, rx in PRIVATE_IDS) or HEX.search(path.replace('/', ' ')))
            return 'changed file %d (its path is not printed)' % (order.index(path) + 1) if hidden else path
        # what the export writes into the public tree itself (its record, and suites.json's public section): public, never ops
        generated = (self.X.MANIFEST, self.X.SERIES_AT_PATH, self.X.SUITES_PATH)
        for path in order:
            if path in GUARD_INPUTS or path.startswith(GUARD_FOLDERS):
                out += [Finding('guard-input', name(path)) for blob, _, _ in versions[path]
                        if (path, blob) not in self.reviewed_changes]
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
                out += self.converged(path, mode, data, left_out, name(path))
                out += [Finding('workflow:' + reason(f['what']), '%s line %s' % (name(path), f.get('line', '?')))
                        for f in self.X.check_workflows({path: data})['findings']]
                fmt = self.X.file_format(data)
                if fmt and self.formats.get(path) != hashlib.sha256(data).hexdigest():
                    out.append(Finding('file:format:' + fmt, name(path)))
                now, how = as_text(data)
                if how == 'utf-8':
                    old = self.git.blob(before) if before else b''
                    added, numbers = added_lines(as_text(old)[0], now)
                    out += self.ids('\n'.join(added), name(path), lines=numbers)
                else:
                    # a binary or UTF-16 file is read whole: the id and sha checks, and for UTF-16 the words too, which the
                    # byte scan cannot see between its NULs
                    out += self.ids(now, name(path))
                    if how == 'utf-16':
                        out += [Finding('word:' + kind, '%s line %d' % (name(path), n))
                                for kind, n in self.words_in(now.encode('utf-8', 'surrogatepass'))]
                scan.append((path, mode, data))
        try:
            out += self.scan(scan, head, name)
        except CannotRun as e:
            e.found = sorted(set(out) | set(e.found), key=lambda f: (f.where, f.cls))
            raise
        return sorted(set(out), key=lambda f: (f.where, f.cls))

    def converged(self, path, mode, data, left_out, shown):
        """the export transform is the identity on a public file: public text is written clean, never cleaned on the way out.
        LEFT_OUT: the tracked files the export leaves out, the only ones whose pins the standing unpin may remove"""
        try:
            got, _src, _gen, _res = self.X.transform_files({path: (mode, data)}, {}, self.spec, left_out)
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
                    (root / p).write_bytes(self.reviewed_input(p))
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
        """[Finding] for git's pre-push lines (`<local ref> <local sha> <remote ref> <remote sha>`) to REMOTE at URL. Every
        commit public main (fetched fresh) lacks is read, whatever the remote already holds under the pushed name."""
        out, cannot = [], None
        if not lines:
            raise CannotRun('git gave the hook no pre-push line')
        for n, ln in enumerate(lines, 1):
            parts = ln.split()
            if len(parts) != 4 or not SHA.fullmatch(parts[1]) or not SHA.fullmatch(parts[3]):
                raise CannotRun('pre-push line %d is not `<local ref> <local sha> <remote ref> <remote sha>`' % n)
            _lref, lsha, rref, _rsha = parts
            if ZERO.fullmatch(lsha):
                continue   # a delete
            where = 'pushed ref %d' % n
            out += self.branch(rref, where)
            found, commit = self.peel(lsha, where)
            out += found
            if commit is None:
                continue
            commits = self.new_commits(commit)
            for c in commits:
                out += self.commit(c)
            try:
                out += self.files(commits, commit)
            except CannotRun as e:
                out += e.found
                cannot = cannot or e
        out = sorted(set(out), key=lambda f: (f.where, f.cls))
        if cannot:
            cannot.found = out
            raise cannot
        return out


def added_lines(old, new):
    """(the lines NEW adds to OLD, both text, their line numbers in NEW)"""
    a = old.split('\n')
    b = new.split('\n')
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
    t.add_argument('--what', default='text', help='how the output names the text (default: text)')
    t.add_argument('--title', help='a title, checked as its own text')
    t.add_argument('files', nargs='*', default=['-'], help='files to check, `-` for stdin (default)')
    c = sub.add_parser('commits')
    c.add_argument('revs', nargs='+')
    f = sub.add_parser('files')
    f.add_argument('--base', default='origin/main')
    f.add_argument('--head', default='HEAD')
    p = sub.add_parser('pre-push')
    p.add_argument('remote')
    p.add_argument('url')
    argv = list(sys.argv[1:] if argv is None else argv)
    if '--text' in argv:   # `--text` is the text verb: the way to check a PR or issue text before a tool that skips the shim
        argv[argv.index('--text')] = 'text'
    a = ap.parse_args(argv)
    try:
        if is_rehearsal(require_install(REPO)):
            print(REHEARSAL, file=sys.stderr)
        g = Guard(a.words, REPO, a.scanners if a.scanners is not None else False, a.archive_git, a.public_git, a.ops_git,
                  git_dir_of(Path.cwd()) if a.cmd in ('commits', 'files', 'pre-push') else
                  (a.archive_git or git_dir_of(Path.cwd())))
        if a.cmd == 'pre-push' and g.is_ops_url(a.url):
            print('PUBLIC GUARD PASS (a push to the ops repository)')
            return 0
        if a.cmd == 'branch':
            found = [x for n in a.names for x in g.branch(n, 'name %d' % (a.names.index(n) + 1))]
        elif a.cmd == 'text':
            found = g.text(a.title, a.what + ' title') if a.title is not None else []
            stdin = None
            for i, f in enumerate(a.files, 1):
                if f == '-':
                    stdin = sys.stdin.buffer.read() if stdin is None else b''
                    raw = stdin
                else:
                    raw = Path(f).read_bytes()
                found += g.text(raw.decode('utf-8', 'surrogateescape'), a.what if len(a.files) == 1 else '%s %d' % (a.what, i))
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
    except Exception as e:   # any other failure is never a pass; its message may hold data, so only its type is printed
        print('PUBLIC GUARD CANNOT RUN: internal error %s' % type(e).__name__)
        return 2
    return report(found)


if __name__ == '__main__':
    sys.exit(main())
