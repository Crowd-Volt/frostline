"""race_piece.py BINARY ARGS...: runs one test binary of a race part, as `go test -exec` calls it in the package's folder. Of a package that is cut
in pieces (check.py RACE_PIECES) it runs this part's piece: the binary itself says which tests it has, and piece I of K takes every K-th of
them from the I-th on. So the pieces have every test between them, one written a minute ago too, and no list has to be kept. What the binary
listed and what this piece took is written down, and check.py holds it against the tests that ended."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PIECES, SAYS = 'FROSTLINE_GO_RACE_PIECES', 'FROSTLINE_GO_RACE_PIECES_SAY'   # {package: 'I/K'}; the folder for what each took


def listed_tests(said):
    """what `go test` runs of the names `BINARY -test.list=.` SAID, in one order for every piece (a benchmark is listed and never run)"""
    return sorted({name for name in said.split() if re.fullmatch(r'(?:Test|Fuzz|Example)\w*', name)})


def piece_of(tests, piece):
    i, k = map(int, piece.split('/'))
    return tests[i::k]


def main(binary, *args):
    pieces, says = json.loads(os.environ.pop(PIECES)), Path(os.environ.pop(SAYS))   # (no program a test starts sees them)
    package = 'frostline/' + Path.cwd().relative_to(Path(__file__).resolve().parents[1]).as_posix()
    if package in pieces:
        said = subprocess.run([binary, '-test.list=.'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, check=True).stdout
        tests = listed_tests(said)
        mine = piece_of(tests, pieces[package])
        (says / package.replace('/', '_')).write_text(json.dumps({'all': tests, 'mine': mine}))
        args += ('-test.run=^(' + '|'.join(mine) + ')$',)   # (of none: matches none, and check.py is red for it)
    os.execv(binary, [binary, *args])


if __name__ == '__main__':
    main(*sys.argv[1:])
