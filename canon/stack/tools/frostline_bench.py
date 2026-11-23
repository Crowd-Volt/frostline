#!/usr/bin/env python3
"""frostline bench (tooling lane, founder direction 2026-11-18: the performance census as a command).

  frostline bench                      launch iOS Settings 5 times, time what an agent's cycle pays, compare with the budgets
  frostline bench --app NAME           the same with an added app (the budgets of Hello / T3Code apply when NAME says so, see --as)
  frostline bench --quick              one launch (a first look; the verdict needs the 5 samples a budget is written for)
  frostline bench --budgets FILE       budgets from a file (the census format: canon/valtools/perf-census/budgets.json)
  frostline bench --json               one object; exit 0 = every budget met, 1 = one is not (error "budget"), 4 = busy

It runs as you, through the `frostline` command you called it with, on its own device (`bench`), and measures wall time of
whole commands, as the census does (PERF-CENSUS-1: census.py run()): what an agent waits for, start-up included.

  launch_wall_s      `up` from the command to its answer (first screen ready)
  first_frame_s      the launch's own time to the first frame (up's `up_s`)
  startup_probe_ms   `frostline --version`: what every call pays before it does anything
  tree_ms            `ui-tree`
  screenshot_ms      `screenshot FILE`
  tap_ms             `tap-label LABEL --expect-change` on a label the app is known to have (Settings: General), else skipped

A metric passes when its median is at most the budget's `median_max` and no sample is above `max` (when the budget has one).
The budgets built in are the census gate's (3x and 1x, 2026-11-18); a box that is busy (a background pass, load) is said so
in the result, and its verdict is still given: read `box` before you trust a FAIL.

What it is not: the census itself. Process accounting (CPU by role, PSS), density, cold boots and the renderer probe need
root and half an hour: canon/valtools/perf-census/run-gate.sh is that gate. This verb is its user-space part, so canon can
gate a tools-only kit on it in minutes and anyone can check their own box.

Python stdlib only."""
import json
import os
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
    """the metrics of one app from a census budgets file ({rules: [{mode, app, scale, metrics}]}), only the ones measured here"""
    with open(path) as f:
        data = json.load(f)
    for rule in data.get('rules') or []:
        if rule.get('mode') == 'gate' and rule.get('app') == profile and rule.get('scale') in (scale, None):
            return {k: v for k, v in (rule.get('metrics') or {}).items() if k in MEASURED}
    return {}


def judge(samples, budgets):
    """{metric: {samples, median, max, budget, pass}} and the names that failed. A metric without samples or without a
    budget has pass None (not judged)."""
    out, failed = {}, []
    for name in MEASURED:
        xs = [x for x in samples.get(name) or [] if x is not None]
        b = budgets.get(name)
        row = {'unit': UNIT.get(name, 'ms'), 'samples': [round(x, 2) for x in xs], 'n': len(xs),
               'median': round(statistics.median(xs), 2) if xs else None, 'max': round(max(xs), 2) if xs else None,
               'budget': b, 'pass': None}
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
        lim = ', '.join('%s %s' % (k.replace('_max', ' at most').replace('max', 'none above'), v) for k, v in b.items()) or 'no budget'
        L.append('  %-18s median %8.1f %-2s  max %8.1f   %-34s %s' % (name, m['median'], m['unit'], m['max'], lim,
                                                                   {True: 'ok', False: 'OVER', None: ''}[m['pass']]))
    box = result.get('box') or {}
    if box.get('quiet') is False:
        L.append('  ! the box was not quiet (%s): a FAIL here may be the box, not the kit' % box.get('why'))
    if result.get('message'):
        L.append('  %s' % result['message'])
    if result.get('next'):
        L.append('  Next:  %s' % result['next'])
    return L


class Bench:
    def __init__(self, cli, device=DEVICE, run=subprocess.run, clock=time.monotonic, env=None):
        self.cli, self.device, self._run, self.clock = list(cli), device, run, clock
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
        """what else the box is doing: a background pass, live devices, load"""
        st, _ = self.call(['status'], device=False)
        dv, _ = self.call(['devices'], device=False)
        try:
            with open('/proc/loadavg') as f:
                load = float(f.read().split()[0])
        except (OSError, ValueError):
            load = None
        bg = (st.get('background') or {}) if isinstance(st, dict) else {}
        live = [d.get('device') or 'solo' for d in dv.get('devices') or [] if d.get('state') not in ('ended', 'failed', None) and not d.get('orphaned')]
        why = []
        if bg.get('running'):
            why.append('background %s' % bg.get('job'))
        if live:
            why.append('%d device(s) up: %s' % (len(live), ', '.join(map(str, live[:4]))))
        cpus = os.cpu_count() or 1
        if load is not None and load > 0.25 * cpus:
            why.append('load %.2f on %d CPUs' % (load, cpus))
        return {'quiet': not why, 'why': '; '.join(why) or None, 'load1': load, 'cpus': cpus, 'live_devices': live,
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
            samples['first_frame_s'].append(up.get('up_s'))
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

    def run(self, app='settings', reps=REPS, scale=None, as_name=None, budgets_file=None, allow_busy=False):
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
        try:
            budgets = load_budgets(budgets_file, profile, scale or 3) if budgets_file and profile else dict(BUDGETS.get(profile) or ANY_APP)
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
        out['metrics'], out['failed'] = judge(samples, budgets)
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
    ap.add_argument('--deadline', '--timeout', dest='deadline', type=float, metavar='S', help='the whole command\'s wall limit in seconds')
    ap.add_argument('--device', default=DEVICE, help=argparse.SUPPRESS)
    ap.add_argument('--json', action='store_true')
    try:
        a = ap.parse_args(argv)
        if a.reps < 1 or a.reps > 20:
            ap.error('--reps is 1 to 20')
        if a.deadline is not None and not (a.deadline > 0 and math.isfinite(a.deadline)):
            ap.error('--deadline is a positive number of seconds')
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
        result = Bench(cli, device=a.device).run(a.app, 1 if a.quick else a.reps, a.scale, a.as_name, a.budgets, a.allow_busy)
    except _Deadline:
        result = {'ok': False, 'cmd': 'bench', 'error': 'timeout', 'message': 'bench was stopped by its --deadline of %g s' % a.deadline,
                  'next': 'frostline ps   (a launch it started may still be up: frostline down), then repeat with a longer --deadline or --quick'}
    finally:
        if a.deadline:
            signal.setitimer(signal.ITIMER_REAL, 0)
    if json_out or a.json:
        print(json.dumps(result))
    else:
        (sys.stdout if result['ok'] else sys.stderr).write('\n'.join(text(result)) + '\n')
    return 0 if result['ok'] else 4 if result.get('error') == 'busy' else 5 if result.get('error') == 'timeout' else 2 if result.get('error') == 'usage' else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:], ['frostline']))
