"""Render the code-mode bridge and snapshot helpers from verbs.json as ambient declarations."""

import json
from pathlib import Path


TOOLS = Path(__file__).resolve().parent


def render(manifest):
    contract = manifest['code_mode']
    lines = ['// Generated from verbs.json by generate_fl_types.py.',
             '// Run JavaScript with frostline run --engine goru.', '']
    lines.extend(contract['types'])
    lines += ['', 'interface FrostlineCalls {']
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
        lines.append(f'  readonly {name}: (...args: FrostlineParameters<"{name}">) => FrostlineReply<"{name}">;')
    lines += ['};',
              'declare function asyncCall<K extends FrostlineOperation>(operation: K, args: FrostlineArgs<K>):',
              '  Promise<FrostlineReply<K> | FrostlineFailure>;',
              'declare function flushAsync(): void;']
    if contract.get('reducers'):
        lines += ['', *contract['reducers']]
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    (TOOLS / 'fl.d.ts').write_text(render(json.loads((TOOLS / 'verbs.json').read_text())))
