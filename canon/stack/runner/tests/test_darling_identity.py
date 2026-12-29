"""Darling D256-D263 (lane darling-identity): darlingserver's caller identity, before and after the series.

The code under test is darlingserver's own, taken from the unmodified Darling source in
canon/darling/tests/identity/fixtures (tree 8a365316: call.cpp, process.cpp, thread.cpp, registry.hpp) as it is ("before")
and with the series' hunks applied ("after"), plus identity.hpp rebuilt from the series: Call::callFromMessage's process
and thread lookup, Process::Process, the tid lookup of Thread::Thread, Process::notifyDead's task release and the call
handlers the series changes. It is compiled into canon/darling/tests/identity/admission_harness.cpp around stand-ins
(fakes/) and the real registry.hpp, and run as pid 1 of an unprivileged pid namespace against real processes, so pids
can be reused on purpose and nested pid namespaces made as any guest can.

Each hole is a test that asserts it is OPEN before (it reproduces on the current code, where it exists there) and CLOSED
after. The review findings of round 1 each have a test named test_fN_*; with
FROSTLINE_IDENTITY_SERIES pointing at round 1's series they fail (the PR body lists the runs).
Run: python3 -m unittest canon/stack/runner/tests/test_darling_identity.py"""
import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SERIES = Path(os.environ.get('FROSTLINE_IDENTITY_SERIES') or REPO / 'canon/darling/series')
IDT = REPO / 'canon/darling/tests/identity'
DS = 'src/external/darlingserver/'
SLOTS = ('0236-D256', '0237-D257', '0238-D258', '0239-D259', '0240-D260', '0241-D261', '0242-D262', '0243-D263', '0244-D264')
# D303 (#2169) widens D263's donor rule. Its hunks are numbered for the whole series (D295 moved process.cpp in between), so they
# are placed by their context, which must occur once, on top of SLOTS.
LATE_SLOTS = ('0283-D303',)
# D462 asks for a thread by its name alone: placed by its context too, so the harness runs with the header as it is today
LATE_HEADER = '0445-D462'
FILES = {'call.cpp': DS + 'src/call.cpp', 'process.cpp': DS + 'src/process.cpp', 'thread.cpp': DS + 'src/thread.cpp'}
ENOSYS, EPERM = 38, 1


def series(slot):
    found = sorted(SERIES.glob(slot + '-*.patch'))
    if not found and 'FROSTLINE_IDENTITY_SERIES' in os.environ:
        return ''   # an earlier round's series may lack later slots
    assert len(found) == 1, (slot, found)
    return found[0].read_text()


def file_hunks(patch, path):
    """[(old_start, old_len, new_start, lines)] of one file's hunks in a git patch; lines keep their ' '/'-'/'+' mark"""
    hunks, on, cur, left_old, left_new = [], False, None, 0, 0
    for line in patch.splitlines():
        if cur is not None and (left_old or left_new):
            mark = line[:1] or ' '
            cur[3].append(mark + line[1:])
            left_old -= mark in ' -'
            left_new -= mark in ' +'
            continue
        cur = None
        if line.startswith('diff --git '):
            on = line.endswith(' b/' + path)
            continue
        m = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', line)
        if on and m:
            left_old, left_new = int(m.group(2) or 1), int(m.group(4) or 1)
            cur = [int(m.group(1)), left_old, int(m.group(3)), []]
            hunks.append(cur)
    return hunks


def apply_hunks(text, hunks):
    """apply hunks exactly (no fuzz)"""
    src = text.split('\n')
    out, pos, applied = [], 0, 0
    for old_start, old_len, _new_start, lines in hunks:
        start = old_start - 1 if old_len else old_start
        out.extend(src[pos:start])
        old = [ln[1:] for ln in lines if ln[0] in ' -']
        assert src[start:start + len(old)] == old, ('hunk does not apply', old_start, old[:3])
        out.extend(ln[1:] for ln in lines if ln[0] in ' +')
        pos = start + len(old)
        applied += 1
    out.extend(src[pos:])
    return '\n'.join(out), applied


def apply_by_context(text, hunks):
    """apply hunks where their old lines (context and removed) occur, exactly once each"""
    for _old_start, _old_len, _new_start, lines in hunks:
        old = '\n'.join(ln[1:] for ln in lines if ln[0] in ' -')
        assert text.count(old) == 1, ('hunk context is not unique', text.count(old), old[:200])
        text = text.replace(old, '\n'.join(ln[1:] for ln in lines if ln[0] in ' +'), 1)
    return text


def identity_hpp():
    text = ''
    for slot in SLOTS:
        hunks = file_hunks(series(slot), DS + 'internal-include/darlingserver/identity.hpp')
        if hunks:
            text, _ = apply_hunks(text, hunks)
    return apply_by_context(text, file_hunks(series(LATE_HEADER), DS + 'internal-include/darlingserver/identity.hpp'))


@functools.lru_cache(maxsize=None)
def source(name, after):
    """a darlingserver source file, unmodified (fixture) or with every slot's hunks"""
    text = (IDT / 'fixtures' / name).read_text()
    if after:
        for slot in SLOTS:
            text, _ = apply_hunks(text, file_hunks(series(slot), FILES[name]))
        for slot in LATE_SLOTS:
            text = apply_by_context(text, file_hunks(series(slot), FILES[name]))
    return text


def skip_other_arms(source_text, i):
    """from an #elif/#else line, the index just past its #endif: only an #if's first arm counts for braces"""
    nest = 0
    for m in re.finditer(r'(?m)^[ \t]*#[ \t]*(if|ifdef|ifndef|endif)\b', source_text[i:]):
        if m.group(1) == 'endif':
            if nest == 0:
                return i + m.end()
            nest -= 1
        else:
            nest += 1
    raise AssertionError('#endif missing')


def block_end(source_text, open_brace):
    """index of the brace closing the one at open_brace; skips comments, strings, character literals and the second and
    later arms of a preprocessor conditional"""
    depth, i, n = 0, open_brace, len(source_text)
    while i < n:
        c = source_text[i]
        if c == '#' and source_text[source_text.rfind('\n', 0, i) + 1:i].strip() == '' and \
                re.match(r'#[ \t]*(elif|else)\b', source_text[i:]):
            i = skip_other_arms(source_text, i)
            continue
        if source_text.startswith('//', i):
            i = source_text.index('\n', i)
            continue
        if source_text.startswith('/*', i):
            i = source_text.index('*/', i) + 2
            continue
        if c in '"\'':
            i += 1
            while source_text[i] != c:
                i += 2 if source_text[i] == '\\' else 1
        elif c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise AssertionError('unbalanced block')


def body_of(source_text, marker):
    """the text inside the braces of the first block that follows marker (a function or lambda header)"""
    start = source_text.index(marker)
    brace = source_text.index('{', start + len(marker) - 1 if marker.endswith('{') else start + len(marker))
    return source_text[brace + 1:block_end(source_text, brace)]


def admission_block(source_text):
    """Call::callFromMessage's managed-call block: from the UNMANAGED test to its closing brace"""
    start = source_text.index('if ((header->number & DSERVER_CALL_UNMANAGED_FLAG) == 0) {')
    return source_text[start:block_end(source_text, source_text.index('{', start)) + 1]


def thread_tid_lookup(source_text):
    """Thread::Thread's tid lookup: its body up to the duct-taped thread creation"""
    body = body_of(source_text, 'DarlingServer::Thread::Thread(std::shared_ptr<Process> process, NSID nsid, void* stackHint):')
    return body[:body.index("// NOTE: it's okay to use raw `this`")]


def death_release(source_text):
    """the kernel microthread job of Process::notifyDead that releases the task"""
    dead = body_of(source_text, 'void DarlingServer::Process::notifyDead() {')
    return body_of(dead, 'Thread::kernelAsync([self = shared_from_this()]() {')


def call_body(source_text, name):
    marker = 'void DarlingServer::Call::%s::processCall() {' % name
    return body_of(source_text, marker) if marker in source_text else None


def can_namespace():
    if not sys.platform.startswith('linux') or not shutil.which('unshare') or not shutil.which('g++'):
        return False
    r = subprocess.run(['unshare', '-Urpf', '--mount-proc', 'sh', '-c', 'echo 5 > /proc/sys/kernel/ns_last_pid'],
                       capture_output=True, timeout=30)
    return r.returncode == 0


@functools.lru_cache(maxsize=None)
def harness(version):
    """compile the harness for 'before', 'after' or 'after-nopidfs'; returns the binary's path"""
    work = Path(tempfile.mkdtemp(prefix='dsid-'))
    WORK.append(work)
    inc = work / 'inc/darlingserver'
    inc.mkdir(parents=True)
    shutil.copy(IDT / 'fixtures/registry.hpp', inc / 'registry.hpp')
    for f in ('message.hpp', 'process.hpp', 'thread.hpp', 'dtape.hpp'):
        shutil.copy(IDT / 'fakes/darlingserver' / f, inc / f)
    after = version != 'before'
    flags = []
    call, process, thread = (source(n, after) for n in ('call.cpp', 'process.cpp', 'thread.cpp'))
    if after:
        hpp = identity_hpp()
        (inc / 'identity.hpp').write_text(hpp)
        flags.append('-DWITH_IDENTITY')
        if 'isLinuxAncestor' in hpp:
            flags.append('-DHAVE_LINUX_ANCESTOR')
    incs = {'admission-block.inc': admission_block(call), 'process-ctor.inc': body_of(
                process, 'DarlingServer::Process::Process(ID id, NSID nsid, Architecture architecture, int pipe):'),
            'thread-tid.inc': thread_tid_lookup(thread), 'death-release.inc': death_release(process)}
    for name in ('SetTracer', 'PtraceSigexc', 'PtraceThupdate', 'DebugListPorts', 'TaskIdentityForPidfd'):
        body = call_body(call, name)
        if body is not None:
            incs['call-%s.inc' % name] = body
    if 'call-TaskIdentityForPidfd.inc' in incs:
        flags.append('-DHAVE_TASK_IDENTITY')
    if '/* Darling D262:' in call:
        incs['d262-helpers.inc'] = call[call.index('/* Darling D262:'):call.index('void DarlingServer::Call::SetTracer::processCall() {')]
        flags.append('-DHAVE_D262_HELPERS')
    for name, text in incs.items():
        (work / name).write_text(text + '\n')
    if version == 'after-nopidfs':
        flags.append('-DDARLINGSERVER_IDENTITY_TEST_NO_PIDFS')
    out = work / ('harness-' + version)
    cmd = ['g++', '-std=c++17', '-O1', '-Wall', '-Wno-unused-variable', '-Wno-unused-but-set-variable', '-Wno-unused-function',
           '-pthread', '-I', str(work / 'inc'), '-I', str(work), *flags, str(IDT / 'admission_harness.cpp'), '-o', str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    return str(out)


def run(version, scenario):
    """ROW key=value lines (and EVENT names) of one scenario in a fresh pid namespace"""
    r = subprocess.run(['unshare', '-Urpf', '--mount-proc', harness(version), scenario], capture_output=True, text=True,
                       timeout=180)
    assert r.returncode == 0, (version, scenario, r.stdout[-2000:], r.stderr[-2000:])
    rows, events = {}, []
    for line in r.stdout.splitlines():
        if line.startswith('ROW '):
            k, _, v = line[4:].partition('=')
            rows[k] = v.split()[0] if v else v
        elif line.startswith('EVENT '):
            events.append(line[6:])
    return rows, events


def pick(rows, prefix):
    return {k: rows[k] for k in rows if k.startswith(prefix)}


WORK = []


def tearDownModule():
    for d in WORK:
        shutil.rmtree(d, ignore_errors=True)


class Series(unittest.TestCase):
    def test_slots_and_ids_follow_the_438_group(self):
        names = sorted(p.name for p in SERIES.glob('02[34]?-D*.patch'))
        self.assertIn('0235-D254-timer-cancel-never-rearms.patch', names)
        for slot in SLOTS:
            self.assertEqual(len([n for n in names if n.startswith(slot + '-')]), 1, slot)
        ids = [int(re.match(r'\d{4}-D(\d+)', n).group(1)) for n in names]
        self.assertEqual(len(ids), len(set(ids)), 'a D number is used twice')

    def test_fixtures_are_the_unmodified_darling_source(self):
        import hashlib
        import json
        src = json.loads((IDT / 'fixtures/SOURCE.json').read_text())
        self.assertEqual(sorted(src['files']), ['call.cpp', 'process.cpp', 'registry.hpp', 'thread.cpp'])
        for name, meta in src['files'].items():
            sha = hashlib.sha256((IDT / 'fixtures' / name).read_bytes()).hexdigest()
            self.assertEqual(sha, meta['sha256'], name)

    def test_the_series_hunks_apply_and_every_piece_is_extracted(self):
        call, process, thread = (source(n, True) for n in ('call.cpp', 'process.cpp', 'thread.cpp'))
        self.assertIn('Identity::guestPidOf(requestMessage.pid())', call)
        self.assertIn('d256-foreign-process-refused', call)
        self.assertIn('linuxProcessExited()', call)
        self.assertIn('Identity::threadInProcess(requestMessage.pid(), header->tid)', call)
        self.assertIn('d258-unlisted-thread-refused', call)
        # review F2: the ownership check comes before any thread is looked up
        block = admission_block(call)
        self.assertLess(block.index('process->id() != requestMessage.pid()'), block.index('threadRegistry()'))
        self.assertNotIn('System-reported message PID', block)
        # review F5: thread.cpp no longer guesses a thread or ptrace-attaches one
        lookup = thread_tid_lookup(thread)
        self.assertNotIn('PTRACE_ATTACH', lookup)
        self.assertNotIn('ids.size() == 1', lookup)
        self.assertIn('PTRACE_ATTACH', thread_tid_lookup(source('thread.cpp', False)))
        hpp = identity_hpp()
        for fn in ('guestPidOf', 'lifetimeDescriptor', 'exited', 'live', 'sameAddress', 'threadInProcess', 'linuxParentOf',
                   'isLinuxAncestor', 'mayControl', 'lookupByPidfd'):
            self.assertIn(' ' + fn + '(', hpp)
        device = body_of(hpp[hpp.index('threadInProcess('):], 'if (guestLevel() == 0) {')   # review F6: one question, no scan
        self.assertIn('return access(path, F_OK) == 0;', device)
        self.assertNotIn('opendir', device)
        for name in ('SetTracer', 'PtraceSigexc', 'PtraceThupdate', 'DebugListPorts', 'TaskIdentityForPidfd'):
            self.assertIsNotNone(call_body(call, name), name)
        self.assertIn('dtape_task_release(task)', death_release(process))

    def test_the_server_wires_each_check(self):
        d256 = series('0236-D256')
        self.assertIn("+\tDarlingServer::Identity::guestLevel() = 1;", d256)   # container mode: guests one level down
        d257 = series('0237-D257')
        self.assertIn('+	int pidfd = Identity::lifetimeDescriptor(_pid, pipe);', d257)
        d259 = series('0239-D259')
        self.assertIn('dserver_task_control_allowed(caller ? caller->context : NULL, looked_up_task->context)', d259)
        # before D259 the control port was made with no question asked: the patch's removed line is the bare conversion
        self.assertRegex(d259, r'\n\}? ?\s*\} else \{\n-\t\t\tright = convert_task_to_port\(&looked_up_task->xnu_task\);'
                               r'|\n \t\t\} else \{\n(?:\+.*\n)+ \t\t\tright = convert_task_to_port')
        build = (REPO / 'canon/darling/build_canon3.py').read_text()
        rule = (REPO / 'canon/darling/core_record.py').read_text()   # the capability greps of both core routes
        self.assertIn("'task-identity-for-pidfd': ((SERVER + 'src/call.cpp', 'TaskIdentityForPidfd::processCall'),", rule)
        self.assertNotRegex(build, r'DSERVER_EXTENDED_DEBUG=(ON|1)')   # D261: debug_list_* stay off in every core
        d260 = series('0240-D260')
        for needle in ("('task_identity_for_pidfd', [", "('pidfd', '@fd'),", 'Call::TaskIdentityForPidfd::processCall',
                       'Identity::lookupByPidfd(processRegistry(), _body.pidfd, target)', 'bool dtape_task_audit_token(',
                       'VISIBLE\n+int __frostline_task_identity_for_pidfd(int pidfd, uint32_t token[8], uint64_t* eid)'):
            self.assertIn(needle, d260)
        # review F3's stress test stands in for Process::notifyCheckin's exec swap: it replaces and releases the task
        # with the process's lock held, as here
        checkin = body_of(source('process.cpp', True), 'void DarlingServer::Process::notifyCheckin(')
        swap = checkin.index('_dtapeTask = newTask;')
        self.assertIn('std::unique_lock lock(_rwlock);', checkin[:swap])
        self.assertLess(checkin.rindex('lock.lock();', 0, swap), swap)
        self.assertLess(swap, checkin.index('dtape_task_release(oldTask);'))
        self.assertNotIn('lock.unlock();', checkin[checkin.rindex('lock.lock();', 0, swap):checkin.index('dtape_task_release(oldTask);')])
        # append-only: the new call is the generator's last entry, so every existing wire number stays
        gen = file_hunks(d260, DS + 'scripts/generate-rpc-wrappers.py')
        self.assertEqual(len(gen), 1)
        lines = gen[0][3]
        last_added = max(i for i, ln in enumerate(lines) if ln[0] == '+')
        self.assertEqual(lines[last_added + 1], ' ]')
        self.assertFalse([ln for ln in lines if ln[0] == '-'])
        call = source('call.cpp', True)
        for name in ('DebugListProcesses', 'DebugListPorts', 'DebugListMembers', 'DebugListMessages'):
            self.assertTrue(call_body(call, name).lstrip().startswith('#if !DSERVER_EXTENDED_DEBUG\n'), name)
        # D264: the tree declares the S2C helper members, so the builder can leave o2's stale server overlay out
        hpp_hunks = file_hunks(series('0244-D264'), DS + 'internal-include/darlingserver/process.hpp')
        self.assertEqual(sorted(ln[1:].strip() for h in hpp_hunks for ln in h[3] if ln[0] == '+' and not ln[1:].strip().startswith('//')),
                         ['std::weak_ptr<Thread> _s2cHelperThread;', 'void registerS2CHelperThread(std::shared_ptr<Thread> thread);'])
        # one core route (12-14): the overlay is never read, and a tree without D264's declarations is refused
        self.assertIn("x != SERVER_OVERLAY", build)
        self.assertIn("'registerS2CHelperThread' not in", build)

    @unittest.skipUnless(shutil.which('gcc'), 'needs gcc')
    def test_the_box_probe_builds(self):
        r = subprocess.run(['gcc', '-fsyntax-only', '-Wall', '-Werror', str(IDT / 'dserver_identity_probe.c')],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        script = (IDT / 'run_dserver_identity_probe.sh').read_text()
        for hole in ('D256 ghost pid', 'D257 stale entry', 'D258 foreign thread', 'D259 task_for_pid', 'D260 identity call'):
            self.assertIn("v['%s']" % hole, script)


@unittest.skipUnless(can_namespace(), 'needs g++ and an unprivileged user+pid namespace (unshare -Urpf)')
class Holes(unittest.TestCase):
    """each test: the hole reproduces on the current code (before) and is closed by the series (after)"""

    def test_d256_ghost_pid(self):
        before, _ = run('before', 'ghost')
        self.assertEqual(before['ghost_registered'], '1', before)   # REPRODUCED: an entry for a pid the caller does not own
        self.assertNotEqual(before['ghost_victim_checkin'], 'ok', before)   # and the pid's owner cannot check in
        self.assertEqual(before['ghost_usable_by_creator'], '1', before)   # while the creator acts as that pid
        after, events = run('after', 'ghost')
        self.assertEqual(after['ghost_outcome'], 'dropped', after)
        self.assertEqual(after['ghost_registered'], '0', after)
        self.assertEqual((after['ghost_victim_checkin'], after['ghost_victim_entry_own']), ('ok', '1'), after)
        self.assertEqual(after['ghost_usable_by_creator'], '0', after)
        self.assertIn('d256-foreign-pid-refused', events)
        self.assertIn(before['ghost_live_pid_named'], ('threw', 'dropped'), before)
        self.assertEqual(after['ghost_live_pid_named'], 'dropped', after)

    def test_f1_nested_pid_namespace(self):
        before, _ = run('before', 'nested-namespace')
        self.assertEqual(before['nested_server_pid_differs'], '1', before)
        self.assertEqual(before['nested_registered_as_300'], '1', before)   # REPRODUCED: a pid chosen in its own namespace
        after, events = run('after', 'nested-namespace')
        self.assertEqual(pick(after, 'nested_'), {
            'nested_server_pid_differs': '1', 'nested_claim_own_ns_pid': 'dropped', 'nested_registered_as_300': '0',
            'nested_claim_server_pid': 'dropped', 'nested_real_300_checkin': 'ok', 'nested_real_300_entry_own': '1',
            'nested_attacker_checkin': 'dropped', 'nested_victim_thread_call': 'dropped', 'nested_victim_thread_alive': '1',
            'nested_victim_thread_registered': '1', 'nested_victim_task_alive': '1', 'nested_victim_socket_kept': '1',
            'nested_call_changed_nothing': '1', 'nested_query': 'EPERM'})
        self.assertNotIn('d258-stale-thread-retired', events)

    def test_f2_a_refused_call_changes_nothing(self):
        before, _ = run('before', 'foreign-pid-and-tid')
        self.assertEqual(before['f2_victim_reply_socket_kept'], '0', before)   # REPRODUCED: replies redirected, then refused
        self.assertEqual(before['f2_rogue_thread_registered'], '1', before)    # REPRODUCED: a thread put in the victim
        after, events = run('after', 'foreign-pid-and-tid')
        self.assertEqual(pick(after, 'f2_'), {
            'f2_named_thread_outcome': 'dropped', 'f2_victim_reply_socket_kept': '1', 'f2_named_thread_changed_nothing': '1',
            'f2_unregistered_thread_outcome': 'dropped', 'f2_rogue_thread_registered': '0',
            'f2_unregistered_thread_changed_nothing': '1'})
        self.assertIn('d256-foreign-process-refused', events)

    def test_d257_reused_pid_while_the_death_monitor_is_late(self):
        before, _ = run('before', 'stale-monitor-late')
        self.assertEqual(before['stale_inherited'], '1', before)   # REPRODUCED: the new process is the dead one's entry
        after, events = run('after', 'stale-monitor-late')
        self.assertEqual((after['stale_inherited'], after['stale_fresh_entry'], after['stale_old_entry_dead']),
                         ('0', '1', '1'), after)
        self.assertIn('d257-exited-entry-retired', events)

    def test_f4_reused_pid_without_checkin_and_the_steady_path_cost(self):
        before, _ = run('before', 'stale-noncheckin')
        self.assertEqual(before['noncheckin_inherited'], '1', before)   # REPRODUCED
        after, events = run('after', 'stale-noncheckin')
        self.assertEqual(pick(after, 'noncheckin_'), {'noncheckin_outcome': 'ok', 'noncheckin_inherited': '0',
                                                      'noncheckin_old_entry_dead': '1', 'noncheckin_fresh_entry': '1'})
        self.assertIn('d257-exited-entry-retired', events)
        # MEASURED: a known thread of a live process on its own socket makes no /proc read and no poll
        self.assertEqual((after['hot_path_calls_ok'], after['hot_path_kernel_reads']), ('1000', '0'), after)
        self.assertEqual((after['new_socket_outcome'], after['new_socket_kernel_reads']), ('ok', '1'), after)

    def test_d257_client_lifetime_pipe_outlives_the_process(self):
        before, _ = run('before', 'stale-lifetime-pipe')
        self.assertEqual(before['pipe_entry_watches'], 'pipe', before)
        self.assertEqual(before['pipe_death_visible'], '0', before)   # REPRODUCED: the monitor would never fire
        self.assertEqual(before['pipe_inherited'], '1', before)
        after, _ = run('after', 'stale-lifetime-pipe')
        self.assertEqual((after['pipe_entry_watches'], after['pipe_death_visible'], after['pipe_inherited']),
                         ('pidfd', '1', '0'), after)

    def test_d257_keeps_the_entry_across_a_darwin_exec(self):
        for version in ('before', 'after'):
            rows, events = run(version, 'exec-recheckin')
            self.assertEqual((rows['exec_outcome'], rows['exec_same_entry'], rows['exec_same_thread']), ('ok', '1', '1'),
                             (version, rows))
            self.assertNotIn('d257-exited-entry-retired', events)

    def test_d258_another_process_thread(self):
        before, _ = run('before', 'thread-alias')
        self.assertEqual(before['alias_on_victim_thread'], '1', before)   # REPRODUCED: the call runs on the victim's thread
        self.assertEqual(before['alias_task_of'], before['alias_victim'], before)
        self.assertEqual(before['alias_victim_reply_socket_moved'], '1', before)   # and the victim's replies go to the caller
        after, events = run('after', 'thread-alias')
        self.assertEqual((after['alias_outcome'], after['alias_on_victim_thread'], after['alias_victim_reply_socket_moved']),
                         ('dropped', '0', '0'), after)
        self.assertIn('d258-foreign-thread-refused', events)

    def test_d258_server_kernel_thread(self):
        before, _ = run('before', 'kernel-thread-alias')
        self.assertEqual(before['kthread_on_kernel_thread'], '1', before)   # REPRODUCED
        after, _ = run('after', 'kernel-thread-alias')
        self.assertEqual((after['kthread_outcome'], after['kthread_on_kernel_thread']), ('dropped', '0'), after)

    def test_d258_reused_tid_of_a_live_process_thread(self):
        before, _ = run('before', 'stale-thread-tid-reuse')
        self.assertEqual(before['tidreuse_runs_in_task_of'], 'old-owner', before)   # REPRODUCED (also a plain bug)
        after, events = run('after', 'stale-thread-tid-reuse')
        self.assertEqual((after['tidreuse_outcome'], after['tidreuse_runs_in_task_of'], after['tidreuse_old_thread_retired']),
                         ('ok', 'caller', '1'), after)
        self.assertIn('d258-stale-thread-retired', events)

    def test_f5_a_tid_the_kernel_does_not_list_in_the_caller(self):
        before, _ = run('before', 'unlisted-thread')
        self.assertEqual(before['unlisted_registered'], '1', before)   # REPRODUCED: bound to the only unregistered thread
        self.assertNotEqual(before['unlisted_ptrace_calls'], '0', before)   # REPRODUCED: ptrace from the server loop
        after, events = run('after', 'unlisted-thread')
        self.assertEqual(pick(after, 'unlisted_'), {
            'unlisted_outcome': 'dropped', 'unlisted_registered': '0', 'unlisted_kernel_range_registered': '0',
            'unlisted_multi_outcome': 'dropped', 'unlisted_multi_registered': '0', 'unlisted_ptrace_calls': '0'})
        self.assertIn('d258-unlisted-thread-refused', events)

    def test_f6_a_refused_foreign_thread_costs_the_same_whatever_the_caller_runs(self):
        after, _ = run('after', 'foreign-thread-cost')
        self.assertEqual((after['cost_outcome_8'], after['cost_outcome_64']), ('dropped', 'dropped'), after)
        self.assertEqual(after['cost_kernel_reads_8'], after['cost_kernel_reads_64'], after)   # MEASURED: O(1)
        self.assertLessEqual(int(after['cost_kernel_reads_64']), 3, after)

    def test_d259_f7_task_for_pid_rule(self):
        before, _ = run('before', 'control')
        self.assertIn('scenario_absent', before)   # no rule exists before (see Series.test_the_server_wires_each_check)
        after, _ = run('after', 'control')
        self.assertEqual(pick(after, 'control_'), {
            'control_self': '1', 'control_parent': '1', 'control_grandparent': '1', 'control_child_to_parent': '0',
            'control_sibling': '0', 'control_stranger': '0', 'control_null': '0', 'control_through_non_darling': '1',
            'control_after_mid_exit': '0', 'control_subreaper_after_mid_exit': '1', 'control_dead_ancestor': '0',
            'control_dead_entry_on_reused_pid': '0',
            'control_walk_reread_catches_change': '1', 'control_walk_steady': '1'})

    def check_query(self, version, rule):
        rows, _ = run(version, 'identity-query')
        self.assertEqual(rows['query_rule'], rule, rows)
        self.assertEqual({k: rows[k] for k in rows if k.startswith('query_') and k != 'query_rule'}, {
            'query_live': '0', 'query_live_is_entry': '1', 'query_not_checked_in': 'EAGAIN', 'query_stale': 'ESTALE',
            'query_after_reuse_checkin': '0', 'query_after_reuse_is_new_entry': '1', 'query_exited': 'ESRCH',
            'query_ghost': 'EPERM', 'query_not_a_pidfd': 'EBADF'}, version)

    def test_d260_identity_by_pidfd_with_pidfs(self):
        self.assertIn('scenario_absent', run('before', 'identity-query')[0])   # no such query before
        self.check_query('after', 'pidfs-inode')

    def test_d260_identity_by_pidfd_without_pidfs(self):
        self.check_query('after-nopidfs', 'both-alive-same-pid')

    def test_f8_thread_pidfds_are_not_process_pidfds(self):
        after, _ = run('after', 'thread-pidfd')
        if after['tpidfd_supported'] != '1':
            self.skipTest('kernel without PIDFD_THREAD (before 6.9)')
        self.assertEqual(pick(after, 'tpidfd_'), {'tpidfd_supported': '1', 'tpidfd_leader': 'EBADF',
                                                  'tpidfd_worker': 'EBADF', 'tpidfd_process': '0'})

    def test_f8_registration_reads_only_a_live_parent_and_a_live_process(self):
        before, _ = run('before', 'ctor-checks')
        self.assertEqual(before['ctor_dead_parent_adopted'], '1', before)   # REPRODUCED: a dead entry adopted as parent
        self.assertEqual(before['ctor_exited_registered'], '1', before)     # REPRODUCED: an entry for an exited process
        after, _ = run('after', 'ctor-checks')
        self.assertEqual(pick(after, 'ctor_'), {'ctor_child_outcome': 'ok', 'ctor_dead_parent_adopted': '0',
                                                'ctor_dead_parent_task_inherited': '0', 'ctor_exited_outcome': 'dropped',
                                                'ctor_exited_registered': '0'})

    def test_f3_task_identity_while_the_task_is_replaced_and_freed(self):
        after, _ = run('after', 'task-identity-race')
        self.assertEqual((after['race_rounds'], after['race_replies_nonzero'], after['race_task_faults']), ('30', '1', '0'),
                         after)

    def test_d261_debug_list_calls(self):
        before, _ = run('before', 'debug-list')
        self.assertEqual((before['debug_code'], before['debug_listed_ports']), ('0', '3'), before)   # REPRODUCED: anyone lists
        self.assertEqual(before['debug_server_fds_left_open'], '1', before)   # REPRODUCED: the pipe's write end leaks
        after, _ = run('after', 'debug-list')
        self.assertEqual(pick(after, 'debug_'), {'debug_code': str(-ENOSYS), 'debug_listed_ports': '0',
                                                 'debug_server_fds_left_open': '0'})

    def test_d262_tracing_calls(self):
        before, _ = run('before', 'tracer-calls')
        self.assertEqual((before['trace_stranger_set_tracer'], before['trace_stranger_became_tracer']), ('0', '1'), before)
        self.assertEqual((before['trace_stranger_sigexc'], before['trace_stranger_sigexc_applied']), ('0', '1'), before)
        self.assertEqual((before['trace_stranger_thupdate'], before['trace_stranger_signal_queued']), ('0', '1'), before)
        after, _ = run('after', 'tracer-calls')
        self.assertEqual(pick(after, 'trace_'), {
            'trace_stranger_set_tracer': str(EPERM), 'trace_stranger_became_tracer': '0',
            'trace_stranger_sigexc': str(EPERM), 'trace_stranger_sigexc_applied': '0',
            'trace_stranger_thupdate': str(EPERM), 'trace_stranger_signal_queued': '0',
            'trace_parent_attach': '0', 'trace_parent_sigexc': '0', 'trace_me_names_stranger': str(EPERM),
            'trace_me_names_parent': '0', 'trace_self_sigexc': '0'})

    def test_d303_the_donor_task_is_read_locked_and_retained(self):
        # security read of #2169: a second layer behind Identity::live (no deterministic race isolates it), pinned by text: the
        # donor's task is read under its lock, only while its death is not recorded, retained across the copy, then released
        ctor = body_of(source('process.cpp', True), 'DarlingServer::Process::Process(ID id, NSID nsid, Architecture architecture, int pipe):')
        lock = ctor.index('std::shared_lock donorLock(portDonor->_rwlock);')
        self.assertLess(lock, ctor.index('if (!portDonor->_dead && portDonor->_dtapeTask) {'))
        self.assertLess(ctor.index('dtape_task_retain(donorTask);'), ctor.index('_dtapeTask = dtape_task_create(parentProcess ? parentProcess->_dtapeTask : donorTask'))
        self.assertLess(ctor.index('_dtapeTask = dtape_task_create('), ctor.index('dtape_task_release(donorTask);'))
        self.assertNotIn('portDonor->_dtapeTask, _nspid', ctor)

    def test_d263_port_donor(self):
        before, _ = run('before', 'port-donor')
        # REPRODUCED: any registered same-uid process (an entry already marked dead still gave its task, unlocked)
        self.assertEqual(set(pick(before, 'donor_').values()), {'1'}, before)
        self.assertEqual(len(pick(before, 'donor_')), 19, before)
        after, _ = run('after', 'port-donor')
        self.assertEqual(pick(after, 'donor_'), {
            'donor_device_root': '1', 'donor_app_child': '0', 'donor_dead_root': '0',
            # D303 (#2169): DisplayHost's stages below a live root, every one running the root's image, at most three down
            'donor_root_with_path': '1', 'donor_stage_1': '1', 'donor_stage_3': '1',
            # still refused: too deep, an app, its child, a daemon, the image under an app, another root's image, no
            # image yet, a dead stage between, a dead root
            'donor_stage_4_deep': '0', 'donor_app': '0', 'donor_app_forked_child': '0', 'donor_daemon': '0',
            'donor_stage_path_below_app': '0', 'donor_other_root_image': '0', 'donor_no_path': '0',
            'donor_stage_dead_parent': '0', 'donor_stage_dead_root': '0',
            'donor_no_paths': '0', 'donor_parent_entry_gone': '0', 'donor_entry_dead': '0',
            # the documented residual: a process reports its own path, so one claiming DisplayHost's offers its own ports
            'donor_claimed_path': '1'})


if __name__ == '__main__':
    unittest.main()
