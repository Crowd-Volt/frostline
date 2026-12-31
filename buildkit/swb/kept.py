"""What a build keeps of the words of its programs. A log is read by others too: it is shown, sent and stored. So no environment of a program stands in it, and the file itself
belongs to the account that builds."""
import os
import re

MARK = 'env -i'
# a word as the engine writes it for a shell: parts in single quotes, a quote behind a backslash, and plain signs
PART = r"(?:\\.|'[^']*'|[^\s'\\])"
ENVIRONMENT = re.compile(r"\benv -i(?: (?='[^'=]*=|[^\s'=]*=)%s+)*(?: (?!\s|$)|(?=\W|$))" % PART, re.S)
OPEN = re.compile(r" (?='[^'=]*(?:=|$)|[^\s'=]*=)%s*'[^']*$" % PART, re.S)


def unfinished(text):
    """Whether TEXT ends inside of an environment, which can hold line breaks"""
    found = None
    for found in ENVIRONMENT.finditer(text):
        pass
    return bool(found and OPEN.match(' ' + text[found.end():].lstrip(' ')))


def without_environment(text):
    """TEXT, where a command stands without the environment that it was started with. What cannot be told apart from it goes too."""
    if MARK not in text:
        return text
    cut, at = [], 0
    for found in ENVIRONMENT.finditer(text):
        cut.append(text[at:found.start()])
        at = found.end()
        if OPEN.match(' ' + text[at:].lstrip(' ')):
            return ''.join(cut) + '...' + '\n' * text.endswith('\n')
    return ''.join(cut) + text[at:]


def in_json(value):
    """The same for each text in VALUE, which came from JSON"""
    if isinstance(value, str):
        return without_environment(value)
    if isinstance(value, list):
        return [in_json(one) for one in value]
    return {key: in_json(one) for key, one in value.items()} if isinstance(value, dict) else value


def clean(line):
    """One LINE of a program's output, which can be a JSON object"""
    if MARK not in line:
        return line
    if line.startswith('{'):
        import json
        try:
            return json.dumps(in_json(json.loads(line)), separators=(',', ':'), ensure_ascii=False) + '\n' * line.endswith('\n')
        except ValueError:
            pass
        return without_environment(line.replace('\\\\', '\\'))
    return without_environment(line)


def lines(stream):
    """The lines of STREAM, cleaned. Those that belong to one environment come as one."""
    held = ''
    for line in stream:
        held += line
        if MARK in held and not held.startswith('{') and unfinished(held):
            continue
        yield clean(held)
        held = ''
    if held:
        yield clean(held)


def private(path, mode='w', **more):
    """Open the log PATH for writing, so that nobody but its owner can read it, also when it is there already"""
    file = open(path, mode, opener=lambda name, flags: os.open(name, flags, 0o600), **more)
    os.fchmod(file.fileno(), 0o600)
    return file
