"""Call the MCP stdio server once from the shell."""
import json
import subprocess

from frostline_mcp import encode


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
