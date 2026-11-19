"""Route member file operations through the installed CLI before handing other calls to MCP."""
import json
import subprocess
import threading
from pathlib import Path

import frostline_users as USERS

MEMBER_TOOLS = ('add', 'up', 'push_file', 'report')


def member_call(tool, args, device, invoke):
    import frostline_mcp as MCP

    args = dict(args)
    device = args.pop('device', None) or device
    if problem := USERS.device_name_error(device, allow_auto=tool != 'add'):
        return {'ok': False, 'error': 'usage', 'message': problem}
    if tool == 'report' and not args.get('out'):
        args['out'] = str(Path.cwd())
    if tool in ('add', 'push_file') and args.get('source') == '-':
        return {'ok': False, 'error': 'usage', 'message': 'source must be a file on the Frostline box'}
    try:
        if tool == 'up' and isinstance(args.get('app'), str):
            candidate = Path(args['app']).expanduser()
            if candidate.is_dir():
                args['app'] = str(candidate.absolute())
        pre = ['--device', device] if device else []
        command = MCP.argv_for(tool, args)
        if tool == 'add':
            # The installed client consumes add's source before streaming it.
            command[1] = str(Path(command[1]).expanduser().absolute())
        done = invoke(pre + command + ['--json'])
        try:
            out = json.loads(done.stdout.splitlines()[-1])
        except (IndexError, ValueError):
            out = None
        if not isinstance(out, dict):
            return {'ok': False, 'error': 'member-cli', 'message': 'the member CLI returned no JSON result',
                    'exit': done.returncode, 'next': {'tool': 'help', 'arguments': {'verb': command[0]}}}
        if done.returncode:
            out['ok'] = False
        return json.loads(MCP.shape_result(tool, dict(args, device=device), json.dumps(out), done.returncode))
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': 'timeout', 'message': 'the member CLI call timed out'}
    except (ValueError, TypeError, KeyError, IndexError, OSError) as e:
        return {'ok': False, 'error': 'usage', 'message': str(e)[:300]}


def local_reply(msg, invoke, device):
    if not isinstance(msg, dict) or msg.get('method') != 'tools/call':
        return None
    params = msg.get('params')
    if not isinstance(params, dict) or params.get('name') not in MEMBER_TOOLS:
        return None
    if msg.get('id') is None:
        return b''
    args = params.get('arguments')
    if args is None:
        args = {}
    if not isinstance(args, dict):
        result = {'ok': False, 'error': 'usage', 'message': 'arguments must be an object'}
    else:
        result = member_call(params['name'], args, device, invoke)
    return encode({'jsonrpc': '2.0', 'id': msg['id'], 'result': {
        'content': [{'type': 'text', 'text': json.dumps(result)}], 'isError': result.get('ok') is not True}})


def encode(msg):
    return (json.dumps(msg, separators=(',', ':')) + '\n').encode()


def one_shot(argv, env, args, stdout):
    """Issue one MCP request through the same stdio route as an agent client."""
    def fail(error, message, code):
        stdout.write(encode({'ok': False, 'error': error, 'message': message}))
        return code

    if len(args) not in (1, 2) or args[0].startswith('-'):
        return fail('usage', "frostline mcp call TOOL ['{...}']", 2)
    try:
        arguments = json.loads(args[1]) if len(args) == 2 else {}
    except (ValueError, RecursionError):
        return fail('usage', 'tool arguments must be a JSON object', 2)
    if not isinstance(arguments, dict):
        return fail('usage', 'tool arguments must be a JSON object', 2)

    request = encode({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                      'params': {'name': args[0], 'arguments': arguments}})
    try:
        child = subprocess.run(argv, env=env, input=request, stdout=subprocess.PIPE, timeout=4 * 3600 + 60)
    except subprocess.TimeoutExpired:
        return fail('timeout', 'the MCP call did not return', 5)
    except OSError:
        return fail('mcp', 'could not start the MCP server', 1)
    for line in child.stdout.splitlines():
        try:
            response = json.loads(line)
        except ValueError:
            continue
        if not isinstance(response, dict) or response.get('id') != 1:
            continue
        result = response.get('result')
        if isinstance(result, dict):
            stdout.write(encode(result))
            return int(bool(result.get('isError')))
        error = response.get('error')
        if isinstance(error, dict):
            return fail('mcp', error.get('message', 'the MCP request failed'), 1)
    return fail('mcp', 'the MCP server returned no tool result', 1)


def run(argv, env, invoke, stdin, stdout, device=None):
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    out_lock = threading.Lock()
    pending = set()
    ready = threading.Condition()
    closed = False

    def put(data):
        with out_lock:
            stdout.write(data)
            stdout.flush()

    def feed():
        try:
            for line in iter(stdin.readline, b''):
                try:
                    msg = json.loads(line)
                except ValueError:
                    child.stdin.write(line)
                    child.stdin.flush()
                    continue
                for item in msg if isinstance(msg, list) else [msg]:
                    key = json.dumps(item.get('id')) if isinstance(item, dict) and item.get('id') is not None else None
                    with ready:
                        duplicate = key is not None and key in pending
                    if duplicate:
                        put(encode({'jsonrpc': '2.0', 'id': item['id'],
                                    'error': {'code': -32600, 'message': 'request id is already pending'}}))
                        continue
                    if isinstance(item, dict) and item.get('method') == 'tools/call' and \
                            isinstance(item.get('params'), dict) and item['params'].get('name') in MEMBER_TOOLS:
                        # Preserve the server's ordering before acting on the same device in the member CLI.
                        with ready:
                            ready.wait_for(lambda: not pending or closed)
                            if closed:
                                return
                        answer = local_reply(item, invoke, device)
                        if answer:
                            put(answer)
                        continue
                    if key is not None:
                        with ready:
                            pending.add(key)
                    child.stdin.write(encode(item))
                    child.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            child.stdin.close()

    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    try:
        for line in iter(child.stdout.readline, b''):
            put(line)
            try:
                reply_id = json.loads(line).get('id')
            except (ValueError, AttributeError):
                continue
            with ready:
                pending.discard(json.dumps(reply_id))
                ready.notify_all()
    finally:
        with ready:
            closed = True
            ready.notify_all()
    return child.wait()
