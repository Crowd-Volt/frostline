"""frostline_human.render('status', ...) as the CLI prints it through the core (no colour: stderr is not a terminal),
for the Go parity test. stdin: [{answer, utf8} or {sentence}]; stdout: [lines]."""
import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
sys.dont_write_bytecode = True
os.environ['FROSTLINE_OUTPUT'] = 'human'
import frostline_human as H  # noqa: E402
import frostline_ui as U  # noqa: E402


class Stream(io.StringIO):
    def __init__(self, encoding):
        super().__init__()
        self._enc = encoding

    @property
    def encoding(self):
        return self._enc

    def isatty(self):
        return False


out = []
for case in json.load(sys.stdin):
    if 'sentence' in case:   # frostline_human._sentence, which the refusal prints
        out.append([H._sentence(case['sentence'])])
        continue
    ui = U.UI(json_out=False, out=Stream('utf-8'), err=Stream('utf-8' if case['utf8'] else 'ascii'))
    out.append(H.render(ui, 'status', case['answer'], None) or [])
print(json.dumps(out))
