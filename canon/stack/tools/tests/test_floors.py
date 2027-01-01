"""The machine floors are stated once: kit/install.sh's block and frostline_hostcheck.py's two memory numbers must agree,
and the installer must refuse, warn and accept at the sizes the block says (setup 5 of canon4.37.9)."""
import importlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_hostcheck as H  # noqa: E402

INSTALL = (TOOLS.parent / 'kit/install.sh').read_text()


def shell_number(name):
    found = re.findall(r'^%s=(\d+)\b' % name, INSTALL, re.M)
    assert len(found) == 1, (name, found)
    return int(found[0])


class Floors(unittest.TestCase):
    def test_the_two_files_state_the_same_memory_floors(self):
        self.assertEqual(shell_number('FLOOR_MEM_MIB'), H.FLOOR_MEM_MIB)
        self.assertEqual(shell_number('WARN_MEM_MIB'), H.WARN_MEM_MIB)

    def test_the_doctor_checks_the_kernel_floors_the_installer_raises(self) -> None:
        self.assertEqual({k: int(v) for k, v in re.findall(r'^chk (\S+) (\d+)$', INSTALL, re.M)}, H.KERNEL_FLOORS)

    def test_a_kernel_limit_under_its_floor_is_named_with_the_command(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            for key, floor in H.KERNEL_FLOORS.items():
                path = Path(root, *key.split('.'))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f'{floor}\n')
            self.assertEqual(H.kernel_limits_check(root)['status'], 'ok')
            Path(root, 'vm', 'max_map_count').write_text('262144\n')
            row = H.kernel_limits_check(root)
            self.assertEqual(row['status'], 'warn')
            self.assertIn('sudo sysctl -w vm.max_map_count=1048576', row['fix'])
            self.assertTrue(row['fix'].startswith('on the machine that runs this container: '))   # the test's files are not root's

    def test_an_8_gib_machine_passes_with_a_warning_and_a_12_gib_machine_without(self):
        # MemTotal of machines sold as 8, 12 and 16 GiB (about 3 % goes to the kernel and firmware), in MiB
        self.assertLess(shell_number('FLOOR_MEM_MIB'), 7.7 * 1024)
        self.assertGreater(shell_number('WARN_MEM_MIB'), 7.9 * 1024)
        self.assertLess(shell_number('WARN_MEM_MIB'), 11.6 * 1024)
        self.assertGreater(shell_number('FLOOR_MEM_MIB'), 6.0 * 1024)   # the measured peak of setup

    def test_the_disk_floor_is_above_the_measured_peak_and_used_by_the_first_install_row(self):
        self.assertGreaterEqual(shell_number('FLOOR_DISK_GB'), 41)
        self.assertIn('need_gb=$FLOOR_DISK_GB', INSTALL)
        self.assertNotIn('need_gb=80', INSTALL)
        self.assertNotIn('needs 15 GiB', INSTALL)

    def test_a_runtime_in_the_shared_store_is_here_so_an_update_asks_for_launch_space_only(self) -> None:
        # 12-02, webgl-01: on a store-layout box the check saw no runtime in the account's state and asked 45 GB on every update
        function = re.search(r'^runtime_here\(\) \{\n.*?^\}\n', INSTALL, re.S | re.M)
        assert function
        self.assertIn('if runtime_here "$STATE"; then\n', INSTALL)
        self.assertNotIn('need_gb=20', INSTALL)
        with tempfile.TemporaryDirectory() as d:
            state, store, pointer = Path(d, 'state'), Path(d, 'store'), Path(d, 'pointer')
            (state / 'cache/runtimes').mkdir(parents=True)   # the empty mount point the namespace binds over
            pointer.write_text(f'{store}\n')

            def here() -> bool:
                return subprocess.run(['bash', '-c', function.group(0) + 'runtime_here "$1" "$2"', '_', str(state), str(pointer)],
                                      check=False).returncode == 0

            self.assertFalse(here())
            layer = store / 'cache/runtimes/ios-26.5-23F77-arm64'
            layer.mkdir(parents=True)
            self.assertFalse(here())   # REVIEW-2198 R6: a stale folder with no seal is no runtime
            (layer / 'receipt.json').write_text('{}')
            self.assertTrue(here())
            (layer / 'receipt.json').unlink()
            layer.rmdir()
            (state / 'cache/runtimes/ios-26.5-23F77-arm64').mkdir()
            self.assertFalse(here())
            (state / 'cache/runtimes/ios-26.5-23F77-arm64/receipt.json').write_text('{}')
            self.assertTrue(here())

    def test_the_disk_check_looks_for_the_runtime_setup_installs(self) -> None:
        # SEC-1965 H3: were the default runtime to move, the old one on a machine would lower the floor for a download of the new
        import frostline_setup as S

        self.assertIn(f'"$root/cache/runtimes/{S.DEFAULT_KEY}/receipt.json"', INSTALL)

    def test_setup_does_not_refuse_a_machine_the_installer_accepted(self):
        # the installer reads `df -BG` (GiB, rounded up): a reading of FLOOR_DISK_GB means more than FLOOR_DISK_GB - 1 GiB.
        # setup's largest ask is the disk image plus the runtime (frostline_setup.py, the DMG fallback), in bytes,
        # and it refuses when free - ask < the kept-free number the installer passes.
        import frostline_setup as S
        row = S.BUILDS[next(k for k in S.BUILDS if k.startswith('ios-26.5-23F77'))]
        ask = row['dmg_bytes'] + row['runtime_bytes'] * 1.05
        least_free = (shell_number('FLOOR_DISK_GB') - 1) * 1024 ** 3
        self.assertGreaterEqual(least_free - ask, shell_number('SETUP_KEEP_FREE_GB') * 1e9)
        self.assertIn('--min-free-gb "$SETUP_KEEP_FREE_GB"', INSTALL)
        self.assertNotIn('--min-free-gb 30', INSTALL)

    def test_the_ci_floor_fits_setups_streamed_route_and_only_that(self) -> None:
        # --no-prewarm (the GitHub Action): the floor covers setup's streamed route (frostline_fetch.py, need(... 1.05, "setup"))
        # with the kept-free number; the DMG fallback asks for more and refuses with setup's own words. The Action's make-room
        # reads this number, so a runner deletes no more than the installer will ask for.
        import frostline_setup as S
        row = S.BUILDS[next(k for k in S.BUILDS if k.startswith('ios-26.5-23F77'))]
        ci = shell_number('FLOOR_DISK_NO_PREWARM_GB')
        self.assertGreaterEqual((ci - 1) * 1024 ** 3 - row['runtime_bytes'] * 1.05, shell_number('SETUP_KEEP_FREE_GB') * 1e9)
        self.assertLess(ci, shell_number('FLOOR_DISK_GB'))
        self.assertIn('elif [ "$PREWARM" = 0 ]; then need_gb=$FLOOR_DISK_NO_PREWARM_GB;', INSTALL)

    def test_only_a_first_install_with_no_prewarm_is_a_single_use_machine(self) -> None:
        # it turns page-order records off (/etc/frostline/readahead); an update with --no-prewarm (`update --no-warm`) must not
        start = INSTALL.index('need_gb=0 why_gb=""')
        block = INSTALL[start : INSTALL.index('; fi\n', INSTALL.index('else need_gb=$FLOOR_DISK_GB', start)) + 5]

        def single_use(runtime: bool, prewarm: int) -> str:
            head = (f'runtime_here(){{ return {0 if runtime else 1}; }}\n'
                    f'SINGLE_USE=0 PREWARM={prewarm} FLOOR_DISK_GB=45 FLOOR_DISK_NO_PREWARM_GB=36 KIT_DIR=0 KIT=/nonexistent\n')
            done = subprocess.run(['bash', '-c', head + block + 'echo $SINGLE_USE'], capture_output=True, text=True, check=True)
            return done.stdout.split()[-1]

        self.assertEqual(single_use(False, 0), '1')
        self.assertEqual(single_use(False, 1), '0')
        self.assertEqual(single_use(True, 0), '0')
        self.assertIn('  if [ "$SINGLE_USE" = 1 ]; then\n    doit "Page-order records off', INSTALL)  # install.sh readahead_policy



class UpdateFloor(unittest.TestCase):
    """12-06, team box: 15 GB free, a 0.25 GB kit and an unchanged cache key were refused at a flat 20 GB, then `--force` left the
    upgrade half applied because the Self-test (doctor's own 20 GB) failed before the members' sync and the prunes."""

    def test_the_floor_is_written_in_one_place(self) -> None:
        """12-23: a shared cache kept 4 GB free by its own rule and every launch asked for 10, so an update with 13 GB free was the
        last thing the machine did. Installer, takeover, build, launch and doctor read frostline_config.LAUNCH_FLOOR_GB."""
        import frostline_config as C
        cfg = SimpleNamespace(installed=True, state='/nonexistent')
        with mock.patch.dict('os.environ', {}, clear=False), mock.patch.object(C, 'image_profile', return_value=False), \
                mock.patch.object(C, 'LAUNCH_FLOOR_GB', 7.0):
            os.environ.pop('FROSTLINE_MIN_FREE_GB', None)
            self.assertEqual(C.min_free_gb(cfg), 7.0)
        self.assertNotRegex(INSTALL, r'LAUNCH_FLOOR_GB=')
        self.assertEqual(INSTALL.count('frostline_config.py LAUNCH_FLOOR_GB'), 2)   # kit_room: the installed kit's number, the new one's
        root = TOOLS.parents[2]
        launch = (root / 'canon/stack/runner/launch.py').read_text()
        self.assertIn("os.environ['FROSTLINE_MIN_FREE_GB'] = '%g' % FC.min_free_gb(pcfg)", launch)
        self.assertLess(launch.index("os.environ['FROSTLINE_MIN_FREE_GB'] ="), launch.index('for k in runner_switches('))
        sys.path.insert(0, str(TOOLS.parent / 'runner'))
        L = importlib.import_module('launch')
        self.assertIn('FROSTLINE_MIN_FREE_GB', L.runner_switches())   # so it reaches the cache's code
        carry = (root / 'runtime/ui-runtime-inputs/dyld_store_carry.py').read_text()
        self.assertIn("FLOOR_ENV = 'FROSTLINE_MIN_FREE_GB'", carry)
        self.assertNotRegex(carry + (root / 'runtime/ui-runtime-inputs/dyld_cache.py').read_text(), r'(?m)^\w*FLOOR\w* = [\d(]')
        self.assertIn('else FC.min_free_gb(cfg) if cfg.installed else FC.LAUNCH_FLOOR_GB', (TOOLS / 'frostline_hostcheck.py').read_text())

    def test_doctors_disk_check_asks_the_launch_floor_so_the_self_test_agrees_with_the_installer(self) -> None:
        core = (TOOLS / 'frostline_core.py').read_text()
        self.assertIn('need = FC.min_free_gb(CFG) if INSTALLED else 20', core)
        self.assertNotIn('else 20   # canon4.26', core)

    def test_a_failing_self_test_ends_the_install_only_after_every_step_ran(self) -> None:
        doit = re.search(r'^doit\(\) \{.*?^\}\n', INSTALL, re.S | re.M)
        soft = re.search(r'^doit_soft\(\) .*$', INSTALL, re.M)
        assert doit and soft
        with tempfile.TemporaryDirectory() as top:
            script = (f'PHASE=apply VERBOSE=0 LOG={top}/log G= R= D= N= OKM=ok BADM=bad\nlog(){{ :; }}\n{doit.group(0)}\n{soft.group(0)}\n'
                      + 'SELFTEST_FAILED=0\ndoit_soft "Self-test" false\necho "after:$SELFTEST_FAILED"\n')
            done = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('after:1', done.stdout)   # the next step runs, and the failure is remembered
        # the call site: soft, ahead of the members' steps and the prunes that it gates; the failure ends the install after them
        at = INSTALL.index('doit_soft "Self-test"')
        self.assertEqual(INSTALL.count('"Self-test"'), 1)
        self.assertNotIn('\n  doit "Self-test"', INSTALL)
        for step in ('MEMBERS_MOVE=1', 'prune_retired_kits "$keep"', 'prune_shared_caches "$(readlink -f -- "$PREFIX")"'):
            self.assertLess(at, INSTALL.index(step), step)
        end = INSTALL.index('[ "${SELFTEST_FAILED:-0}" = 0 ] || { selftest_end; exit 4; }')
        self.assertLess(INSTALL.index('prune_shared_caches "$(readlink -f -- "$PREFIX")"'), end)
        self.assertLess(end, INSTALL.index('Frostline is installed', end))
        self.assertNotIn('sudo frostline update --rollback', INSTALL)   # update refuses sudo
        self.assertNotIn('the upgrade is applied in full', INSTALL)


class SelfTestGate(unittest.TestCase):
    """REV-2217: with the Self-test soft, a direct install (no --keep-prev) of a failing kit moved every member onto it and pruned
    the previous kit. A failed Self-test still ends the install with an error (exit 4), and before that moves no running member, makes no new
    team box and keeps the previous kit."""

    @staticmethod
    def run_block(block: str, env: str) -> subprocess.CompletedProcess:
        stubs = ('set -euo pipefail\nwarn(){ echo "WARN $1: ${2:-}"; }\ndoit(){ echo "DOIT $1"; }\n'
                 'prune_retired_kits(){ echo "PRUNE keep_prev=$1"; }\nprune_shared_caches(){ echo "PRUNE caches"; }\n')
        return subprocess.run(['bash', '-c', stubs + env + block], capture_output=True, text=True)

    def members_block(self, top: str) -> str:
        start = INSTALL.index('# A failed Self-test moves no running member onto the new kit')
        block = INSTALL[start : INSTALL.index('# #2133: the host\'s /var/lib/frostline is a mount point', start)]
        team = Path(top, 'team.json')
        # the team box's file, at a path the test owns
        return block.replace('/etc/frostline/team.json', str(team))

    def test_a_failed_self_test_moves_no_member_onto_the_new_kit(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            block = self.members_block(top)
            Path(top, 'team.json').write_text('{}')
            env = f'PHASE=apply TEAM=0 PREFIX={top}/kit BOX_SLOTS=24 ACCOUNT=a WRAP=w WORK={top}\n'
            passed = self.run_block(block, env + 'SELFTEST_FAILED=0\n')
            Path(top, 'silent').write_text('m2, m3')
            silent = self.run_block(block, env + 'SELFTEST_FAILED=0\n')
            Path(top, 'silent').write_text('')
            failed = self.run_block(block, env + 'SELFTEST_FAILED=1\n')
            Path(top, 'team.json').unlink()
            fresh = self.run_block(block, env.replace(' TEAM=0', ' TEAM=1') + 'SELFTEST_FAILED=1\n')
            fresh_ok = self.run_block(block, env.replace(' TEAM=0', ' TEAM=1') + 'SELFTEST_FAILED=0\n')
        self.assertIn("DOIT The members' cores and serves", passed.stdout, passed.stderr)
        self.assertNotIn('WARN', passed.stdout)
        self.assertEqual(silent.returncode, 0, silent.stderr)
        self.assertIn('WARN team members: the systemd of m2, m3 did not answer', silent.stdout)
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertNotIn('DOIT', failed.stdout)
        self.assertIn('WARN team members: their running cores and serves are not restarted on this kit', failed.stdout)
        self.assertNotIn('DOIT', fresh.stdout)   # a new team box is not made on it
        self.assertIn('WARN team box: not made: the self-test failed', fresh.stdout)
        self.assertIn('DOIT Team box: a is the first administrator', fresh_ok.stdout, fresh_ok.stderr)

    def test_the_rollback_is_offered_only_to_a_kit_with_per_user_cores(self) -> None:
        # REV-2315 N1: a box moved from the 4.38 service-user layout (now, or on an earlier run) must not roll back to that kit
        end = re.search(r'^selftest_end\(\) \{.*?^\}\n', INSTALL, re.S | re.M)
        assert end
        block = 'R= G= D= N= B= BADM=x LOG=/log WORK=/nonexistent\n' + end.group(0) + 'selftest_end\n'
        with tempfile.TemporaryDirectory() as top:
            tools = Path(top, 'prev/stack/tools')
            tools.mkdir(parents=True)
            old = self.run_block(block, f'KITS={top} OLD_LAYOUT=0\n')   # the 4.38 kit as prev: the re-run after a move
            tools.joinpath('frostline_nsd.py').write_text('')
            new = self.run_block(block, f'KITS={top} OLD_LAYOUT=0\n')
            moving = self.run_block(block, f'KITS={top} OLD_LAYOUT=1\n')
        self.assertTrue(new.stdout.endswith('Go back: frostline update --rollback\n'), (new.stdout, new.stderr))   # the last line
        for done in (old, moving):
            self.assertNotIn('rollback', done.stdout, done.stderr)
        self.assertIn('Do not roll back: the previous kit predates per-user cores', moving.stdout)

    def test_a_failed_self_test_keeps_the_previous_kit_and_fails_the_install(self) -> None:
        start = INSTALL.index('if [ "$RUN_SETUP" = 1 ] && [ -d "$KITS" ]; then\n  # the previous kit stays')
        block = INSTALL[start : INSTALL.index('ELAPSED=', start)]
        with tempfile.TemporaryDirectory() as top:
            mark = Path(top, '.unfinished')
            mark.touch()
            env = f'PHASE=apply RUN_SETUP=1 KITS={top} PREFIX={top}\nselftest_end(){{ [ ! -e {mark} ] && echo "THE WAY BACK"; }}\nfirst_start(){{ [ "$1" = worked ] && echo "$WORKED" || echo "$FAILED"; }}\nwarn(){{ echo "WARN $*"; }}\n'
            cases = {(keep, failed): self.run_block(block, env + f'WORKED=yes FAILED= KEEP_PREV={keep} SELFTEST_FAILED={failed}\n')
                     for keep in (0, 1) for failed in (0, 1)}
            unproven = self.run_block(block, env + 'WORKED= FAILED= PREWARM=0 KEEP_PREV=0 SELFTEST_FAILED=0\n')
            failed_once = self.run_block(block, env + 'WORKED= FAILED=x PREWARM=0 KEEP_PREV=0 SELFTEST_FAILED=0\n')
            self.assertFalse(mark.exists())   # it came to its end, whatever the self-test found (install.sh CORE_HOLD_SH)
        self.assertNotIn('WARN', unproven.stdout)
        self.assertIn('WARN first start the first start of this kit failed last time, and this install made none: frostline up settings', failed_once.stdout)
        self.assertEqual(failed_once.returncode, 0)
        self.assertIn('PRUNE keep_prev=1\n', unproven.stdout)   # no phone has started on this kit yet
        self.assertEqual(unproven.returncode, 0, unproven.stderr)
        for (keep, failed), done in cases.items():
            self.assertIn(f'PRUNE keep_prev={int(keep or failed)}\n', done.stdout, (keep, failed, done.stderr))
            self.assertEqual(done.returncode, 4 if failed else 0, (keep, failed, done.stderr))
            self.assertEqual(done.stdout.endswith('THE WAY BACK\n'), bool(failed))


def install_function(name: str) -> str:
    start = INSTALL.index(f'\n{name}() {{\n') + 1
    return INSTALL[start : INSTALL.index('\n}\n', start) + 3]


class TeamBounds(unittest.TestCase):
    """SEC-2425-r2 HIGH-1 / REV-2425-r7: on a team box install.sh bounds what an account can leave behind in shared memory, with the values
    the arbiter checks before it lends (frostline_arbiter.bounds_in_force)."""

    def run_team(self, top: Path, call: str, mount_rc: int = 0, nft: str = '/bin/sh') -> subprocess.CompletedProcess:
        consts = ''.join(f'{line}\n' for line in INSTALL.splitlines()
                         if line.startswith(('TEAM_TMPFS_UNIT=', 'TEAM_SYSCTL=', 'TEAM_LOGIND=', 'TEAM_SEM=')))
        consts += f'TEAM_LEFT={top}/left\nPREFIX=/opt/frostline\nTEAM_NFT={nft}\n'
        body = (consts + install_function('writable_inside') + install_function('team_tmpfs')
                + install_function('team_left') + install_function('team_tmpfs_off')).replace('/etc/', f'{top}/etc/')
        body = body.replace('/run/user/*', f'{top}/run/user/*')
        m = top / 'm'
        stubs = (
            'warn(){ echo "WARN $1: ${2:-}"; }\n'
            f'sysctl(){{ echo "sysctl $*" >> {top}/calls; }}\n'
            f'systemctl(){{ echo "systemctl $*" >> {top}/calls; }}\n'
            # the kernel refuses to give a limit to a tmpfs mounted without one (EINVAL; MEASURED in SEC-2425-r4), as mount(8) says it
            f'mount(){{ echo "mount $*" >> {top}/calls; case "${{@: -1}}" in *zero|*nofiles) echo "mount: ${{@: -1}}: wrong fs type,'
            f' bad option, bad superblock on tmpfs, missing codepage or helper program, or other error." >&2; return 32;; esac;'
            f' return {mount_rc}; }}\n'
            f'mountpoint(){{ case "${{@: -1}}" in {m}/shm|{m}/lock|{m}/run|{m}/run/lock|{m}/priv|{m}/root|"{m}/p%x"|{m}/zero|{m}/nofiles|{m}/ram|{top}/run/user/1001) true;; *) false;; esac; }}\n'
            f'findmnt(){{ case "$*" in *ramfs*) echo {m}/ram;; *) printf "%s\\n" {m}/shm {m}/lock {m}/run {m}/run/lock {m}/priv {m}/root "{m}/p%x" {m}/zero {m}/nofiles {top}/run/user/1001;; esac; }}\n'
            'df(){ echo "1B-blocks Inodes"; case "${@: -1}" in *lock) echo " 5242880 1000";; *zero) echo " 0 0";;'
            ' *nofiles) echo " 4294967296 0";; *) echo " 16642998272 4063232";; esac; }\n'
        )
        return subprocess.run(['bash', '-c', stubs + body + call], capture_output=True, text=True)

    def test_every_shared_tmpfs_and_sysv_ipc_is_bounded_at_boot_and_now(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            for name, mode in (('shm', 0o1777), ('lock', 0o1777), ('run', 0o755), ('run/lock', 0o1777), ('priv', 0o755),
                               ('root', 0o755), ('p%x', 0o1777), ('zero', 0o1777), ('nofiles', 0o1777),
                               ('ram', 0o1777)):
                (top / 'm' / name).mkdir(parents=True)
                (top / 'm' / name).chmod(mode)
            (top / 'm/priv/screen').mkdir()
            (top / 'm/priv/screen').chmod(0o1777)   # REV-2425-r7 LOW-3: a 0755 tmpfs that holds a folder anyone may write in
            (top / 'run/user/1001').mkdir(parents=True)
            (top / 'etc/systemd/system').mkdir(parents=True)
            (top / 'etc/sysctl.d').mkdir(parents=True)
            done = self.run_team(top, 'team_tmpfs; echo rc=$?; team_left\n')
            self.assertIn('rc=0', done.stdout, done.stderr)
            calls = (top / 'calls').read_text()
            first_left = (top / 'left').read_text().splitlines()
            said = done.stdout.replace(f'{top}/etc/', '/etc/')   # the harness moved every /etc/ path, the message's too
            sysctl = (top / 'etc/sysctl.d/60-frostline-team.conf').read_text()
            unit = (top / 'etc/systemd/system/frostline-team-tmpfs.service').read_text()
            logind = (top / 'etc/systemd/logind.conf.d/60-frostline-team.conf').read_text()
            (top / 'left').write_text('')
            failed = self.run_team(top, 'team_tmpfs; team_left\n', mount_rc=32)
            left = dict(line.split('\t') for line in (top / 'left').read_text().splitlines())
        sem = ' '.join(map(str, ARB.TEAM_SEM))
        for row in ('kernel.shm_rmid_forced = 1', f'kernel.sem = {sem}', f'kernel.msgmni = {ARB.TEAM_MSGMNI}',
                    f'kernel.msgmnb = {ARB.TEAM_MSGMNB}'):
            self.assertIn(row, sysctl.splitlines())
        self.assertIn(f'sysctl -q -w kernel.shm_rmid_forced=1 kernel.sem={sem} kernel.msgmni={ARB.TEAM_MSGMNI}'
                      f' kernel.msgmnb={ARB.TEAM_MSGMNB}', calls)
        gib = 1 << 30
        self.assertIn(f'mount -o remount,size={gib},nr_inodes=65536 -- {top}/m/shm', calls)
        self.assertIn(f'mount -o remount,size=5242880,nr_inodes=65536 -- {top}/m/lock', calls)   # never grown
        # SEC-2425-r4 LOW-1: a tmpfs mounted with no limit is tried once; the kernel refuses, and the terminal names what does bound it
        self.assertIn(f'mount -o remount,size={gib},nr_inodes=65536 -- {top}/m/zero', calls)
        self.assertNotIn(f'{top}/m/ram', calls)   # a ramfs takes no bound: it is said, and the arbiter lends nothing
        self.assertEqual(first_left, [f'{top}/m/zero\tunlimited', f'{top}/m/nofiles\tunlimited', f'{top}/m/ram\tramfs'])
        for t in ('zero', 'nofiles'):
            self.assertIn(f'WARN team tmpfs: {top}/m/{t} was mounted with no size or file limit, and the kernel adds none to a mounted'
                          ' tmpfs: give its mount size=1G,nr_inodes=65536 where it is made (its /etc/fstab line, its .mount unit, or'
                          ' tmp.mount for /tmp), then reboot', said)
        self.assertIn(f'WARN team tmpfs: {top}/m/ram is a ramfs anyone may write in, and a ramfs takes no bound: unmount it, and stop'
                      ' what mounts it at boot', said)
        self.assertIn('WARN team tmpfs: until then the box lends no memory past a share and each shared-cache build stays within its'
                      " member's share (frostline doctor, limits and team ls say why)", said)
        self.assertNotIn('emptied', said + failed.stdout)
        self.assertNotIn('again', said + failed.stdout)
        self.assertIn(f'-- {top}/m/priv\n', calls)
        self.assertNotIn(f'-- {top}/m/run\n', calls)   # REV-2425-r8 LOW-1: /run/lock is a mount of its own, not a folder of /run
        self.assertNotIn(f'{top}/m/root', calls)
        self.assertNotIn(f'{top}/run/user/1001\n', [c for c in calls.splitlines() if 'nr_inodes=65536' in c])
        self.assertIn(f'mount -o remount,size=512M,nr_inodes=16384 -- {top}/run/user/1001', calls)
        self.assertIn('systemctl enable -q frostline-team-tmpfs.service', calls)
        # SEC-2425-r4 r2: before anything that runs an account's jobs (a lingering manager, a session, cron, at)
        self.assertIn('Before=systemd-logind.service systemd-user-sessions.service cron.service atd.service', unit.splitlines())
        self.assertIn('WantedBy=sysinit.target', unit.splitlines())
        self.assertIn(f'ExecStart=-/usr/bin/mount -o remount,size={gib},nr_inodes=65536 {top}/m/shm', unit.splitlines())
        self.assertIn(f'{top}/m/p%%x', unit)   # REV-2425-r7 LOW-6: a % in a path is no systemd specifier
        # SEC-2425-r4 LOW-2: a raised ceiling is a persistent systemd property; the boot puts every one back to its share first
        self.assertEqual(unit.splitlines()[unit.splitlines().index('[Install]') - 1],
                         'ExecStart=/usr/bin/python3 -IB /opt/frostline/stack/tools/frostline_nsd.py fair-shares')   # a failure shows
        # the device range refuses every new connection from boot, before the namespace service first starts
        self.assertEqual(unit.splitlines()[unit.splitlines().index('[Install]') - 2],
                         'ExecStart=-/usr/bin/python3 -IB /opt/frostline/stack/tools/frostline_nsd.py forward-guard')
        self.assertEqual(logind.splitlines()[1:], ['[Login]', 'RuntimeDirectorySize=512M', 'RuntimeDirectoryInodesMax=16384'])
        self.assertIn(f'WARN team tmpfs: {top}/m/shm holds more than its bound (1 GiB, 65,536 files) now: the boot unit bounds it at the'
                      ' next boot, before anyone writes in it', failed.stdout)   # said on the terminal after the step (REV-2425-r8 M1)
        self.assertEqual((left[f'{top}/m/shm'], left[f'{top}/m/zero']), ('full', 'unlimited'))
        self.assertEqual(left[f'{top}/run/user/1001'], 'runtime')
        self.assertIn(f'WARN team tmpfs: {top}/run/user/1001 holds more than 512 MiB or 16,384 files now: it gets its bound at the next'
                      ' boot', failed.stdout)
        self.assertEqual((ARB.SHARED_TMPFS, ARB.RUNTIME_TMPFS), ((1 << 30, 65536), (512 << 20, 16384)))
        self.assertEqual(ARB.TEAM_TMPFS_WANTS, '/etc/systemd/system/sysinit.target.wants/frostline-team-tmpfs.service')

    def test_no_team_box_is_made_without_nftables(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            (top / 'etc/systemd/system').mkdir(parents=True)
            (top / 'etc/sysctl.d').mkdir(parents=True)
            done = self.run_team(top, 'team_tmpfs; echo rc=$?\n', nft=f'{top}/no/nft')
            self.assertIn('rc=1', done.stdout)
            self.assertIn(f'a team box needs nftables ({top}/no/nft)', done.stderr)
            self.assertFalse((top / 'etc/systemd/system/frostline-team-tmpfs.service').exists())
            self.assertFalse((top / 'calls').exists())   # nothing was changed

    def test_a_box_that_is_no_longer_a_team_box_loses_the_files(self) -> None:
        start = INSTALL.index('if [ "$PHASE" = apply ] && { [ -f /etc/frostline/team.json ] || [ "$TEAM" = 1 ]; }; then\n  TEAM_LEFT=')
        block = INSTALL[start : INSTALL.index('\nfi\n', start) + 4]
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            (top / 'etc/systemd/system').mkdir(parents=True)
            (top / 'etc/sysctl.d').mkdir(parents=True)
            (top / 'etc/systemd/logind.conf.d').mkdir(parents=True)
            files = [top / 'etc/systemd/system/frostline-team-tmpfs.service', top / 'etc/sysctl.d/60-frostline-team.conf',
                     top / 'etc/systemd/logind.conf.d/60-frostline-team.conf']
            for f in files:
                f.write_text('x\n')
            run = 'doit(){ echo "DOIT $1"; shift; "$@"; }\nPHASE=apply TEAM=0\n' + block.replace('/etc/', f'{top}/etc/')
            gone = self.run_team(top, run)
            left = [f for f in files if f.exists()]
            calls = (top / 'calls').read_text()
            (top / 'etc/frostline').mkdir()
            (top / 'etc/frostline/team.json').write_text('{}')
            team = self.run_team(top, run.replace('"$@"; }', 'echo /dev/shm >> "$TEAM_LEFT"; }'))
            (top / 'etc/frostline/team.json').unlink()
            fresh = self.run_team(top, run.replace('"$@"; }', 'echo; }').replace('TEAM=0', 'TEAM=1'))
        self.assertIn('DOIT Not a team box: its shared memory bounds removed', gone.stdout, gone.stderr)
        self.assertEqual(left, [])
        self.assertIn('systemctl disable -q --now frostline-team-tmpfs.service', calls)
        self.assertIn('DOIT Team box: shared memory an account can leave behind is bounded', team.stdout, team.stderr)
        self.assertIn('WARN team tmpfs: /dev/shm holds more than its bound (1 GiB, 65,536 files) now', team.stdout)
        self.assertIn('WARN team tmpfs: until then the box lends no memory past a share', team.stdout)
        # an install that makes the team box (--team) bounds it before its setup too
        self.assertIn('DOIT Team box: shared memory an account can leave behind is bounded', fresh.stdout, fresh.stderr)

    def test_the_bounds_hold_before_setup_builds_the_shared_cache(self) -> None:
        """lab 8 (12-09): setup's shared-cache build is a lease, refused while the bounds do not hold, so a team
        box's first install of this kit failed its Self-test when the bounds came after it."""
        bounds = INSTALL.index('doit "Team box: shared memory an account can leave behind is bounded" team_tmpfs')
        self.assertLess(bounds, INSTALL.index('log "RUN frostline setup"'))
        self.assertLess(bounds, INSTALL.index('doit_soft "Self-test"'))

    def test_a_rollback_puts_the_shares_back_after_the_restart_even_on_a_resumed_install(self) -> None:
        """REV-2425-r7 LOW-1: the rerun after the namespace service restarts is decided from the kits, not from a variable that only the
        install that switched kits had."""
        fn = install_function('fair_shares_from')
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            lends, plain = top / 'lends/stack/tools', top / 'plain/stack/tools'
            for t in (lends, plain):
                t.mkdir(parents=True)
            (lends / 'frostline_nsd.py').write_text('if argv == ["fair-shares"]:\n')
            (lends / 'frostline_arbiter.py').write_text('def member_ceilings(\n')
            (plain / 'frostline_nsd.py').write_text('')
            (plain / 'frostline_arbiter.py').write_text('')
            (top / 'team.json').write_text('{}')
            run = fn.replace('/etc/frostline/team.json', f'{top}/team.json')

            def answer(target: str, outgoing: str) -> str:
                return subprocess.run(['bash', '-c', run + f'fair_shares_from "{target}" "{outgoing}" || echo none'],
                                      capture_output=True, text=True).stdout.strip()

            back = answer(f'{top}/plain', f'{top}/lends')
            forward = answer(f'{top}/lends', f'{top}/plain')
            both = answer(f'{top}/lends', f'{top}/lends')
            first = answer(f'{top}/plain', '')
            (top / 'team.json').unlink()
            personal = answer(f'{top}/plain', f'{top}/lends')
        self.assertEqual(back, f'{top}/lends')
        self.assertEqual([forward, both, first, personal], ['none'] * 4)
        userns = INSTALL.index('doit "The account\'s device namespace" bash "$PREFIX/install/userns-setup.sh"')
        rerun = INSTALL.index('if from=$(fair_shares_from "$(readlink -f -- "$PREFIX")" "$(readlink -f -- "$KITS/prev" 2>/dev/null)"); then')
        self.assertLess(userns, rerun)
        self.assertNotIn('RESUME', INSTALL[userns:rerun])   # every apply, a resumed one included
        self.assertNotIn('FAIR_SHARES_FROM', INSTALL)
        calls = re.findall(r'^ *if from=\$\(fair_shares_from .*\n *(.*)$', INSTALL, re.M)   # REV-2425-r8 LOW-4 (M21, M24)
        self.assertEqual(calls, ['/usr/bin/python3 -IB "$from/stack/tools/frostline_nsd.py" fair-shares \\'] * 2)


if __name__ == '__main__':
    unittest.main()
