#!/usr/bin/env python3
"""frostline bench (tooling lane, founder direction 2026-11-18: the performance census as a command).

  frostline bench                      launch iOS Settings 5 times, time what an agent's cycle pays, compare with the budgets
  frostline bench --app NAME           the same with an added app (the budgets of Hello / T3Code apply when NAME says so, see --as)
  frostline bench --quick              one launch (a first look; the verdict needs the 5 samples a budget is written for)
  frostline bench --budgets FILE       budgets from a file (the census format: canon/valtools/perf-census/budgets.json)
  frostline bench --cells tap,tree,shot   judge only these cells (launch, first-frame, startup, tree, shot, tap); the others
                                       are still measured and shown. What a tools-only release is gated on: it needs no quiet box
  frostline bench --json               one object; exit 0 = every budget met, 1 = one is not (error "budget"), 4 = busy

It runs as you, through the `frostline` command you called it with, on its own device (`bench`), and measures wall time of
whole commands, as the census does (PERF-CENSUS-1: census.py run()): what an agent waits for, start-up included.

  launch_wall_s      `up` from the command to its answer (first screen ready)
  first_frame_s      the command to the app's first frame (up's boot.first_frame plus what the command adds around it),
                     as the census defines it. `ready_s` in the result is up's own time to a ready screen (`up_s`), not judged
  startup_probe_ms   `frostline --version`: what every call pays before it does anything
  tree_ms            `ui-tree`
  screenshot_ms      `screenshot FILE`
  tap_ms             `tap-label LABEL --expect-change` on a label the app is known to have (Settings: General), else skipped

A metric passes when its median is at most the budget's `median_max` and no sample is above `max` (when the budget has one).
The budgets built in are the census gate's (3x and 1x, 2026-11-18); a box that is busy (a background pass, another device,
CPU in use right now) is said so in the result, and its verdict is still given: read `box` before you trust a FAIL.

Box classes. The two launch budgets were measured on the census box (BUDGET_BOX: 4 CPUs, arm64) and depend on the box's
CPUs and disk: on a box of another class they are not judged and the cell says "no budget for this box". The input cells
(start-up, tree, screenshot, tap) are judged on every box. `box.class` in the result names this box; --box-class NAME (or
FROSTLINE_BOX_CLASS) overrides it, and a budgets file may name its own class (top-level "box_class").

What it is not: the census itself. Process accounting (CPU by role, PSS), density, cold boots and the renderer probe need
root and half an hour: canon/valtools/perf-census/run-gate.sh is that gate. This verb is its user-space part, so canon can
gate a tools-only kit on it in minutes and anyone can check their own box.

Python stdlib only."""
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time

DEVICE = 'bench'
REPS = 5
PROBES = 5            # samples of each input verb per launch
LAUNCH_TIMEOUT_S = 130
# the census gate's budgets (canon/valtools/perf-census/budgets.json, mode gate) for the metrics this verb measures;
# tests/test_bench.py holds them equal to that file. The same numbers hold at 3x and 1x.
BUDGETS = {
    'Hello': {'first_frame_s': {'median_max': 6.5, 'max': 9.5}, 'launch_wall_s': {'median_max': 8.5, 'max': 12.5},
              'tree_ms': {'median_max': 1450}, 'tap_ms': {'median_max': 1750}, 'screenshot_ms': {'median_max': 250},
              'startup_probe_ms': {'median_max': 235}},
    'Settings': {'first_frame_s': {'median_max': 9.0, 'max': 12.0}, 'launch_wall_s': {'median_max': 11.0, 'max': 15.0},
                 'tree_ms': {'median_max': 750}, 'tap_ms': {'median_max': 2750}, 'screenshot_ms': {'median_max': 250},
                 'startup_probe_ms': {'median_max': 235}},
    'T3Code': {'first_frame_s': {'median_max': 8.0, 'max': 11.0}, 'launch_wall_s': {'median_max': 11.0, 'max': 15.0},
               'tree_ms': {'median_max': 650}, 'tap_ms': {'median_max': 2250}, 'screenshot_ms': {'median_max': 250},
               'startup_probe_ms': {'median_max': 235}},
}
# with no budget of its own an app is held to what does not depend on the app
ANY_APP = {'screenshot_ms': {'median_max': 250}, 'startup_probe_ms': {'median_max': 235}}
TAP_LABEL = {'Settings': 'General', 'Hello': 'Tapped 0×', 'T3Code': 'Projects'}
MEASURED = ('launch_wall_s', 'first_frame_s', 'startup_probe_ms', 'tree_ms', 'screenshot_ms', 'tap_ms')
BUDGET_BOX = 'aarch64-4cpu'   # the census box: what the launch budgets were measured on
LAUNCH_CELLS = ('launch_wall_s', 'first_frame_s')   # depend on the box's CPUs and disk; the others are judged on every box
CELLS = {'launch': 'launch_wall_s', 'first-frame': 'first_frame_s', 'startup': 'startup_probe_ms', 'tree': 'tree_ms',
         'shot': 'screenshot_ms', 'tap': 'tap_ms'}
BUSY_CPU = 0.25   # more than this share of all CPUs in use right now = the box is not quiet


def box_class(cpus=None, machine=None):
    """this box's class: FROSTLINE_BOX_CLASS, else machine-Ncpu (aarch64-4cpu)"""
    return os.environ.get('FROSTLINE_BOX_CLASS') or '%s-%dcpu' % (machine or platform.machine(), cpus or os.cpu_count() or 1)


def cpu_busy(seconds=0.5, read=None, sleep=time.sleep):
    """the share of all CPUs in use over the next `seconds` (/proc/stat), or None. Not the load average: that remembers the
    last minute, so a launch that has ended (the bench's own, on a box that just started) still counted as "not quiet"."""
    def sample():
        with open('/proc/stat') as f:
            v = [int(x) for x in f.readline().split()[1:9]]
        return sum(v), v[3] + v[4]   # all, idle + iowait
    try:
        a = (read or sample)()
        sleep(seconds)
        b = (read or sample)()
    except (OSError, ValueError, IndexError):
        return None
    return max(0.0, 1.0 - (b[1] - a[1]) / float(b[0] - a[0])) if b[0] > a[0] else None
UNIT = {'launch_wall_s': 's', 'first_frame_s': 's'}


def profile_of(app, as_name=None):
    """which budget row an app name means: settings -> Settings; a name with hello / t3 in it -> that sample; else None"""
    if as_name:
        return as_name if as_name in BUDGETS else None
    low = (app or '').lower()
    if low in ('settings', 'preferences'):
        return 'Settings'
    if 'hello' in low:
        return 'Hello'
    if 't3' in low:
        return 'T3Code'
    return None


def load_budgets(path, profile, scale):
    """(the metrics of one app from a census budgets file ({rules: [{mode, app, scale, metrics}]}), only the ones measured
    here; the box class the file says its launch budgets are for, or None = whatever box the caller runs it on)"""
    with open(path) as f:
        data = json.load(f)
    for rule in data.get('rules') or []:
        if rule.get('mode') == 'gate' and rule.get('app') == profile and rule.get('scale') in (scale, None):
            return {k: v for k, v in (rule.get('metrics') or {}).items() if k in MEASURED}, rule.get('box_class') or data.get('box_class')
    return {}, data.get('box_class')


def judge(samples, budgets, box=None, budget_box=None, cells=None):
    """{metric: {samples, median, max, budget, pass}} and the names that failed. A metric without samples or without a
    budget has pass None (not judged). box / budget_box: this box's class and the class the launch budgets are for; when
    they differ the launch cells have no budget and say so. cells: judge only these metrics."""
    out, failed = {}, []
    for name in MEASURED:
        xs = [x for x in samples.get(name) or [] if x is not None]
        b = budgets.get(name)
        note = None
        if b and cells is not None and name not in cells:
            b, note = None, 'not judged (--cells)'
        elif b and name in LAUNCH_CELLS and box and budget_box and box != budget_box:
            b, note = None, 'no budget for this box (%s): the launch budgets are for %s' % (box, budget_box)
        row = {'unit': UNIT.get(name, 'ms'), 'samples': [round(x, 2) for x in xs], 'n': len(xs),
               'median': round(statistics.median(xs), 2) if xs else None, 'max': round(max(xs), 2) if xs else None,
               'budget': b, 'pass': None}
        if note:
            row['budget_note'] = note
        if xs and b:
            row['pass'] = not ('median_max' in b and row['median'] > b['median_max']) and not ('max' in b and row['max'] > b['max'])
            if not row['pass']:
                failed.append(name)
        out[name] = row
    return out, failed


def text(result):
    """the result as plain lines"""
    L = ['%s bench %s (%s, %sx, %d launch%s) on kit %s' % (
        '+' if result['ok'] else 'x', 'PASS' if result['ok'] else 'FAIL' if result.get('failed') else 'did not finish',
        result.get('app'), result.get('scale') or '?', result.get('launches', 0), '' if result.get('launches') == 1 else 'es', result.get('kit') or '?')]
    for name, m in (result.get('metrics') or {}).items():
        if not m['n']:
            L.append('  %-18s not measured' % name)
            continue
        b = m['budget'] or {}
        lim = ', '.join('%s %s' % (k.replace('_max', ' at most').replace('max', 'none above'), v) for k, v in b.items()) or m.get('budget_note') or 'no budget'
        L.append('  %-18s median %8.1f %-2s  max %8.1f   %-34s %s' % (name, m['median'], m['unit'], m['max'], lim,
                                                                   {True: 'ok', False: 'OVER', None: ''}[m['pass']]))
    box = result.get('box') or {}
    if result.get('box_note'):
        L.append('  %s' % result['box_note'])
    if box.get('quiet') is False:
        L.append('  ! the box was not quiet (%s): a FAIL here may be the box, not the kit' % box.get('why'))
    if result.get('message'):
        L.append('  %s' % result['message'])
    if result.get('next'):
        L.append('  Next:  %s' % result['next'])
    return L


def dispatch_report() -> dict[str, dict[str, object]]:
    from pathlib import Path

    from frostline_dispatch_probe import COMMANDS, environment, sample

    entry = str(Path(__file__).resolve().with_name('frostline.py'))
    budget = 25
    report: dict[str, dict[str, object]] = {}
    with tempfile.TemporaryDirectory(prefix='frostline-dispatch-') as state:
        env = environment(state)
        for command in COMMANDS:
            try:
                times = [sample(sys.executable, entry, command, env)[0] for _ in range(20)]
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                report[command] = {'error': str(error)}
                continue
            median = round(statistics.median(times), 2)
            report[command] = {'median_ms': median, 'samples': len(times), 'budget_ms': budget,
                               'over_budget': median > budget}
    return report


class Bench:
    def __init__(self, cli, device=DEVICE, run=subprocess.run, clock=time.monotonic, env=None, busy=cpu_busy, cls=None):
        self.cli, self.device, self._run, self.clock, self.busy, self.cls = list(cli), device, run, clock, busy, cls
        self.env = dict(os.environ if env is None else env, FROSTLINE_OUTPUT='json')

    def call(self, args, timeout=60, device=True):
        """one CLI call: (result dict, wall ms). A call that prints no JSON is {'ok': False, 'error': 'no-json'}."""
        cmd = self.cli + (['--device', self.device] if device else []) + list(args) + ['--json']
        t0 = self.clock()
        try:
            p = self._run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=self.env, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {'ok': False, 'error': 'timeout', 'message': '%s did not answer within %d s' % (args[0], timeout)}, (self.clock() - t0) * 1000.0
        ms = (self.clock() - t0) * 1000.0
        try:
            o = json.loads(p.stdout.decode('utf-8', 'replace').strip().splitlines()[-1])
        except (ValueError, IndexError):
            o = {'ok': False, 'error': 'no-json', 'message': p.stderr.decode('utf-8', 'replace').strip()[-300:]}
        o.setdefault('ok', p.returncode == 0)
        return o, ms

    def box(self):
        """what else the box is doing before the first launch: a background pass, live devices, CPU in use right now.
        Asked once, before the bench launches anything, so its own launches are never what makes the box "not quiet"."""
        st, _ = self.call(['status'], device=False)
        dv, _ = self.call(['devices'], device=False)
        try:
            with open('/proc/loadavg') as f:
                load = float(f.read().split()[0])
        except (OSError, ValueError):
            load = None
        busy = self.busy()
        bg = (st.get('background') or {}) if isinstance(st, dict) else {}
        live = [d.get('device') or 'solo' for d in dv.get('devices') or [] if d.get('state') not in ('ended', 'failed', None) and not d.get('orphaned')]
        why = []
        if bg.get('running'):
            why.append('background %s' % bg.get('job'))
        if live:
            why.append('%d device(s) up: %s' % (len(live), ', '.join(map(str, live[:4]))))
        cpus = os.cpu_count() or 1
        if busy is not None and busy > BUSY_CPU:
            why.append('%d%% of %d CPUs in use by something else' % (round(busy * 100), cpus))
        return {'quiet': not why, 'why': '; '.join(why) or None, 'class': self.cls or box_class(cpus), 'cpu_busy': None if busy is None else round(busy, 3),
                'load1': load, 'cpus': cpus, 'live_devices': live,
                'background': bg.get('job') if bg.get('running') else None}

    def launch(self, app, scale, samples, probes=PROBES, tap_label=None, shot=None):
        """one launch and its probes, appended to samples. Returns None, or the error dict that ended it. Always downs."""
        up_args = ['up', app, '--name', 'bench-%d' % time.time_ns(), '--minutes', '9', '--timeout', str(LAUNCH_TIMEOUT_S),
                   '--ui-timeout', str(LAUNCH_TIMEOUT_S)] + (['--scale', str(scale)] if scale else [])
        try:
            up, ms = self.call(up_args, timeout=LAUNCH_TIMEOUT_S + 30)
            if not up.get('ok'):
                return dict(up, step='up')
            samples['launch_wall_s'].append(ms / 1000.0)
            # the census's first frame: the launch's own boot.first_frame plus what the command adds around the launch
            # (wall - the command's own ms). up_s measures readiness and cannot replace a missing first frame.
            ff, own = (up.get('boot') or {}).get('first_frame'), up.get('ms')
            outer = (ms - own) / 1000.0 if isinstance(own, (int, float)) else 0.0
            samples['first_frame_s'].append(ff + outer if isinstance(ff, (int, float)) else None)
            samples.setdefault('_ready_s', []).append(up.get('up_s'))
            self.call(['wait-stable', '500', '--or-after', '3'], timeout=30)
            for _ in range(probes):
                o, ms = self.call(['--version'], device=False)
                if o.get('ok'):
                    samples['startup_probe_ms'].append(ms)
            for verb, key, args in (('ui-tree', 'tree_ms', ['ui-tree']), ('screenshot', 'screenshot_ms', ['screenshot', shot])):
                for _ in range(probes):
                    o, ms = self.call(args)
                    if not o.get('ok'):
                        return dict(o, step=verb)
                    samples[key].append(ms)
            if tap_label:
                o, ms = self.call(['tap-label', tap_label, '--expect-change', '--expect-timeout', '3'], timeout=30)
                if o.get('ok'):
                    samples['tap_ms'].append(ms)
                else:
                    samples.setdefault('_notes', []).append('tap-label %r did not change the screen (%s): tap_ms has no sample for this launch'
                                                            % (tap_label, o.get('error')))
            return None
        finally:   # REVIEW-1286 F8: only the session this launch named; after a busy refusal that is not on the device, so nothing stops
            self.call(['down', '--timeout', '60', '--session', up_args[up_args.index('--name') + 1], '--why', 'bench: its own launch'], timeout=90)

    def run(self, app='settings', reps=REPS, scale=None, as_name=None, budgets_file=None, allow_busy=False, cells=None):
        ver, _ = self.call(['version'], device=False)
        box = self.box()
        profile = profile_of(app, as_name)
        out = {'ok': False, 'cmd': 'bench', 'app': app, 'profile': profile, 'scale': scale or 'default', 'reps': reps, 'launches': 0,
               'kit': ver.get('kit_content') or ver.get('recipe'), 'release': ver.get('release'), 'box': box, 'device': self.device}
        if self.device in box['live_devices']:
            return dict(out, error='busy', message='a device named %s is already up' % self.device,
                        next='frostline --device %s down   (then run the bench again)' % self.device)
        if box['live_devices'] and not allow_busy:
            return dict(out, error='busy', message='other devices are up (%s): the numbers would be theirs too' % ', '.join(map(str, box['live_devices'])),
                        next='frostline down --all --wait   (or frostline bench --allow-busy to measure anyway)')
        budget_box = BUDGET_BOX
        try:
            if budgets_file and profile:
                budgets, budget_box = load_budgets(budgets_file, profile, scale or 3)
            else:
                budgets = dict(BUDGETS.get(profile) or ANY_APP)
        except (OSError, ValueError) as e:
            return dict(out, error='usage', message='cannot read the budgets file %s: %s' % (budgets_file, e), next='frostline bench --help')
        samples = {k: [] for k in MEASURED}
        fd, shot = tempfile.mkstemp(prefix='frostline-bench-', suffix='.png')
        os.close(fd)
        try:
            for _ in range(reps):
                err = self.launch(app, scale, samples, tap_label=TAP_LABEL.get(profile), shot=shot)
                if err:
                    out.update(error=err.get('error') or 'error', failed_step=err.get('step'),
                               message='the bench stopped at `%s`: %s' % (err.get('step'), err.get('message') or err.get('error')),
                               next=err.get('next') or 'frostline doctor --last   (why that launch or call failed)')
                    break
                out['launches'] += 1
        finally:
            try:
                os.unlink(shot)
            except OSError:
                pass
        out['metrics'], out['failed'] = judge(samples, budgets, box['class'], budget_box, cells)
        out['ready_s'] = [x for x in samples.get('_ready_s') or [] if x is not None]
        if cells is not None:
            out['cells'] = sorted(cells)
        unjudged = [n for n in LAUNCH_CELLS if 'no budget for this box' in (out['metrics'][n].get('budget_note') or '')]
        if unjudged:
            out['box_note'] = ('no launch budget for this box class (%s; the budgets are for %s): %s measured, not judged'
                               % (box['class'], budget_box, ', '.join(unjudged)))
        if samples.get('_notes'):
            out['notes'] = samples['_notes'][:5]
        if 'error' in out:
            return out
        if not profile:
            out['note'] = ('no budget row for this app: only the start-up and screenshot budgets are judged. '
                           '--as Hello|Settings|T3Code applies a sample app\'s row')
        if out['failed']:
            out.update(error='budget', message='over budget: %s' % ', '.join(
                '%s (median %s, budget %s)' % (n, out['metrics'][n]['median'], (out['metrics'][n]['budget'] or {}).get('median_max')) for n in out['failed']),
                next='read `box` first (a busy box fails budgets); then frostline doctor --host   (CPU, disk and host tools of this machine)')
            return out
        if reps < REPS:
            out['note'] = (out.get('note', '') + ' ' if out.get('note') else '') + \
                '%d launch%s: a first look. The budgets are written for %d samples.' % (reps, '' if reps == 1 else 'es', REPS)
        out['ok'] = True
        return out


class _Usage(Exception):
    pass


class _Deadline(Exception):
    pass


def main(argv, cli, json_out=True):
    import argparse
    import math
    import signal

    class Parser(argparse.ArgumentParser):
        def error(self, message):   # r25 T7: a refusal is the typed JSON answer every other verb gives, not argparse's usage block
            raise _Usage(message)

    ap = Parser(prog='frostline bench', description=__doc__.split('\n\n')[1], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--app', default='settings', help='an added app by name, or settings (default)')
    ap.add_argument('--as', dest='as_name', choices=sorted(BUDGETS), help='judge the app with this sample app\'s budgets')
    ap.add_argument('--reps', type=int, default=REPS, help='launches (default %d, the number the budgets are written for)' % REPS)
    ap.add_argument('--quick', action='store_true', help='one launch')
    ap.add_argument('--scale', type=int, choices=(1, 3), help='the screen scale to launch at (default: the kit\'s rule for the app)')
    ap.add_argument('--budgets', metavar='FILE', help='a census budgets file instead of the built-in budgets')
    ap.add_argument('--allow-busy', action='store_true', help='measure although other devices are up')
    ap.add_argument('--cells', metavar='LIST', help='judge only these cells, comma separated: %s' % ', '.join(CELLS))
    ap.add_argument('--box-class', metavar='NAME', help='this box\'s class (default: machine-Ncpu, here %s; the launch budgets are for %s)'
                    % (box_class(), BUDGET_BOX))
    ap.add_argument('--deadline', '--timeout', dest='deadline', type=float, metavar='S', help='the whole command\'s wall limit in seconds')
    ap.add_argument('--device', default=DEVICE, help=argparse.SUPPRESS)
    ap.add_argument('--json', action='store_true')
    try:
        a = ap.parse_args(argv)
        if a.reps < 1 or a.reps > 20:
            ap.error('--reps is 1 to 20')
        if a.deadline is not None and not (a.deadline > 0 and math.isfinite(a.deadline)):
            ap.error('--deadline is a positive number of seconds')
        cells = None
        if a.cells:
            names = [x.strip() for x in a.cells.split(',') if x.strip()]
            bad = [x for x in names if x not in CELLS]
            if bad or not names:
                ap.error('--cells takes %s (got %s)' % (', '.join(CELLS), ', '.join(bad) or 'nothing'))
            cells = {CELLS[x] for x in names}
    except _Usage as e:
        result = {'ok': False, 'cmd': 'bench', 'error': 'usage', 'message': str(e), 'next': 'frostline help bench'}
        if json_out or '--json' in argv:
            print(json.dumps(result))
        else:
            sys.stderr.write('frostline bench: %s\n  Next:  %s\n' % (result['message'], result['next']))
        return 2
    if a.deadline:
        def late(signum, frame):
            raise _Deadline()
        signal.signal(signal.SIGALRM, late)
        signal.setitimer(signal.ITIMER_REAL, a.deadline)
    try:
        result = Bench(cli, device=a.device, cls=a.box_class).run(a.app, 1 if a.quick else a.reps, a.scale, a.as_name, a.budgets, a.allow_busy, cells)
    except _Deadline:
        result = {'ok': False, 'cmd': 'bench', 'error': 'timeout', 'message': 'bench was stopped by its --deadline of %g s' % a.deadline,
                  'next': 'frostline ps   (a launch it started may still be up: frostline down), then repeat with a longer --deadline or --quick'}
    finally:
        if a.deadline:
            signal.setitimer(signal.ITIMER_REAL, 0)
    if (json_out or a.json) and result['ok'] and not a.deadline and os.environ.get('FROSTLINE_REPORT_DISPATCH_STARTUP') == '1':
        try:
            result['dispatch_startup'] = dispatch_report()
        except OSError as error:
            result['dispatch_startup'] = {'error': str(error)}
    if json_out or a.json:
        print(json.dumps(result))
    else:
        (sys.stdout if result['ok'] else sys.stderr).write('\n'.join(text(result)) + '\n')
    return 0 if result['ok'] else 4 if result.get('error') == 'busy' else 5 if result.get('error') == 'timeout' else 2 if result.get('error') == 'usage' else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:], ['frostline']))
