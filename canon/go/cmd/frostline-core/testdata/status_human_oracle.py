"""frostline_human._sentence, the sentence a refusal prints, for the Go parity test. stdin: [{sentence}]; stdout: [[sentence]]."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
sys.dont_write_bytecode = True
os.environ['FROSTLINE_OUTPUT'] = 'human'
import frostline_human as H  # noqa: E402

print(json.dumps([[H._sentence(case['sentence'])] for case in json.load(sys.stdin)]))
