#!/usr/bin/env python3
"""Single-patch ablation for the identity group (lane darling-identity, review of #1294): each fix is neutralized alone
in a copy of the series (one patch line replaced, the hunk's line counts unchanged) and the host test that covers it
must then FAIL, while the unablated series passes it. A fix no test notices is a fix with no test.

  python3 canon/darling/tests/identity/ablation.py [OUT.log]      prints one line per ablation and ABLATION ok|FAILED
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SERIES = REPO / 'canon/darling/series'

# (finding, slot, patch line as it is, neutralized line, the test that must fail)
ABLATIONS = [
    ('F1 D256 guests only in the guests\' pid namespace', '0236-D256',
     '+			if (!readStatus(path, s) || s.depth != depth + guestLevel() || s.nspid[depth - 1] != credentialsPid) {',
     '+			if (!readStatus(path, s)) {', 'Holes.test_f1_nested_pid_namespace'),
    ('F2 D256 ownership before any thread', '0236-D256',
     '+		if (process->id() != requestMessage.pid()) {', '+		if (false) {',
     'Holes.test_f2_a_refused_call_changes_nothing'),
    ('D256 the factory checks the sender', '0236-D256',
     '+			if (header->pid <= 0 || own != header->pid) {', '+			if (false) {', 'Holes.test_d256_ghost_pid'),
    ('F4 D257 staleness when the socket or thread changes', '0237-D257',
     '+		if (!created && (header->number == dserver_callnum_checkin || !known || known->process() != process || '
     '!Identity::sameAddress(known->address(), requestMessage.address())) && process->linuxProcessExited()) {',
     '+		if (!created && (header->number == dserver_callnum_checkin) && process->linuxProcessExited()) {',
     'Holes.test_f4_reused_pid_without_checkin_and_the_steady_path_cost'),
    ('F8 D257 a dead parent entry is no parent', '0237-D257',
     '+			if (auto maybeParentProcess = processRegistry().lookupEntryByID(std::stoi(id)); maybeParentProcess && '
     'Identity::live(maybeParentProcess->get())) {',
     '+			if (auto maybeParentProcess = processRegistry().lookupEntryByID(std::stoi(id)); maybeParentProcess) {',
     'Holes.test_f8_registration_reads_only_a_live_parent_and_a_live_process'),
    ('F8 D257 no entry for a process that exited while registering', '0237-D257',
     '+	if (Identity::exited(pidfd)) {', '+	if (false) {',
     'Holes.test_f8_registration_reads_only_a_live_parent_and_a_live_process'),
    ('F5 D258 only a tid the kernel lists in the caller', '0238-D258',
     '+			if (!Identity::threadInProcess(requestMessage.pid(), header->tid)) {', '+			if (false) {',
     'Holes.test_f5_a_tid_the_kernel_does_not_list_in_the_caller'),
    ('F6 D258 one read in the guests\' namespace, no scan', '0238-D258',
     '+			if (guestLevel() == 0) {', '+			if (false) {',
     'Holes.test_f6_a_refused_foreign_thread_costs_the_same_whatever_the_caller_runs'),
    ('D258 a foreign registered thread is refused', '0238-D258',
     '+		if (thread->process() != process) {', '+		if (false) {', 'Holes.test_d258_another_process_thread'),
    ('F7 D259 every link read twice', '0239-D259',
     '+			for (int i = n - 2; i >= 0; --i) {', '+			for (int i = -1; i >= 0; --i) {',
     'Holes.test_d259_f7_task_for_pid_rule'),
    ('F7 D259 both entries live around the walk', '0239-D259',
     ['+			if (!live(caller) || !live(target) || !isLinuxAncestor(caller->id(), target->id())) {',
      '+			return live(caller) && live(target);'],
     ['+			if (!isLinuxAncestor(caller->id(), target->id())) {', '+			return true;'],
     'Holes.test_d259_f7_task_for_pid_rule'),
    ('F3 D260 the task read under the lock and retained', '0240-D260',
     ['+				std::shared_lock lock(target->_rwlock);', '+					dtape_task_retain(task);',
      '+				dtape_task_release(task);'], ['+				;', '+					;', '+				;'],
     'Holes.test_f3_task_identity_while_the_task_is_replaced_and_freed'),
    ('F8 D260 thread pidfds refused', '0240-D260',
     '+			if (flags < 0 || (flags & O_EXCL) != 0) {', '+			if (flags < 0) {',
     'Holes.test_f8_thread_pidfds_are_not_process_pidfds'),
    ('F1 D260 a process outside the guests\' namespace has no identity', '0240-D260',
     '+			if (info.depth != serverDepth() + guestLevel()) {', '+			if (false) {',
     'Holes.test_f1_nested_pid_namespace'),
    ('D261 debug_list_* off outside extended-debug builds', '0241-D261',
     ['+#if !DSERVER_EXTENDED_DEBUG*'], ['+#if 0'], 'Holes.test_d261_debug_list_calls'),
    ('D262 tracing calls need self, tracee or control', '0242-D262',
     '+		if (!d262MayTrace("ptrace_sigexc", d262Caller(_thread), process)) {', '+		if (false) {',
     'Holes.test_d262_tracing_calls'),
    # D263's donor condition is replaced by D303's donorStage (0283 removes that line), so D263 is ablated through D303's lines
    ('D263 a root is marked at registration', '0243-D263',
     '+	_rootProcess = !parentProcess;   // Darling D263', '+	_rootProcess = false;   // Darling D263',
     'Holes.test_d263_port_donor'),
    ('D263/D303 a root donor is alive', '0283-D303',
     '+			return Identity::live(donor.get());', '+			return true;', 'Holes.test_d263_port_donor'),
    ('D303 a stage runs the root\'s image', '0283-D303',
     '+				if (p->executablePath() != image || !Identity::live(p.get())) {',
     '+				if (!Identity::live(p.get())) {', 'Holes.test_d263_port_donor'),
    ('D303 every stage on the chain is alive', '0283-D303',
     '+				if (p->executablePath() != image || !Identity::live(p.get())) {',
     '+				if (p->executablePath() != image) {', 'Holes.test_d263_port_donor'),
    ('D303 the root is alive and has an image', '0283-D303',
     '+			if (image.empty() || !Identity::live(up.get())) {', '+			if (false) {', 'Holes.test_d263_port_donor'),
    ('D303 the root reported an image', '0283-D303',
     '+			if (image.empty() || !Identity::live(up.get())) {', '+			if (!Identity::live(up.get())) {',
     'Holes.test_d263_port_donor'),
    ('D303 a parent that left the registry ends the chain', '0283-D303',
     '+			if (!up) {', '+			if (false) {', 'Holes.test_d263_port_donor'),
    ('D303 at most three steps below the root', '0283-D303',
     '+		for (int step = 0; step < 3; ++step) {', '+		for (int step = 0; step < 4; ++step) {',
     'Holes.test_d263_port_donor'),
]


def run_test(series_dir, test):
    env = dict(os.environ, FROSTLINE_IDENTITY_SERIES=str(series_dir))
    r = subprocess.run([sys.executable, '-m', 'unittest', 'canon.stack.runner.tests.test_darling_identity.' + test],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=600)
    return r.returncode == 0, (r.stdout + r.stderr)[-1500:]


def main():
    out = open(sys.argv[1], 'w') if len(sys.argv) > 1 else sys.stdout
    only = os.environ.get('ABLATION_ONLY')   # a substring of the finding, to rerun one
    bad = ran = 0
    for finding, slot, old, new, test in ABLATIONS:
        if only and only not in finding:
            continue
        ran += 1
        work = Path(tempfile.mkdtemp(prefix='dsid-abl-'))
        try:
            for p in SERIES.glob('*.patch'):
                shutil.copy(p, work / p.name)
            patch = next(work.glob(slot + '-*.patch'))
            text = patch.read_text()
            lines = text.split('\n')
            olds, news = (old, new) if isinstance(old, list) else ([old], [new])
            # a line ending in '*' is replaced everywhere it occurs (one fix repeated in several handlers)
            missing = [o for o in olds if (o.endswith('*') and o[:-1] not in lines) or
                       (not o.endswith('*') and len([ln for ln in lines if ln == o]) != 1)]
            if missing:
                print('ABLATE %-58s line not found exactly once: %s' % (finding, missing[0][:60]), file=out)
                bad += 1
                continue
            for o, n in zip(olds, news):
                if o.endswith('*'):
                    lines = [n if ln == o[:-1] else ln for ln in lines]
                else:
                    lines[lines.index(o)] = n
            patch.write_text('\n'.join(lines))
            passed_ablated, tail = run_test(work, test)
            passed_whole, _ = run_test(SERIES, test)
            verdict = 'ok' if (passed_whole and not passed_ablated) else 'NOT-COVERED'
            bad += verdict != 'ok'
            print('ABLATE %-58s %-11s %s (whole series: %s)' % (finding, verdict, test.split('.')[-1],
                                                                 'pass' if passed_whole else 'FAIL'), file=out, flush=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    print('ABLATION %s (%d of %d)' % ('ok' if not bad else 'FAILED', ran - bad, ran), file=out)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
