"""The real `frostline status` (frostline_commands/status.py through frostline_core) on fixture sessions, for the Go parity
test. stdin: [{session, device, boot, matches, running, now}]; stdout: [result]. Only host facts vary: the supervisor's
command line and run state, the boot id and the clock are patched; nothing outside a temporary state folder is read."""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

TOOLS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = tempfile.mkdtemp(prefix='fl-status-oracle-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from frostline_commands import status  # noqa: E402
from frostline_commands.host import Host  # noqa: E402


def refuse(*_a, **_k):
    raise AssertionError('the oracle never inspects or signals processes')


out = []
for case in json.load(sys.stdin):
    path = Path(tempfile.mkdtemp(prefix='fl-status-case-')) / 'session.json'
    path.write_text(json.dumps(case['session']))
    sid = str(case['session'].get('id', '')).encode()
    argv = [b'python3', b'/kit/stack/tools/frostline.py', b'_supervise', sid] if case['matches'] else [b'sleep', b'60']
    with mock.patch.object(F, 'SESSION', path), mock.patch.object(F, 'DEVICE', case['device']), \
            mock.patch.object(F, 'MULTI', False), mock.patch.object(F, '_boot_id', lambda: case['boot'] or None), \
            mock.patch.object(F, 'pid_argv', lambda pid: argv if pid else None), \
            mock.patch.object(F, '_pid_running', lambda pid: bool(pid) and case['running']), \
            mock.patch.object(F, 'killrun', refuse), mock.patch('time.time', lambda: case['now']):
        out.append(status.run(status.StatusArgs(), Host(vars(F), entry_file=F.CLI_FILE)))
print(json.dumps(out))
