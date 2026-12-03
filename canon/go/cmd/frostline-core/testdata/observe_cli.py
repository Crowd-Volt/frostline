"""The real Frostline CLI, run with the command line the Go core built, with its real argparse parsers watched (seam test).

observe_cli.py LOG TOOLS ARGV...   Runs ARGV to its end. Every parse of a whole command line is appended to LOG as one JSON
line."""

import argparse
import json
import os
import runpy
import sys

log, tools = sys.argv[1:3]
real = argparse.ArgumentParser.parse_known_args
depth = 0


def note(**row):
    with open(log, "a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")


def watched(self, args=None, namespace=None):
    global depth
    words = list(sys.argv[1:] if args is None else args)
    depth += 1
    try:
        parsed, extras = real(self, args, namespace)
    except BaseException as refused:
        # the CLI asks again with its whole grammar when the one-command grammar cannot tell: not a refusal
        if depth == 1 and type(refused).__name__ != "_FullGrammarRequired":
            note(ok=False, words=words, why="%s: %s" % (type(refused).__name__, refused))
        raise
    finally:
        depth -= 1
    if depth == 0:
        note(ok=not extras, words=words, why="unrecognized %s" % extras if extras else "")
    return parsed, extras


argparse.ArgumentParser.parse_known_args = watched
sys.path.insert(0, tools)
sys.argv = [os.path.join(tools, "frostline.py"), *sys.argv[3:]]
runpy.run_path(sys.argv[0], run_name="__main__")
