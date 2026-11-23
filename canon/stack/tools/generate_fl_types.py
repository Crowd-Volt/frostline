"""Render the code-mode bridge and snapshot helpers from verbs.json as ambient declarations."""

from typing import Any
import json
from pathlib import Path

from frostline_run_verbs import option_type


TOOLS = Path(__file__).resolve().parent


def route_types(routes: dict[str, Any]) -> list[str]:
    lines = ['interface FrostlineVerbs {']
    for name, spec in routes.items():
        fields = []
        params = [option_type(kind) for kind in spec['pos']]
        for i, choices in enumerate(spec.get('choices', [])):
            params[i] = ' | '.join(json.dumps(x) for x in choices)
        if params:
            required = spec.get('min_pos', 0)
            fields.append(('pos: [' if required else 'pos?: [') + ', '.join(
                f'arg{i + 1}{"?" if i >= required else ""}: {kind}' for i, kind in enumerate(params)
            ) + ']')
        flags = spec['flags'] | spec.get('admin_flags', {})
        if flags:
            required_flags = spec.get('required_flags', [])
            fields.append(('flags: { ' if required_flags else 'flags?: { ') + '; '.join(
                f'{json.dumps(flag[2:])}{"?" if flag not in required_flags else ""}: {option_type(kind)}'
                for flag, kind in sorted(flags.items())
            ) + ' }')
        if spec.get('screen'):
            fields.append('image?: boolean')
        shape = '{ ' + '; '.join(fields) + ' }' if fields else 'Record<string, never>'
        lines.append(f'  {json.dumps(name)}: {shape};')
    return [*lines, '}', 'type FrostlineVerbName = keyof FrostlineVerbs;',
            'type FrostlineVerbOptions<K extends FrostlineVerbName> = FrostlineVerbs[K];',
            'type FrostlineVerbArgs<K extends FrostlineVerbName> =',
            '  {} extends FrostlineVerbs[K] ? [args?: FrostlineVerbs[K]] : [args: FrostlineVerbs[K]];',
            'type FrostlineVerbRequest = { [K in FrostlineVerbName]: { name: K } &',
            '  ({} extends FrostlineVerbs[K] ? { args?: FrostlineVerbs[K] } : { args: FrostlineVerbs[K] }) }[FrostlineVerbName];']


def render(manifest: dict[str, Any]) -> str:
    contract = manifest['code_mode']
    lines = ['// Generated from verbs.json by generate_fl_types.py.',
             '// Run JavaScript and TypeScript with frostline run.', '',
             '/** How a script runs',
             ' * The script is the body of an async function: top-level await and return work, and a returned value is printed',
             ' * (text as is, anything else as JSON). Each d.* call is synchronous: it finishes before it returns. Results can also be',
             ' * awaited or chained with .then and .catch. A failed call throws an Error that names the fix (a scope refusal returns',
             ' * ok: false instead). An unknown d.* name throws with the operation to use. There are no timers: wait with d.wait.',
             ' * Short forms: d.tap("Save"), d.tap(x, y), d.type("text", {target}), d.wait("Label", {timeout}), d.key("return"),',
             ' * d.up("App"). d.verb(name, {pos, flags}) also takes its flags at the top level and in camelCase or snake_case. */', '']
    lines.extend(contract['types'])
    lines += [
        'interface FrostlineArtifact {',
        '  id: string;',
        '  kind: "screenshot" | "recording" | "take" | "snapshot" | "report" | "output";',
        '  bytes: number;',
        '  created: string;',
        '  run: string;',
        '}',
        'interface FrostlineArtifactRange { offset?: number; length?: number }',
        'interface FrostlineArtifactPage { ok: true; artifacts: FrostlineArtifact[]; next: string | null }',
        'interface FrostlineArtifactChunk {',
        '  ok: true; artifact: FrostlineArtifact; offset: number; bytes: number; data_b64: string; next: number | null;',
        '}',
    ]
    if usage := contract.get('perception_usage'):
        lines += ['', '/** When to use each screen operation', *(' * ' + line for line in usage), ' */']
    if checks := contract.get('check_files'):
        lines += ['', '/** Check files', *(' * ' + line for line in checks['doc']), ' */']
    routes = contract.get('routes')
    if routes:
        lines += ['', *route_types(routes)]
    lines += ['', 'interface FrostlineCalls {']
    if routes:
        lines.append('  verb: { args: FrostlineVerbRequest; reply: FrostlineResult };')
    for name, call in contract['calls'].items():
        args = ' | '.join(
            '{ ' + '; '.join(f'{key}: {kind}' for key, kind in variant.items()) + ' }' if variant else 'Record<string, never>'
            for variant in call['args']
        )
        lines.append(f'  {name}: {{ args: {args}; reply: {call["reply"]} }};')
    lines += ['}', '', 'type FrostlineOperation = keyof FrostlineCalls;',
              'type FrostlineArgs<K extends FrostlineOperation> = FrostlineCalls[K]["args"];',
              'type FrostlineReply<K extends FrostlineOperation> = FrostlineCalls[K]["reply"];',
              'type FrostlineParameters<K extends FrostlineOperation> =',
              '  {} extends FrostlineArgs<K> ? [args?: FrostlineArgs<K>] : [args: FrostlineArgs<K>];',
              'declare const d: {']
    for name, call in contract['calls'].items():
        if 'doc' in call:
            lines.append(f'  /** {call["doc"]} */')
        lines.append(f'  readonly {name}: (...args: FrostlineParameters<"{name}">) => FrostlineReply<"{name}"> | {"FrostlineFailure" if name in ("look", "snapshot", "screenshot", "record", "watch") else "FrostlineScopeFailure"};')
    if routes:
        lines.extend(['  /** Dispatch a declared verb on the selected device. Paths are relative to the caller output area.',
                     '   * forward lists tunnels or shows the device address. To create one, run frostline --device DEVICE forward 8081 on the laptop.',
                     '   * Use frostline --device DEVICE forward rm 8081 on the laptop to remove it. */'])
        lines.append('  readonly verb: <K extends FrostlineVerbName>(name: K, ...args: FrostlineVerbArgs<K>) => (FrostlineResult & { artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[] }) | FrostlineFailure;')
    lines += ['  /** Retained files from this run and earlier runs. Read ranges are at most 64 KiB. */',
              '  readonly artifacts: {',
              '    list(options?: { cursor?: string; limit?: number }): FrostlineArtifactPage | FrostlineFailure;',
              '    read(id: string, options?: { range?: FrostlineArtifactRange }): FrostlineArtifactChunk | FrostlineFailure;',
              '  };',
              '};',
              'declare function asyncCall<K extends Exclude<FrostlineOperation, "watch">>(operation: K, args: FrostlineArgs<K>):',
              '  Promise<FrostlineReply<K> | FrostlineFailure>;',
              'declare function flushAsync(): void;']
    if contract.get('reducers'):
        lines += ['', *contract['reducers']]
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    (TOOLS / 'fl.d.ts').write_text(render(json.loads((TOOLS / 'verbs.json').read_text())))
