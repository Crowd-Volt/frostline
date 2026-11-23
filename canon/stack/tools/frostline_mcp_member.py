"""Route member file operations through the installed CLI before handing other calls to MCP."""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import frostline_users as USERS

MEMBER_TOOLS = ('add', 'up', 'push_file', 'report', 'down', 'down_all', 'run')


def member_tool(name, arguments):
    """a call the member process answers through the installed CLI: the tools above, and `flow` of a recipe (a recipe is
    in the caller's repository, which only the caller can read)"""
    if name in MEMBER_TOOLS:
        return True
    if name in ('status', 'down', 'down_all'):
        from frostline_devsource import source_root
        if any(source_root().glob('*/receipt.json')):
            return True
    if name == 'ps':   # your services and jobs are in your home: listed by ps, stopped with the session by down
        try:
            import frostline_svc as S
            rows = [S.current(n) for n in S.names()]
        except Exception:   # noqa: BLE001 - a job table that cannot be read leaves it to the service
            return False
        return bool(rows)
    if not isinstance(arguments, dict):
        return False
    if name == 'flow':   # a recipe (in the caller's repository), or a flow with an env file (read as the caller, handed to the runner on stdin)
        return bool(arguments.get('recipe') or arguments.get('env_file'))
    if name == 'cli':   # your own background processes and your repository's recipes: only you can see them
        argv = arguments.get('argv')
        from frostline_surprise import configured

        return isinstance(argv, list) and bool(argv) and (
            argv[0] in ('svc', 'job', 'recipe', 'dev', 'project', 'use')
            or (argv[0] == 'run' and argv[1:2] not in (['show'], ['list']))
            or (all(isinstance(word, str) for word in argv) and configured(argv)))
    if name == 'look':   # a comparison with your last look or a baseline in your repository
        return bool(arguments.get('diff') or arguments.get('save_baseline'))
    if name == 'wait':   # `wait --for job:NAME` reads your job table
        return str(arguments.get('condition') or '').startswith('job')
    return False


def with_json(argv):
    """ARGV with --json before any `--`: after it the word belongs to the user's own command (`job run x -- COMMAND ARGS`), which
    would get an extra argument and leave the call without JSON"""
    k = argv.index('--') if '--' in argv else len(argv)
    return argv[:k] + ['--json'] + argv[k:]


def member_call(tool, args, device, invoke):
    import frostline_mcp as MCP

    args = dict(args)
    cleanup = []
    if problem := MCP.argument_problem(tool, args):   # r25 T4: the member tools (add, up, push_file, report) hold the same schema as the rest
        return {'ok': False, 'error': 'usage', 'message': problem, 'next': {'tool': 'help', 'arguments': {'verb': tool.replace('_', '-')}}}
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
        if tool == 'flow' and args.get('yaml') and not args.get('recipe'):   # inline text: a file of yours for the client to stage
            import tempfile
            folder = tempfile.mkdtemp(prefix='fl-mcp-flow-')   # a folder of its own: the client stages a flow's folder, never /tmp
            tmp = os.path.join(folder, 'flow.yaml')
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), 'w') as f:   # a flow holds no secrets (those are in env_file)
                f.write(args.pop('yaml'))
            args['file'] = tmp
            cleanup.append(folder)
        if tool == 'run':
            command, script = MCP.run_input(args)
            done = invoke(with_json(pre + command), input_data=script)
        else:
            command = MCP.passthrough_argv(list(args.get('argv') or [])) if tool == 'cli' else MCP.argv_for(tool, args)
        if tool == 'look':   # the picture goes to one file of yours that each call replaces, not a new file in your folder
            import frostline_lookdiff as LD
            command.append(str(LD.state_dir(device) / 'look.png'))
        if tool == 'add':
            # The installed client consumes add's source before streaming it.
            command[1] = str(Path(command[1]).expanduser().absolute())
        if tool != 'run':
            done = invoke(with_json(pre + command))
        try:
            out = json.loads(done.stdout.splitlines()[-1])
        except (IndexError, ValueError):
            out = None
        if not isinstance(out, dict):
            return {'ok': False, 'error': 'member-cli', 'message': 'the member CLI returned no JSON result',
                    'exit': done.returncode, 'next': {'tool': 'help', 'arguments': {'verb': command[0]}}}
        if done.returncode:
            out['ok'] = False
        if tool == 'run' or (tool == 'cli' and command[0] == 'run' and 'run_id' in out):
            return out
        shaped = command[0].replace('-', '_') if tool == 'cli' else tool   # `cli` answers as the verb it ran
        return json.loads(MCP.shape_result(shaped, dict(args, device=device), json.dumps(out), done.returncode))
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': 'timeout', 'message': 'the member CLI call timed out'}
    except (ValueError, TypeError, KeyError, IndexError, OSError) as e:
        return {'ok': False, 'error': 'usage', 'message': str(e)[:300]}
    finally:
        import shutil
        for folder in cleanup:
            shutil.rmtree(folder, ignore_errors=True)


def local_reply(msg, invoke, device):
    if not isinstance(msg, dict) or msg.get('method') != 'tools/call':
        return None
    params = msg.get('params')
    if not isinstance(params, dict) or not member_tool(params.get('name'), params.get('arguments')):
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
    compact_run = params.get('name') == 'run' or ('run_id' in result and params.get('name') == 'cli')
    text = json.dumps(result, ensure_ascii=False, separators=(',', ':')) if compact_run else json.dumps(result)
    return encode({'jsonrpc': '2.0', 'id': msg['id'], 'result': {
        'content': [{'type': 'text', 'text': text}], 'isError': result.get('ok') is not True}})


def encode(msg):
    return (json.dumps(msg, separators=(',', ':')) + '\n').encode()


class CallLog:
    """direction rule 8 on the installed route: the member's own process sees every tools/call and its answer (the server it starts runs as
    the service user, whose environment has no FROSTLINE_JOURNAL), so it writes the journal line. Off without FROSTLINE_JOURNAL."""

    def __init__(self, env=None):
        import frostline_errors as ERR
        self.ERR, self.env = ERR, env
        self.on = bool(ERR.journal_path(env)) and not (env if env is not None else os.environ).get(ERR.JOURNAL_VIA_ENV)   # an outer proxy writes the line
        self.open = {}
        self.lock = threading.Lock()

    @staticmethod
    def known():
        import frostline_mcp as MCP
        return {t[0] for t in MCP.TOOLS}

    def start(self, item):
        if not self.on or not isinstance(item, dict) or item.get('method') != 'tools/call' or item.get('id') is None:
            return
        params = item.get('params') if isinstance(item.get('params'), dict) else {}
        args = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
        with self.lock:
            name = params.get('name')
            self.open[json.dumps(item['id'])] = (name if isinstance(name, str) and name in self.known() else 'unknown',   # never a caller's raw string
                                                 args.get('device') if isinstance(args.get('device'), str) else None, time.monotonic(), time.time())

    def finish(self, response):
        if not self.on or not isinstance(response, dict) or response.get('id') is None:
            return
        with self.lock:
            started = self.open.pop(json.dumps(response['id']), None)
        if started is None:
            return
        tool, device, t0m, t0u = started
        result = response.get('result') if isinstance(response.get('result'), dict) else {}
        blocks = result.get('content') or ()
        try:
            text = next((b.get('text') for b in blocks if b.get('type') == 'text'), '') or ''
            record = json.loads(text.splitlines()[-1]) if text else {}
        except (ValueError, IndexError):
            record = {}
        record = dict(record) if isinstance(record, dict) else {}
        if response.get('error') is not None or result.get('isError'):
            record['ok'] = False
            record.setdefault('error', 'internal' if response.get('error') is not None else record.get('error'))
        else:
            record.setdefault('ok', True)
        try:
            self.ERR.journal_write(self.ERR.journal_entry(
                tool or '?', 'mcp', t0m, t0u, (time.monotonic() - t0m) * 1000.0, record,
                result_bytes=sum(len((b.get('text') or b.get('data') or '').encode()) for b in blocks),
                images=sum(1 for b in blocks if b.get('type') == 'image'), device=device, env=self.env), env=self.env)
        except Exception:   # noqa: BLE001 - a journal never fails a call
            pass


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
    log = CallLog(env)
    log.start(json.loads(request))
    env = dict(env or {}, FROSTLINE_JOURNAL_VIA='member')   # this process writes the line, not the server it starts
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
        log.finish(response)
        result = response.get('result')
        if isinstance(result, dict):
            stdout.write(encode(result))
            return int(bool(result.get('isError')))
        error = response.get('error')
        if isinstance(error, dict):
            return fail('mcp', error.get('message', 'the MCP request failed'), 1)
    return fail('mcp', 'the MCP server returned no tool result', 1)


MEMBER_ORDERING = frozenset(('up', 'push_file', 'down', 'down_all', 'run'))   # a later read waits for these; `add` and `report` are overtaken like a wait


def run(argv, env, invoke, stdin, stdout, device=None, default_device=None, session=None, on_input_end=None):
    """The member's proxy between the agent and the service-user MCP server. The calls that need the member's own files (MEMBER_TOOLS) run HERE, on
    a worker of their own, so that a minutes-long `up` or `add` never stops the proxy reading its input: a `status` sent behind one is forwarded at
    once (it overtakes `add`/`report`; it waits for `up`/`push_file`, as a read waits for any launch or input in the server). Order is kept: an
    action waits for every member call before it, and member calls wait for the server to be idle before they act.
    ON_INPUT_END() runs once the agent's input has ended and every call it sent has been handed on (the connection has left)."""
    import frostline_mcp as MCP
    log = CallLog(env)
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(env or {}, FROSTLINE_JOURNAL_VIA='member'))
    out_lock, write_lock = threading.Lock(), threading.Lock()
    pending = set()
    status_defaults = {}
    ready = threading.Condition()
    state = {'closed': False, 'member': 0, 'ordering': 0}   # member: member calls queued or running; ordering: those a read waits for
    member_q, held = [], []

    def put(data):
        with out_lock:
            stdout.write(data)
            stdout.flush()

    def selected_device():
        return device() if callable(device) else device

    def forward(item):
        tool, _ = call_of(item)
        selected = selected_device() if tool is not None else None
        if selected and selected != 'auto':
            params = item['params']
            arguments = params.get('arguments')
            if arguments is None or isinstance(arguments, dict):
                arguments = dict(arguments or {})
                if not arguments.get('device'):
                    arguments['device'] = selected
                params['arguments'] = arguments
        key = json.dumps(item.get('id')) if isinstance(item, dict) and item.get('id') is not None else None
        if key is not None:
            with ready:
                pending.add(key)
                if tool == 'status' and default_device is not None:
                    status_defaults[key] = default_device()
        with write_lock:
            child.stdin.write(encode(item))
            child.stdin.flush()

    def call_of(item):
        if isinstance(item, dict) and item.get('method') == 'tools/call' and isinstance(item.get('params'), dict):
            args = item['params'].get('arguments')
            return item['params'].get('name'), args if isinstance(args, dict) else {}
        return None, {}

    def orders(item):
        tool, args = call_of(item)
        return tool is not None and (tool in MEMBER_ORDERING or MCP.orders_later_reads(tool, args))

    def member_orders(item):
        # a member call a later read waits for: up and push_file (#955), and one the member answers for the server that the server itself
        # orders reads behind (a recipe flow, #921); add and report are overtaken, a member look is a read
        tool, args = call_of(item)
        return tool in MEMBER_ORDERING or (tool not in MEMBER_TOOLS and MCP.orders_later_reads(tool, args))

    def member_worker():
        while True:
            with ready:
                ready.wait_for(lambda: member_q or state['closed'])
                if not member_q:
                    return
                item = member_q.pop(0)
                ready.wait_for(lambda: not pending or state['closed'])   # the server's own ordering first
            answer = local_reply(item, invoke, selected_device())
            if answer:
                put(answer)
                try:   # the journal line of a call answered here (#957), now on the member worker (#955)
                    log.finish(json.loads(answer))
                except ValueError:
                    pass
            with ready:
                state['member'] -= 1
                if member_orders(item):
                    state['ordering'] -= 1
                ready.notify_all()

    def releaser():
        while True:
            with ready:
                def eligible():
                    if not held:
                        return False
                    tool, args = call_of(held[0])
                    if tool is not None and MCP.is_read(tool, args):
                        return state['ordering'] == 0
                    return state['member'] == 0
                ready.wait_for(lambda: eligible() or (state['closed'] and not held))
                if not held:
                    return
                item = held.pop(0)
            try:
                forward(item)
            except (BrokenPipeError, OSError, ValueError):
                return

    def feed():
        try:
            for line in iter(stdin.readline, b''):
                try:
                    msg = json.loads(line)
                except ValueError:
                    with write_lock:
                        child.stdin.write(line)
                        child.stdin.flush()
                    continue
                for item in msg if isinstance(msg, list) else [msg]:
                    key = json.dumps(item.get('id')) if isinstance(item, dict) and item.get('id') is not None else None
                    with ready:
                        duplicate = key is not None and (key in pending or any(json.dumps(h.get('id')) == key for h in held if isinstance(h, dict)))
                    if duplicate:
                        put(encode({'jsonrpc': '2.0', 'id': item['id'],
                                    'error': {'code': -32600, 'message': 'request id is already pending'}}))
                        continue
                    log.start(item)
                    tool, args = call_of(item)
                    if tool is not None and member_tool(tool, item['params'].get('arguments')):   # #921's predicate (a recipe, a flow with an env file) in #955's worker
                        if item.get('id') is None:
                            continue
                        with ready:
                            state['member'] += 1
                            if member_orders(item):
                                state['ordering'] += 1
                            member_q.append(item)
                            ready.notify_all()
                        continue
                    with ready:
                        if tool is None:
                            wait = False
                        elif MCP.is_read(tool, args):   # a read waits only for an input or launch before it
                            wait = state['ordering'] > 0 or any(orders(h) for h in held)
                        else:
                            wait = state['member'] > 0 or bool(held)
                        if wait:
                            held.append(item)
                            ready.notify_all()
                            continue
                    forward(item)
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            with ready:
                state['closed'] = True
                ready.notify_all()
            with ready:
                ready.wait_for(lambda: not held and not member_q and state['member'] == 0)
            if on_input_end is not None:   # REVIEW-1286 F1: the agent session's keeper ends only what began before this moment
                try:
                    on_input_end()
                except Exception:   # noqa: BLE001 - advisory; the keeper falls back to the moment it sees this process gone
                    pass
            try:
                child.stdin.close()
            except OSError:
                pass

    workers = [threading.Thread(target=member_worker, daemon=True), threading.Thread(target=releaser, daemon=True)]
    for w in workers:
        w.start()
    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    try:
        for line in iter(child.stdout.readline, b''):
            try:
                reply = json.loads(line)
                key = json.dumps(reply.get('id'))
            except (ValueError, AttributeError):
                put(line)
                continue
            with ready:
                status = key in status_defaults
                saved = status_defaults.pop(key, None)
            if status:
                for block in (reply.get('result') or {}).get('content', []):
                    if block.get('type') == 'text':
                        try:
                            record = json.loads(block['text'])
                            if isinstance(record, dict):
                                record['default_device'] = saved
                                if session is not None:
                                    record['agent_session'] = session()['id']
                                block['text'] = json.dumps(record, separators=(',', ':'))
                                line = encode(reply)
                        except (KeyError, ValueError):
                            pass
                        break
            elif session is not None and isinstance(reply.get('result'), dict) and 'protocolVersion' in reply['result']:
                info = session()   # the agent learns its session here: one agent, one session, its own device
                reply['result']['instructions'] = (reply['result'].get('instructions') or '') + (
                    '\nThis connection is agent session %s: calls without `device` go to device %s. Reconnect with `frostline mcp --session %s`.'
                    % (info['id'], info['device'], info['id']))
                line = encode(reply)
            put(line)
            log.finish(reply)
            with ready:
                pending.discard(key)
                ready.notify_all()
    finally:
        with ready:
            state['closed'] = True
            ready.notify_all()
    return child.wait()
