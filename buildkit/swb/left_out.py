"""What a build left out of an app, said at the end of every build that has it, not only of the one that ran the step.

A tool that makes a file and leaves something out calls say(FILE, SENTENCES). build.py gives it a folder in FL_LEFT_OUT, asks told() for all sentences when the build went well, and prints
them. A tool that is called alone prints them itself."""
import hashlib
import json
import os
import sys
from pathlib import Path


def say(output, sentences):
    """SENTENCES say what OUTPUT lacks; none of them means that it lacks nothing (any more)"""
    folder, output = os.environ.get('FL_LEFT_OUT'), os.path.abspath(output)
    if not folder:
        for one in sentences:
            print('warning: ' + one, file=sys.stderr)
        return
    record = Path(folder) / (hashlib.sha256(output.encode()).hexdigest()[:24] + '.json')
    if not sentences:
        record.unlink(missing_ok=True)
        return
    record.parent.mkdir(parents=True, exist_ok=True)
    part = record.with_name('%s.%d' % (record.name, os.getpid()))
    part.write_text(json.dumps({'output': output, 'sentences': sentences}))
    part.replace(record)


def told(folder):
    """All sentences about files that are still there, each once"""
    found = {}
    for record in sorted(Path(folder).glob('*.json')):
        one = json.loads(record.read_text())
        if os.path.exists(one['output']):
            found.update(dict.fromkeys(one['sentences']))
        else:
            record.unlink(missing_ok=True)
    return list(found)


def short(path):
    """PATH from the product on: Shop.app/default.metallib"""
    parts = Path(path).parts
    at = next((i for i, part in enumerate(parts) if part.endswith(('.app', '.appex', '.framework', '.bundle', '.xctest'))), len(parts) - 1)
    return '/'.join(parts[at:])
