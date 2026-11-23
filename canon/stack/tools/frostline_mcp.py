#!/usr/bin/env python3
"""Frostline code mode over MCP stdio."""
import argparse
import hashlib
import json
import math
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import frostline_artifacts as ART

import frostline_config as FC
import frostline_errors as ERR
import frostline_run as RUN
import frostline_run_verbs as VERBS
import frostline_users as USERS

RUN_TYPES_RESOURCE = {
    'uri': 'frostline://run/fl.d.ts',
    'name': 'fl.d.ts',
    'description': 'Frostline JavaScript and TypeScript declarations',
    'mimeType': 'text/plain',
}
ARTIFACT_RESOURCE = {
    'uri': ART.MANIFEST_URI,
    'name': 'artifacts',
    'description': 'Caller-owned artifact handles. Read frostline://artifacts/ID?offset=0&length=65536 for one byte range.',
    'mimeType': 'application/json',
}
ARTIFACT_TEMPLATE = {
    'uriTemplate': ART.MANIFEST_URI + '/{id}{?offset,length}',
    'name': 'artifact-range',
    'mimeType': 'application/octet-stream',
}
PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
INSTRUCTIONS = (
    'Use execute to drive your device with JavaScript or TypeScript. The script is an async function body: '
    'return a value to print it. d.* calls are synchronous and throw an error that names the fix. '
    'To keep a check, save it as a file on your machine and run that file: execute({file: PATH}). '
    'search returns each operation with its TypeScript declaration; frostline://run/fl.d.ts has them all. '
    'Read frostline://artifacts for retained files from this caller’s runs. '
    'Read the result before issuing another call. d.look({image: true}) attaches PNG images. '
    'A scope refusal returns ok: false and error: scope. The script can handle it and continue.'
)


def obj(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


CHECK_FILES = json.loads(Path(RUN.__file__).with_name('verbs.json').read_text())['code_mode']['check_files']


class AgentFileError(Exception):
    """a check file on the agent's side that cannot be sent: a typed failure with the exact fix"""

    def __init__(self, error, message, next_step=None, **fields):
        super().__init__(message)
        self.record = dict(ok=False, error=error, message=message, **fields, **({'next': next_step} if next_step else {}))


def agent_file(path, contract=CHECK_FILES):
    """read a check file where the agent is: {script, lang, source}. The laptop client (canon/remote/frostline) keeps the same
    contract for agents behind it (a test compares the two); the Frostline machine never opens a path named by a remote agent."""
    if not isinstance(path, str) or not path.strip() or len(path) > 1024 or '\0' in path:
        raise AgentFileError('usage', 'file must be a path on your machine, up to 1024 characters')
    shown = path[:200]
    suffix = os.path.splitext(path)[1].lower()
    kinds = contract['kinds']
    if suffix not in kinds:
        raise AgentFileError('file-kind', '%s is not a check file: name it .ts or .js (a script) or .yaml (a Maestro flow)' % shown,
                             'save the check as checks/NAME.ts, then call execute({file: ...}) again', path=shown, kinds=sorted(kinds))
    limit = contract['max_bytes']
    try:
        fd = os.open(os.path.expanduser(path), os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0))
    except FileNotFoundError:
        raise AgentFileError('file-not-found', 'no file %s on the agent\'s machine (where you call execute from)' % shown,
                             'save the check at %s first (your Write tool), then call execute({file: %s}) again'
                             % (shown, json.dumps(shown)), path=shown, where='agent') from None
    except OSError as error:
        raise AgentFileError('file-not-text', 'cannot read %s on the agent\'s machine: %s' % (shown, error.strerror or error),
                             path=shown, where='agent') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise AgentFileError('file-not-text', '%s is not a regular file' % shown, path=shown, where='agent')
        data = os.read(fd, limit + 1)
        while len(data) <= limit and (chunk := os.read(fd, limit + 1 - len(data))):
            data += chunk
    finally:
        os.close(fd)
    if len(data) > limit:
        raise AgentFileError('file-too-large', '%s is larger than %d KiB' % (shown, limit >> 10),
                             'split the check into smaller files', path=shown, limit=limit)
    try:
        script = data.decode('utf-8')
    except UnicodeError:
        raise AgentFileError('file-not-text', '%s is not UTF-8 text' % shown, path=shown, where='agent') from None
    if not script.strip():
        raise AgentFileError('file-not-text', '%s is empty' % shown, 'write the check into it, then call again', path=shown)
    return {'script': script, 'lang': kinds[suffix], 'source': os.path.basename(path)[:120]}


TOOLS = (
    ('execute', 'Run a contained script with device object d and helpers fl, or a check file saved on your machine.',
     obj({'script': {'type': 'string', 'description': 'JavaScript or TypeScript source, up to 64 KiB'},
          'file': {'type': 'string', 'description': 'Instead of script: a check file on your machine (.ts, .js, or a .yaml Maestro '
                                                    'flow). Its text is sent, up to 64 KiB. Save checks this way so the file you ran is '
                                                    'the check CI runs.'},
          'lang': {'type': 'string', 'enum': ['js', 'ts'], 'default': 'js'},
          'device': {'type': 'string', 'description': 'A device you own. Defaults to this session’s device.'},
          'timeout': {'type': 'number', 'minimum': 0.5, 'maximum': RUN.MAX_TIMEOUT_S},
          'wait': {'type': 'number', 'minimum': 0, 'maximum': RUN.MAX_TIMEOUT_S},
          'out_tokens': {'type': 'integer', 'minimum': RUN.MIN_OUT_TOKENS, 'maximum': RUN.MAX_OUT_TOKENS}})),
    ('search', 'Find code-mode operations and their TypeScript declarations.',
     obj({'query': {'type': 'string', 'description': 'Operation name or a word in its documentation', 'maxLength': 120}})),
)
CORE_TOOLS = tuple(name for name, _, _ in TOOLS)


def listed_tools():
    return [{'name': name, 'description': description, 'inputSchema': schema} for name, description, schema in TOOLS]


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def encode(value):
    return (dumps(value) + '\n').encode()


def tool_result(record, images=()):
    return {'content': [{'type': 'text', 'text': dumps(record)}, *images], 'isError': record.get('ok') is not True}


def tool_error(error, message):
    return tool_result({'ok': False, 'error': error, 'message': message})


def run_input(args):
    """argv and stdin of the one `frostline run -` call behind execute. A `file` was read where the agent is (resolve_file);
    `source` (its name) and lang `flow` arrive only from that resolution."""
    script = args.get('script')
    if not isinstance(script, str) or not script.strip():
        raise ValueError('execute needs a non-empty script or a file')
    data = script.encode()
    if len(data) > RUN.MAX_SCRIPT_BYTES:
        raise ValueError('script exceeds 64 KiB')
    lang = args.get('lang', 'js')
    if lang not in ('js', 'ts', 'flow'):
        raise ValueError('lang must be js or ts')
    argv = ['run', '-', '--lang', lang, '--mcp-images']
    source = args.get('source')
    if source is not None:
        if not isinstance(source, str) or not source or len(source) > 120 or '/' in source or '\0' in source:
            raise ValueError('source must be a file name')
        argv.append('--source=' + source)
    for name, minimum, maximum in (('timeout', 0.5, RUN.MAX_TIMEOUT_S), ('wait', 0, RUN.MAX_TIMEOUT_S),
                                   ('out_tokens', RUN.MIN_OUT_TOKENS, RUN.MAX_OUT_TOKENS)):
        if name in args:
            value = args[name]
            if (type(value) not in (int, float) or not minimum <= value <= maximum or not math.isfinite(value)
                    or name == 'out_tokens' and type(value) is not int):
                raise ValueError('%s must be between %s and %s' % (name, minimum, maximum))
            argv.append('--%s=%s' % (name.replace('_', '-'), value))
    return argv, data


def search(args):
    query = args.get('query', '')
    if not isinstance(query, str) or len(query) > 120:
        raise ValueError('query must be a string up to 120 characters')
    tokens = query.casefold().split()
    contract = json.loads(Path(RUN.__file__).with_name('verbs.json').read_text())['code_mode']
    operations = []
    for name, text in (('artifacts.list', 'List retained artifact handles from this caller’s runs.'),
                       ('artifacts.read', 'Read a retained artifact byte range up to 64 KiB.')):
        terms = (name + ' ' + text).casefold()
        if all(token in terms for token in tokens):
            operations.append({'operation': 'd.' + name, 'description': text})
    for name, spec in contract['calls'].items():
        text = spec.get('doc', '')
        terms = (name.replace('_', ' ') + ' ' + name + ' ' + text).casefold()
        if all(token in terms for token in tokens):
            operations.append({'operation': 'd.' + name, 'description': text, 'declaration': RUN.call_declaration(name),
                               'returns': spec['reply']})
    for name in contract.get('routes', {}):
        terms = name.replace('-', ' ') + ' ' + name + ' cli verb'
        if all(token in terms for token in tokens):
            operations.append({'operation': 'd.verb', 'verb': name, 'declaration': VERBS.verb_usage(name)})
    return {'ok': True, 'operations': operations[:64], 'types': RUN_TYPES_RESOURCE['uri']}


def resolve_file(args, files):
    """execute's `file`, read here when this server runs where the agent is (`files == 'local'`). A server the laptop client
    started (`--client-files`) never opens it: the client sends the text."""
    if 'file' not in args:
        if 'script' not in args:
            raise ValueError('execute needs script (inline code) or file (a check file on your machine)')
        return args
    if 'script' in args or 'lang' in args:
        raise ValueError('execute takes script or file, not both (its extension sets the kind)')
    if files != 'local':
        raise AgentFileError('file-not-resolved', 'this Frostline machine does not open paths on your machine, and the client '
                             'that started it did not send the file', 'update the laptop client (frostline client), then call again')
    rest = {k: v for k, v in args.items() if k != 'file'}
    return dict(rest, **agent_file(args['file']))


def execute(args, device, invoke, files='local'):
    try:
        args = resolve_file(args, files)
    except AgentFileError as error:
        return tool_result(error.record)
    if 'device' in args and not isinstance(args['device'], str):
        raise ValueError('device must be a name')
    device = args.get('device', device)
    if problem := USERS.device_name_error(device, allow_auto=False):
        raise ValueError(problem)
    argv, script = run_input(args)
    prefix = ['--device', device] if device else []
    reply = invoke(['--json', *prefix, *argv], input_data=script)
    try:
        record = json.loads(reply.stdout.splitlines()[-1])
    except (ValueError, IndexError):
        return tool_error('member-cli', 'frostline run returned no JSON result')
    if not isinstance(record, dict):
        return tool_error('member-cli', 'frostline run returned no result object')
    if reply.returncode:
        record['ok'] = False
    return tool_result(record, record.pop('_images', []))


def call_tool(name, args, device, invoke, files='local'):
    schema = next((schema for tool, _, schema in TOOLS if tool == name), None)
    if schema is None:
        return tool_error('usage', 'use execute or search')
    if set(args) - schema['properties'].keys() - ({'source'} if name == 'execute' and files == 'client' else set()):
        return tool_error('usage', 'unexpected tool argument')
    try:
        if name == 'search':
            return tool_result(search(args))
        return execute(args, device, invoke, files)
    except subprocess.TimeoutExpired:
        return tool_error('timeout', 'frostline run timed out')
    except OSError:
        return tool_error('member-cli', 'could not start frostline run')
    except (ValueError, TypeError) as error:
        return tool_error('usage', str(error)[:250])


def server_version():
    try:
        return (FC.kit_release(Path(__file__).resolve().parents[2]) or 'dev').split()[-1]
    except (OSError, ValueError, KeyError):
        return 'dev'


def list_tools_report():
    tools = listed_tools()
    sizes = {tool['name']: len(dumps(tool).encode()) for tool in tools}
    schema = json.dumps(tools, sort_keys=True, separators=(',', ':')).encode()
    return {'ok': True, 'cmd': 'mcp --list-tools', 'count': len(tools), 'bytes': sum(sizes.values()),
            'instructions_bytes': len(INSTRUCTIONS.encode()), 'schema_sha256': hashlib.sha256(schema).hexdigest(),
            'server': server_version(), 'tools': sizes}


def response(mid, result=None, error=None):
    return dict(jsonrpc='2.0', id=mid, **({'error': error} if error is not None else {'result': result}))


def artifact_resource(mid, uri, invoke):
    if not isinstance(uri, str) or len(uri) > 512 or invoke is None:
        return response(mid, error={'code': -32002, 'message': 'resource not found'})
    try:
        parsed = urlsplit(uri)
        if parsed.scheme != 'frostline' or parsed.netloc != 'artifacts' or parsed.fragment:
            raise ValueError('invalid artifact resource')
        query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
        if any(len(values) != 1 for values in query.values()):
            raise ValueError('ambiguous query')
        if parsed.path == '' and not query.keys() - {'cursor', 'limit'}:
            argv = ['artifacts', 'list']
        elif ART.ID.fullmatch(parsed.path[1:]) and not query.keys() - {'offset', 'length'}:
            argv = ['artifacts', 'read', parsed.path[1:]]
        else:
            raise ValueError('invalid artifact resource')
        for key, values in query.items():
            value = values[0]
            if not (ART.ID.fullmatch(value) if key == 'cursor' else value.isascii() and value.isdecimal()):
                raise ValueError('invalid query value')
            argv.append('--' + key + '=' + value)
        reply = invoke(['--json', *argv], input_data=None)
        out = json.loads(reply.stdout.splitlines()[-1])
        if not isinstance(out, dict):
            raise ValueError('invalid artifact reply')
        if reply.returncode or not out.get('ok'):
            return response(mid, error={'code': -32002, 'message': out.get('message', 'resource not found')})
        if argv[1] == 'read':
            content = {'uri': uri, 'mimeType': 'application/octet-stream', 'blob': out['data_b64']}
        else:
            content = {'uri': uri, 'mimeType': 'application/json', 'text': dumps(out)}
        return response(mid, {'contents': [content]})
    except (ValueError, IndexError, KeyError, OSError, subprocess.TimeoutExpired):
        return response(mid, error={'code': -32002, 'message': 'resource not found'})


def request(msg, invoke=None, device=None, instructions=INSTRUCTIONS, files='local'):
    if not isinstance(msg, dict):
        return response(None, error={'code': -32600, 'message': 'invalid request'})
    method, mid = msg.get('method'), msg.get('id')
    if mid is None:
        return None
    params = msg.get('params', {})
    if not isinstance(params, dict):
        return response(mid, error={'code': -32602, 'message': 'params must be an object'})
    if method == 'initialize':
        want = params.get('protocolVersion')
        return response(mid, {'protocolVersion': want if want in PROTOCOLS else PROTOCOLS[0],
                              'capabilities': {'tools': {'listChanged': False}, 'resources': {}},
                              'serverInfo': {'name': 'frostline', 'version': server_version()},
                              'instructions': instructions})
    if method == 'ping':
        return response(mid, {})
    if method == 'resources/list':
        return response(mid, {'resources': [RUN_TYPES_RESOURCE, ARTIFACT_RESOURCE]})
    if method == 'resources/templates/list':
        return response(mid, {'resourceTemplates': [ARTIFACT_TEMPLATE]})
    if method == 'resources/read':
        if params.get('uri') != RUN_TYPES_RESOURCE['uri']:
            return artifact_resource(mid, params.get('uri'), invoke)
        return response(mid, {'contents': [{'uri': RUN_TYPES_RESOURCE['uri'], 'mimeType': 'text/plain',
                                           'text': RUN.typescript_declaration()}]})
    if method == 'tools/list':
        return response(mid, {'tools': listed_tools()})
    if method != 'tools/call':
        return response(mid, error={'code': -32601, 'message': 'method not found'})
    args = params.get('arguments')
    if args is not None and not isinstance(args, dict):
        return response(mid, error={'code': -32602, 'message': 'arguments must be an object'})
    args = args or {}
    tool = params.get('name')
    t0m, t0u = time.monotonic(), time.time()
    result = call_tool(tool, args, device, invoke, files)
    if ERR.journal_path() and not os.environ.get(ERR.JOURNAL_VIA_ENV):
        blocks = result['content']
        ERR.journal_write(ERR.journal_entry(
            tool if tool in CORE_TOOLS else 'unknown', 'mcp', t0m, t0u, (time.monotonic() - t0m) * 1000,
            json.loads(blocks[0]['text']), result_bytes=sum(len(b.get('text', b.get('data', '')).encode()) for b in blocks),
            images=len(blocks) - 1, device=args.get('device', device)))
    return response(mid, result)


def serve(invoke, stdin, stdout, device, instructions=INSTRUCTIONS, files='local'):
    for line in stdin:
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            stdout.write(encode(response(None, error={'code': -32700, 'message': 'parse error'})))
            stdout.flush()
            continue
        for item in msg if isinstance(msg, list) else [msg]:
            answer = request(item, invoke, device(), instructions, files)
            if answer is not None:
                stdout.write(encode(answer))
                stdout.flush()


def options(argv):
    parser = argparse.ArgumentParser(prog='frostline mcp')
    parser.add_argument('--device')
    parser.add_argument('--list-tools', action='store_true')
    parser.add_argument('--client-files', action='store_true',
                        help='the laptop client started this server and sends check files as text; a file path is refused')
    return parser.parse_args(argv)


def main():
    args = options(sys.argv[1:])
    if args.list_tools:
        print(dumps(list_tools_report()))
        return

    def invoke(argv, input_data):
        entry = Path(__file__).with_name('frostline_client.py')
        return subprocess.run([sys.executable, '-B', str(entry), *argv], input=input_data,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1300)

    serve(invoke, sys.stdin.buffer, sys.stdout.buffer, lambda: args.device or os.environ.get('FROSTLINE_DEVICE'),
          files='client' if args.client_files else 'local')


if __name__ == '__main__':
    main()
