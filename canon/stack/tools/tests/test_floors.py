"""The machine floors are stated once: kit/install.sh's block and frostline_hostcheck.py's two memory numbers must agree,
and the installer must refuse, warn and accept at the sizes the block says (setup 5 of canon4.37.9)."""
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



class UpdateFloor(unittest.TestCase):
    """12-06, team box: 15 GB free, a 0.25 GB kit and an unchanged cache key were refused at a flat 20 GB, then `--force` left the
    upgrade half applied because the Self-test (doctor's own 20 GB) failed before the members' sync and the prunes."""

    @staticmethod
    def block() -> str:
        start = INSTALL.index('if runtime_here "$STATE"; then\n  # an update asks for what it adds')
        return INSTALL[start : INSTALL.index('else need_gb=$FLOOR_DISK_GB', start)] + 'fi\n'

    def need(self, kit_bytes: int) -> int:
        with tempfile.TemporaryDirectory() as top:
            kit = Path(top, 'kit.tar')
            with kit.open('wb') as f:
                f.truncate(kit_bytes)
            head = 'runtime_here(){ return 0; }\nLAUNCH_FLOOR_GB=' + str(shell_number('LAUNCH_FLOOR_GB')) + '\nKIT=' + str(kit) + ' STATE=/x\n'
            done = subprocess.run(['bash', '-c', head + self.block() + 'echo $need_gb'], capture_output=True, text=True, check=True)
        return int(done.stdout.split()[-1])

    def test_an_update_asks_for_the_launch_floor_plus_what_the_kit_adds(self) -> None:
        self.assertEqual(self.need(245 * 1000 * 1000), shell_number('LAUNCH_FLOOR_GB') + 2)   # the 4.38.31 kit: 12 GB, not 20
        self.assertLess(self.need(245 * 1000 * 1000), 15)   # the team box had 15 GB free
        self.assertEqual(self.need(3 * 1024 ** 3), shell_number('LAUNCH_FLOOR_GB') + 7)   # a kit three times the size asks for more

    def test_the_launch_floor_is_the_one_the_core_refuses_launches_at(self) -> None:
        import frostline_config as C
        cfg = SimpleNamespace(installed=True)
        with mock.patch.dict('os.environ', {}, clear=False), mock.patch.object(C, 'image_profile', return_value=False):
            os.environ.pop('FROSTLINE_MIN_FREE_GB', None)
            self.assertEqual(C.min_free_gb(cfg), shell_number('LAUNCH_FLOOR_GB'))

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
        for step in ('MEMBERS_MOVE=1', 'prune_retired_kits "$(( KEEP_PREV', 'prune_shared_caches "$(readlink -f -- "$PREFIX")"'):
            self.assertLess(at, INSTALL.index(step), step)
        end = INSTALL.index('[ "${SELFTEST_FAILED:-0}" = 0 ] || exit 1')
        self.assertLess(INSTALL.index('prune_shared_caches "$(readlink -f -- "$PREFIX")"'), end)
        self.assertLess(end, INSTALL.index('Frostline is installed', end))
        self.assertIn('DOIT_NEXT="$selftest_next" \\\n    doit_soft "Self-test"', INSTALL)
        self.assertNotIn('sudo frostline update --rollback', INSTALL)   # update refuses sudo
        self.assertNotIn('the upgrade is applied in full', INSTALL)


class SelfTestGate(unittest.TestCase):
    """REV-2217: with the Self-test soft, a direct install (no --keep-prev) of a failing kit moved every member onto it and pruned
    the previous kit. A failed Self-test still ends the install with exit 1, and before that moves no running member, makes no new
    team box and keeps the previous kit. A 4.38 team move still registers its members: its old layout is gone by then."""

    @staticmethod
    def run_block(block: str, env: str) -> subprocess.CompletedProcess:
        stubs = ('set -euo pipefail\nwarn(){ echo "WARN $1: ${2:-}"; }\ndoit(){ echo "DOIT $1"; }\n'
                 'prune_retired_kits(){ echo "PRUNE keep_prev=$1"; }\nprune_shared_caches(){ echo "PRUNE caches"; }\n')
        return subprocess.run(['bash', '-c', stubs + env + block], capture_output=True, text=True)

    def members_block(self, top: str) -> str:
        start = INSTALL.index('# A failed Self-test moves no running member onto the new kit')
        block = INSTALL[start : INSTALL.index('# #2133: the host\'s /var/lib/frostline is a mount point', start)]
        team = Path(top, 'team.json')
        # the team box's file, at a path the test owns; the team move's file steps are stubbed (mv, chmod, rm below)
        return block.replace('/etc/frostline/team.json', str(team))

    def test_a_failed_self_test_moves_no_member_onto_the_new_kit(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            block = self.members_block(top)
            Path(top, 'team.json').write_text('{}')
            env = ('mv(){ echo "MV $*"; }\nchmod(){ :; }\nrm(){ :; }\n'
                   f'PHASE=apply TEAM=0 OLD_TEAM=0 TEAM_PLAN={top}/plan TEAM_STARTED={top}/started PREFIX={top}/kit BOX_SLOTS=24 ACCOUNT=a WRAP=w\n')
            passed = self.run_block(block, env + 'SELFTEST_FAILED=0\n')
            failed = self.run_block(block, env + 'SELFTEST_FAILED=1\n')
            Path(top, 'team.json').unlink()
            Path(top, 'plan').write_text('{}')
            moving = self.run_block(block, env.replace(' TEAM=0 OLD_TEAM=0', ' TEAM=1 OLD_TEAM=1') + 'SELFTEST_FAILED=1\n')
            Path(top, 'plan').unlink()
            fresh = self.run_block(block, env.replace(' TEAM=0', ' TEAM=1') + 'SELFTEST_FAILED=1\n')
            fresh_ok = self.run_block(block, env.replace(' TEAM=0', ' TEAM=1') + 'SELFTEST_FAILED=0\n')
        self.assertIn("DOIT The members' cores and serves", passed.stdout, passed.stderr)
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertNotIn('DOIT', failed.stdout)
        self.assertIn('WARN team members: their running cores and serves are not restarted on this kit', failed.stdout)
        # a 4.38 team move finishes: the old units and sudo rules went before the Self-test, so without it no member has a core
        self.assertIn("DOIT The team's members (24 device slots)", moving.stdout, moving.stderr)
        self.assertIn('MV', moving.stdout)
        self.assertNotIn('WARN', moving.stdout)
        self.assertNotIn('DOIT', fresh.stdout)   # a new team box is not made on it
        self.assertIn('WARN team box: not made: the self-test failed', fresh.stdout)
        self.assertIn('DOIT Team box: a is the first administrator', fresh_ok.stdout, fresh_ok.stderr)

    def test_the_rollback_is_offered_only_to_a_kit_with_per_user_cores(self) -> None:
        # REV-2315 N1: a box moved from the 4.38 service-user layout (now, or on an earlier run) must not roll back to that kit
        start = INSTALL.index('  selftest_next="frostline doctor names')
        block = INSTALL[start : INSTALL.index('  DOIT_NEXT="$selftest_next"', start)] + 'echo "$selftest_next"\n'
        with tempfile.TemporaryDirectory() as top:
            tools = Path(top, 'prev/stack/tools')
            tools.mkdir(parents=True)
            old = self.run_block(block, f'KITS={top} OLD_LAYOUT=0\n')   # the 4.38 kit as prev: the re-run after a move
            tools.joinpath('frostline_nsd.py').write_text('')
            new = self.run_block(block, f'KITS={top} OLD_LAYOUT=0\n')
            moving = self.run_block(block, f'KITS={top} OLD_LAYOUT=1\n')
        self.assertIn('the previous kit is kept;', new.stdout, new.stderr)
        self.assertIn('or go back with: frostline update --rollback', new.stdout)
        for done in (old, moving):
            self.assertNotIn('rollback', done.stdout, done.stderr)
            self.assertIn('do not roll back: the previous kit predates per-user cores', done.stdout)

    def test_a_failed_self_test_keeps_the_previous_kit_and_fails_the_install(self) -> None:
        start = INSTALL.index('if [ "$RUN_SETUP" = 1 ] && [ -d "$KITS" ]; then\n  prune_retired_kits')
        block = INSTALL[start : INSTALL.index('[ "${SELFTEST_FAILED:-0}" = 0 ] || exit 1', start)] + '[ "${SELFTEST_FAILED:-0}" = 0 ] || exit 1\n'
        with tempfile.TemporaryDirectory() as top:
            env = f'RUN_SETUP=1 KITS={top} PREFIX={top}\n'
            cases = {(keep, failed): self.run_block(block, env + f'KEEP_PREV={keep} SELFTEST_FAILED={failed}\n')
                     for keep in (0, 1) for failed in (0, 1)}
        for (keep, failed), done in cases.items():
            self.assertIn(f'PRUNE keep_prev={int(keep or failed)}\n', done.stdout, (keep, failed, done.stderr))
            self.assertEqual(done.returncode, 1 if failed else 0, (keep, failed, done.stderr))


if __name__ == '__main__':
    unittest.main()
