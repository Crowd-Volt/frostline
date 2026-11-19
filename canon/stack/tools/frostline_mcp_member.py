"""Route member file operations through the installed CLI before handing other calls to MCP."""
import json
import subprocess
import threading
from pathlib import Path

MEMBER_TOOLS = ('add', 'up', 'push_file', 'report')


def member_call(tool, args, device, invoke):
    import frostline_mcp as MCP

    args = dict(args)
    device = args.pop('device', None) or device
    if device and not (isinstance(device, str) and MCP.DEVICE_ARG.fullmatch(device)):
        return {'ok': False, 'error': 'usage', 'message': 'device must be a name or auto'}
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
