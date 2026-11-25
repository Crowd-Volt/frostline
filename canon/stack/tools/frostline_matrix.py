#!/usr/bin/python3 -IB
"""Run visual checks across isolated Frostline devices using the public CLI."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from html import escape
from itertools import product
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import signal
import subprocess
import tempfile
import threading
import time

DEFAULT_SIZE = 'iPhone-17'
SIZES = ('iPhone-16', DEFAULT_SIZE, 'iPhone-Air', 'iPhone-16-Plus', 'iPhone-17-Pro-Max')
FULL_SIZES = ('iPhone-16', DEFAULT_SIZE, 'iPhone-17-Pro-Max')
APPEARANCES = ('light', 'dark')
TYPE_SIZES = ('default', 'AX3')
LOCALE = re.compile(r'[A-Za-z]{2,3}(?:_[A-Za-z0-9]{2,8}){0,3}')
AX3_ARGS = ('--app-arg=-UIPreferredContentSizeCategoryName',
            '--app-arg=UICTContentSizeCategoryAccessibilityXL')
CLEANUP_TIMEOUT = 45
MAX_PARALLEL = 16
MAX_RECEIPT = 1 << 20
PNG_HEADER = b'\x89PNG\r\n\x1a\n'


def milliseconds(start):
    return round((time.monotonic() - start) * 1000)


def csv_values(raw, valid, field):
    values = tuple(dict.fromkeys(item.strip() for item in raw.split(',')))
    if not all(valid(value) for value in values):
        raise ValueError(f'invalid {field} list: {raw}')
    return values


def matrix_axes(args):
    full = args.preset == 'full'
    return (
        csv_values(args.sizes, SIZES.__contains__, 'sizes') if args.sizes else (FULL_SIZES if full else (DEFAULT_SIZE,)),
        csv_values(args.appearances, APPEARANCES.__contains__, 'appearances') if args.appearances else APPEARANCES,
        csv_values(args.dynamic_type, TYPE_SIZES.__contains__, 'Dynamic Type') if args.dynamic_type else (
            TYPE_SIZES if full else ('default',)),
        csv_values(args.locales, LOCALE.fullmatch, 'locales') if args.locales else (
            ('en_US', 'ar_SA') if full else ('en_US',)),
    )


def launch_args(args, app, config):
    options = ['up', '--app', str(app), '--no-wait', '--ui-timeout', str(args.timeout), '--status-bar-941',
               '--appearance', config['appearance'], '--locale', config['locale'],
               '--language', config['locale'].replace('_', '-')]
    if config['size'] != DEFAULT_SIZE:
        options += ['--device-type', config['size'].lower()]
    if config['dynamic_type'] == 'AX3':
        options += AX3_ARGS
    if args.snapshot:
        options += ['--from', args.snapshot]
    else:
        options += ['--ephemeral']
    return options


def last_bytes(file, limit):
    file.seek(max(0, file.tell() - limit))
    return file.read(limit)


def read_receipt(output, errors, code):
    # A flow can stream JSON events. Its last line is the result.
    lines = output.rstrip().split(b'\n')
    try:
        payload = json.loads(lines[-1])
    except (ValueError, RecursionError):
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get('ok'), bool):
        clean = {k: payload[k][:500] for k in ('session', 'state', 'error', 'message')
                 if isinstance(payload.get(k), str)}
        clean['ok'] = payload['ok'] and code == 0
        if payload.get('stopping') is True:
            clean['stopping'] = True
        return clean
    if b'no new privileges' in errors.lower():
        return {'ok': False, 'error': 'permission', 'service_unavailable': True,
                'message': 'The public wrapper requires sudo, which the installed extension dispatcher blocks.'}
    return {'ok': False, 'error': 'tool-failed', 'message': 'Frostline returned no JSON result.'}


class PublicCLI:
    def __init__(self, executable, interrupted, stop):
        self.executable = executable
        self.interrupted = interrupted
        self.stop = stop
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('FROSTLINE_')}

    def cancelled(self):
        return self.interrupted.is_set() or self.stop.is_set()

    def _run(self, argv, timeout, *, finish_on_cancel=False):
        deadline = time.monotonic() + timeout
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            with subprocess.Popen(argv, env=self.env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                  start_new_session=True) as child:
                while child.poll() is None:
                    budget = deadline - time.monotonic()
                    cancelled = not finish_on_cancel and self.cancelled()
                    if cancelled or budget <= 0:
                        # Keep the leader unreaped until both signals have gone to the group.
                        # It can exit on TERM while a descendant still needs KILL.
                        with suppress(ProcessLookupError):
                            os.killpg(child.pid, signal.SIGTERM)
                        time.sleep(1)
                        with suppress(ProcessLookupError):
                            os.killpg(child.pid, signal.SIGKILL)
                        child.wait()
                        if cancelled:
                            raise InterruptedError
                        raise TimeoutError
                    try:
                        child.wait(timeout=min(0.1, budget))
                    except subprocess.TimeoutExpired:
                        pass
                return last_bytes(out, MAX_RECEIPT), last_bytes(err, 4096), child.returncode

    def supports_device_type(self):
        try:
            output, _, code = self._run([self.executable, 'help', 'up', '--json'], timeout=10)
            if code != 0:
                return False
            doc = json.loads(output)
            return doc['ok'] is True and any(
                '--device-type' in arg.get('flags', ())
                for verb in doc['verbs'] if verb['name'] == 'up'
                for arg in verb['args'])
        except InterruptedError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return False

    def call(self, device, command, timeout, *, cleanup=False, launch=False):
        start = time.monotonic()
        if not cleanup and self.cancelled():
            return {'ok': False, 'error': 'cancelled', 'elapsed_ms': 0}
        if timeout <= 0:
            return {'ok': False, 'error': 'timeout', 'elapsed_ms': 0}
        argv = [self.executable, '--json', '--device', device, *command]
        try:
            # Let an in-flight up publish the device before down tries to find it.
            out, err, code = self._run(argv, timeout, finish_on_cancel=cleanup or launch)
            return dict(read_receipt(out, err, code), exit=code, elapsed_ms=milliseconds(start))
        except InterruptedError:
            return {'ok': False, 'error': 'cancelled', 'elapsed_ms': milliseconds(start)}
        except TimeoutError:
            return {'ok': False, 'error': 'timeout', 'elapsed_ms': milliseconds(start)}
        except OSError as exc:
            return {'ok': False, 'error': 'tool-failed', 'message': str(exc), 'elapsed_ms': milliseconds(start)}


def clean_device(cli, device, snapshot, steps):
    command = ['down', '--wait', '--timeout', str(CLEANUP_TIMEOUT)]
    steps['down'] = down = cli.call(device, command, CLEANUP_TIMEOUT + 2, cleanup=True)
    if down.get('stopping'):
        steps['retry_down'] = down = cli.call(device, command, CLEANUP_TIMEOUT + 2, cleanup=True)
    if not down['ok'] and down.get('error') != 'no-session':
        cli.stop.set()
        return False
    if snapshot:
        steps['clear_data'] = cleared = cli.call(device, ['data', 'clear', '--all'], CLEANUP_TIMEOUT, cleanup=True)
        return cleared['ok']
    return True


def is_png(path):
    try:
        with path.open('rb') as image:
            return image.read(len(PNG_HEADER)) == PNG_HEADER
    except OSError:
        return False


def run_build(cli, args, config, app, device, shot):
    start = time.monotonic()
    steps = {}
    result = {'device': device, 'steps': steps}

    def run(stage, command, *, launch=False):
        steps[stage] = cli.call(device, command, args.timeout - (time.monotonic() - start), launch=launch)
        return steps[stage]['ok']

    try:
        if run('up', launch_args(args, app, config), launch=True):
            if run('ready', ['wait', '--for', 'ready', '--timeout', str(args.timeout)]):
                if args.flow:
                    run('flow', ['flow', str(args.flow)])
                elif args.recipe:
                    run('recipe', ['recipe', args.recipe])
                # A screenshot after a failed assertion is useful evidence.
                if run('screenshot', ['screenshot', str(shot)]):
                    if is_png(shot):
                        result['screenshot'] = shot.name
                    else:
                        steps['screenshot'].update(ok=False, error='gone',
                                                   message='Frostline did not write a PNG screenshot.')
    finally:
        up = steps.get('up', {})
        unavailable = up.get('service_unavailable', False)
        if unavailable:
            cli.stop.set()
        if unavailable or up.get('error') == 'cancelled':
            result['cleanup_ok'] = True
        else:
            result['cleanup_ok'] = clean_device(cli, device, args.snapshot, steps)
    result['ok'] = result['cleanup_ok'] and all(
        row['ok'] for stage, row in steps.items() if stage not in ('down', 'retry_down', 'clear_data'))
    result['elapsed_ms'] = milliseconds(start)
    return result


def local_ssim(base, head, np):
    """Mean luminance SSIM over sliding windows up to 7 × 7 pixels."""
    window = min(7, *base.shape)

    def average(pixels):
        sums = np.pad(pixels, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        return (sums[window:, window:] - sums[:-window, window:]
                - sums[window:, :-window] + sums[:-window, :-window]) / window ** 2

    a, b = average(base), average(head)
    av, bv = average(base ** 2) - a ** 2, average(head ** 2) - b ** 2
    cov = average(base * head) - a * b
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    score = ((2 * a * b + c1) * (2 * cov + c2)) / ((a ** 2 + b ** 2 + c1) * (av + bv + c2))
    return round(float(score.mean()), 6)


def compare_images(base_path, head_path, diff_path):
    import numpy as np
    from PIL import Image

    with Image.open(base_path) as old, Image.open(head_path) as new:
        result = {
            'base_size': list(old.size), 'head_size': list(new.size),
            'size_delta': [after - before for before, after in zip(old.size, new.size)],
            'png_bytes_delta': head_path.stat().st_size - base_path.stat().st_size,
            'changed_pixels': None, 'changed_fraction': None, 'ssim': None,
        }
        if old.size != new.size:
            return dict(result, comparable=False, reason='Screenshot dimensions differ.')
        base, head = np.asarray(old.convert('RGB')), np.asarray(new.convert('RGB'))
        changed = np.any(base != head, axis=2)
        overlay = (base // 3 + 160).copy()
        overlay[changed] = (255, 40, 40)
        Image.fromarray(overlay).save(diff_path)
        score = local_ssim(np.asarray(old.convert('L'), dtype=float),
                           np.asarray(new.convert('L'), dtype=float), np)
        return dict(result, comparable=True, changed_pixels=int(changed.sum()),
                    changed_fraction=round(float(changed.mean()), 6), ssim=score, screenshot=diff_path.name)


def run_cell(cli, args, number, config, out, token):
    start = time.monotonic()
    name = f'cell-{number:03d}'
    cell = {'id': name, 'config': config, 'builds': {}, 'ok': False}
    for role, app in (('base', args.base_app), ('head', args.app)):
        if app is not None and not cli.cancelled():
            device = f'm{token}{number:03x}{role[0]}'
            cell['builds'][role] = run_build(cli, args, config, app, device, out / f'{name}-{role}.png')
    base = cell['builds'].get('base', {}).get('screenshot')
    head = cell['builds'].get('head', {}).get('screenshot')
    if base and head:
        try:
            cell['diff'] = compare_images(out / base, out / head, out / f'{name}-diff.png')
        except (ImportError, OSError, ValueError) as exc:
            cell['diff'] = {'error': 'verify', 'message': str(exc)}
    expected = 2 if args.base_app else 1
    cell['ok'] = len(cell['builds']) == expected and all(row['ok'] for row in cell['builds'].values())
    if cell.get('diff', {}).get('error'):
        cell['ok'] = False
    cell['cancelled'] = len(cell['builds']) < expected or any(
        step.get('error') == 'cancelled' for build in cell['builds'].values() for step in build['steps'].values())
    return dict(cell, elapsed_ms=milliseconds(start))


def errors(cell):
    for role, build in cell['builds'].items():
        for stage, step in build['steps'].items():
            error = step.get('error')
            if not step['ok'] and not (stage == 'down' and (
                    error == 'no-session' or build['steps'].get('retry_down', {}).get('ok'))):
                yield f"{role} {stage} · {step.get('message') or error or 'failed'}"
    if cell.get('diff', {}).get('error'):
        yield cell['diff']['message']


def status(cell):
    return 'Passed' if cell['ok'] else 'Cancelled' if cell['cancelled'] else 'Failed'


def diff_summary(cell):
    diff = cell.get('diff')
    if not diff or diff.get('error'):
        return ''
    if not diff['comparable']:
        base = ' × '.join(map(str, diff['base_size']))
        head = ' × '.join(map(str, diff['head_size']))
        return f'{base} → {head}'
    count = diff['changed_pixels']
    unit = 'pixel' if count == 1 else 'pixels'
    return f"{count:,} changed {unit} ({diff['changed_fraction']:.2%}) · SSIM {diff['ssim']:.4f}"


SHEET_STYLE = """
:root {
  color-scheme: light;
  --bg: #eef1f3; --surface: #fff; --ink: #182429; --muted: #46585f;
  --pass: #19624e; --fail: #9b3328;
  font-family: Inter, ui-sans-serif, system-ui, sans-serif;
  font-size: 14px; font-synthesis: none; line-height: 20px;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --bg: #172025; --surface: #253138; --ink: #f2f6f8; --muted: #bdcdd5;
    --pass: #8bdcc4; --fail: #ffb1a7;
  }
}
body { margin: 0; background: var(--bg); color: var(--ink); }
main { max-width: 1200px; margin: auto; padding: 24px 16px 40px; }
h1, h2 { margin: 0; text-wrap: balance; }
h1 { font-size: 19px; font-weight: 600; line-height: 28px; letter-spacing: -.3px; }
h2 { font-size: 15px; font-weight: 600; line-height: 24px; letter-spacing: -.13px; }
p { margin: 4px 0 0; color: var(--muted); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 344px), 1fr));
        gap: 16px; margin-top: 20px; }
article { min-width: 0; padding: 16px; border-radius: 12px; background: var(--surface);
          overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.images { display: grid; grid-auto-columns: minmax(0, 1fr); grid-auto-flow: column;
          align-items: start; gap: 8px; margin-top: 12px; }
figure { margin: 0; }
img { display: block; width: 100%; max-height: 520px; object-fit: contain; object-position: top; }
figcaption { margin-top: 4px; font-size: 12px; font-weight: 520; line-height: 16px; color: var(--muted); }
.passed { color: var(--pass); }
.failed { color: var(--fail); }
ul { padding-left: 20px; margin: 8px 0 0; }
"""


def title(cell):
    config = cell['config']
    return ' · '.join(config.values())


def pictures(cell):
    for role, build in cell['builds'].items():
        if 'screenshot' in build:
            yield role.title(), build['screenshot']
    if image := cell.get('diff', {}).get('screenshot'):
        yield 'Diff', image


def write_html(path, receipt):
    with path.open('w', encoding='utf-8') as sheet:
        sheet.write('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
                    '<title>Frostline matrix</title><style>' + SHEET_STYLE + '</style></head><body>'
                    f'<main><h1>Frostline matrix</h1><p>{receipt["passed"]} of {len(receipt["cells"])} cells passed</p>'
                    '<section class="grid" aria-label="Matrix cells">')
        for cell in receipt['cells']:
            label = escape(title(cell))
            state = status(cell)
            sheet.write(f'<article><h2>{label}</h2><p><strong class="{state.lower()}">{state}</strong>'
                        f' · {cell["elapsed_ms"] / 1000:.2f} s</p>')
            if diff := diff_summary(cell):
                sheet.write(f'<p>{escape(diff)}</p>')
            issues = ''.join(f'<li>{escape(message)}</li>' for message in errors(cell))
            if issues:
                sheet.write(f'<ul>{issues}</ul>')
            sheet.write('<div class="images">')
            for role, file in pictures(cell):
                data = base64.b64encode((path.parent / file).read_bytes()).decode('ascii')
                sheet.write(f'<figure><img loading="lazy" alt="{role} screenshot for {label}"'
                            f' src="data:image/png;base64,{data}"><figcaption>{role}</figcaption></figure>')
            sheet.write('</div></article>')
        sheet.write('</section></main></body></html>\n')


def markdown_cell(text):
    return escape(' '.join(text.split())).replace('|', '&#124;')


def write_reports(out, receipt):
    (out / 'matrix.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    lines = ['## Frostline matrix', '', f'{receipt["passed"]} of {len(receipt["cells"])} cells passed.', '',
             '| Size | Appearance | Dynamic Type | Locale | Result | Time | Screenshots | Diff |',
             '| --- | --- | --- | --- | --- | ---: | --- | --- |']
    for cell in receipt['cells']:
        columns = [*cell['config'].values(), status(cell), f'{cell["elapsed_ms"] / 1000:.2f} s',
                   ' · '.join(f'[{role}]({file})' for role, file in pictures(cell)),
                   ' · '.join(filter(None, (diff_summary(cell), *errors(cell))))]
        lines.append('| ' + ' | '.join(map(markdown_cell, columns)) + ' |')
    (out / 'sheet.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    write_html(out / 'sheet.html', receipt)


def parser():
    p = argparse.ArgumentParser(prog=shlex.quote(str(Path(__file__).resolve())), allow_abbrev=False,
                                description='Capture and compare visual checks across devices.')
    p.add_argument('--app', type=Path, required=True, metavar='PATH.app')
    p.add_argument('--base-app', type=Path, metavar='OLD.app')
    workflow = p.add_mutually_exclusive_group()
    workflow.add_argument('--flow', type=Path, metavar='FILE.yaml')
    workflow.add_argument('--recipe', metavar='NAME')
    p.add_argument('--from', dest='snapshot', metavar='SNAPSHOT', help='clone this saved snapshot for every build')
    p.add_argument('--preset', choices=('compact', 'full'), default='compact',
                   help='compact uses iPhone 17 in light and dark; full uses ' + ', '.join(FULL_SIZES)
                   + ' across both appearances, Dynamic Type settings and locales')
    p.add_argument('--sizes', metavar='LIST', help=', '.join(SIZES) + '; sizes other than iPhone-17 require kit device-type support')
    p.add_argument('--appearances', metavar='LIST', help=', '.join(APPEARANCES))
    p.add_argument('--dynamic-type', metavar='LIST', help=', '.join(TYPE_SIZES))
    p.add_argument('--locales', metavar='LIST', help='comma-separated locale IDs such as en_US,ar_SA')
    p.add_argument('--parallel', type=int, default=1, metavar='N',
                   help=f'maximum devices active at once (1 to {MAX_PARALLEL}, default 1)')
    p.add_argument('--out', type=Path, metavar='NEW_DIR', help='output directory (default a new directory in the current folder)')
    p.add_argument('--timeout', type=float, default=420, metavar='SECONDS', help='per-build budget before cleanup (default 420)')
    p.add_argument('--json', action='store_true', help='print the final report receipt as JSON')
    return p


def output_dir(path):
    if path is None:
        return Path(tempfile.mkdtemp(prefix='frostline-matrix-', dir=Path.cwd()))
    path = path.expanduser().absolute()
    path.mkdir(mode=0o700, parents=True)
    return path


def main():
    p = parser()
    args = p.parse_args()
    executable = os.environ.get('FROSTLINE_BIN', '')
    if not Path(executable).is_absolute() or not os.access(executable, os.X_OK):
        p.error('FROSTLINE_BIN must be an absolute path to the public frostline executable')
    if not 1 <= args.parallel <= MAX_PARALLEL:
        p.error(f'--parallel must be between 1 and {MAX_PARALLEL}')
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 1200:
        p.error('--timeout must be greater than 0 and at most 1200 seconds')
    if args.recipe and (args.recipe in ('list', 'save') or args.recipe.startswith('-')):
        p.error('--recipe must name a runnable recipe')
    if args.snapshot and not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z-]{0,63}', args.snapshot):
        p.error('--from must name a snapshot')
    try:
        axes = matrix_axes(args)
        if math.prod(map(len, axes)) > 4095:
            raise ValueError('a matrix can have at most 4095 cells')
        for field in ('app', 'base_app', 'flow'):
            if (path := getattr(args, field)) is None:
                continue
            path = path.expanduser().resolve()
            valid = path.is_file() if field == 'flow' else path.is_dir() and path.suffix == '.app'
            if not valid:
                raise ValueError(f'{path} is not a valid path for --{field.replace("_", "-")}')
            setattr(args, field, path)
    except (OSError, ValueError) as exc:
        p.error(str(exc))

    interrupted = threading.Event()

    def interrupt(signum, _frame):
        interrupted.set()

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.signal(sig, interrupt) for sig in signals}
    try:
        cli = PublicCLI(executable, interrupted, threading.Event())
        try:
            if any(size != DEFAULT_SIZE for size in axes[0]) and not cli.supports_device_type():
                p.error(f'installed Frostline up does not support --device-type. Use --sizes {DEFAULT_SIZE} '
                        'or install a Frostline version that supports device types.')
            out = output_dir(args.out)
        except InterruptedError:
            return 130
        except OSError as exc:
            p.error(str(exc))
        token = secrets.token_hex(5)
        keys = ('size', 'appearance', 'dynamic_type', 'locale')
        configs = [dict(zip(keys, values)) for values in product(*axes)]
        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=min(args.parallel, len(configs))) as pool:
            tasks = [pool.submit(run_cell, cli, args, i, config, out, token) for i, config in enumerate(configs, 1)]
            cells = [task.result() for task in tasks]
        passed = sum(cell['ok'] for cell in cells)
        receipt = {'schema': 1, 'ok': passed == len(cells) and not interrupted.is_set(), 'passed': passed,
                   'interrupted': interrupted.is_set(), 'elapsed_ms': milliseconds(start), 'snapshot': args.snapshot,
                   'app': args.app.name, 'base_app': args.base_app.name if args.base_app else None,
                   'flow': args.flow.name if args.flow else None, 'recipe': args.recipe, 'cells': cells}
        try:
            write_reports(out, receipt)
        except OSError as exc:
            p.exit(1, f'{p.prog}: could not write reports ({exc})\n')
        if args.json or os.environ.get('FROSTLINE_JSON') == '1':
            print(json.dumps(dict(ok=receipt['ok'], passed=passed, total=len(cells), out=str(out),
                                  interrupted=receipt['interrupted'])))
        else:
            print(f'{passed}/{len(cells)} cells passed. {out / "sheet.html"}')
        return 130 if interrupted.is_set() else 0 if receipt['ok'] else 1
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == '__main__':
    raise SystemExit(main())
