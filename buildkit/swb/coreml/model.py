"""What a Core ML model takes and gives: its interface, read out of the .mlmodel or .mlpackage.

Only the model's description is read, never its parameters. The numbers of the fields are those of the format as Apple publishes it (Model.proto, FeatureTypes.proto).
Which parts the generated classes need follows x86sim, tools/launcher/core/src/dev/coremlc/spec.rs (NOTICE), translated from Rust.
"""
import errno
import io
import json
import os
from pathlib import Path
import stat
import unicodedata


# Every field and packed value one description() call lists draws from one budget, so neither one big message nor many
# small ones (functions, features, shape dimensions) can make parsing large or slow. A big real interface (a few hundred
# features of about ten fields and a few dimensions each) uses a few thousand.
MAX_FIELDS = 262144


class Budget:
    def __init__(self, limit=None):
        self.left = MAX_FIELDS if limit is None else limit

    def take(self):
        self.left -= 1
        if self.left < 0:
            raise ValueError('model interface has more than %d protobuf fields and values' % MAX_FIELDS)


def fields(data, budget=None):
    budget = budget or Budget()
    at = 0
    def varint():
        nonlocal at
        value = 0
        for shift in range(0, 70, 7):
            if at >= len(data):
                raise ValueError('truncated protobuf varint')
            byte = data[at]; at += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError('oversized protobuf varint')
    while at < len(data):
        budget.take()
        tag = varint(); number, wire = tag >> 3, tag & 7
        if not number:
            raise ValueError('invalid protobuf field number')
        if wire == 0:
            value = varint()
        else:
            size = varint() if wire == 2 else {1: 8, 5: 4}.get(wire)
            if size is None:
                raise ValueError('unsupported protobuf wire type')
            end = at + size
            if end > len(data):
                raise ValueError('truncated protobuf field')
            value = data[at:end]; at = end
        yield number, wire, value


def _message(data, budget):
    return list(fields(data, budget))


def _bytes(message, number):
    """The last length-delimited value of a field (protobuf's rule for a repeated singular field)."""
    values = [v for n, w, v in message if n == number and w == 2]
    return values[-1] if values else None


def _all(message, number):
    return [v for n, w, v in message if n == number and w == 2]


def _int(message, number):
    values = [v for n, w, v in message if n == number and w == 0]
    return values[-1] if values else 0


def _ints(message, number, budget):
    """A repeated int64 field, packed or not."""
    out = []
    for n, w, v in message:
        if n == number and w == 0:
            out.append(v)
        elif n == number and w == 2:
            out += _packed(v, budget)
    return [value - (1 << 64) if value >= 1 << 63 else value for value in out]


def _packed(data, budget):
    """The varints of a packed field."""
    at, out = 0, []
    while at < len(data):
        budget.take()
        value = 0
        for shift in range(0, 70, 7):
            if at >= len(data):
                raise ValueError('truncated packed varint')
            byte = data[at]; at += 1
            value |= (byte & 127) << shift
            if byte < 128:
                break
        else:
            raise ValueError('oversized packed varint')
        out.append(value)
    return out


KINDS = {1: 'int64', 2: 'double', 3: 'string', 4: 'image', 5: 'array', 6: 'dictionary', 7: 'sequence'}


# Model text is copied into many generated members: a real name is a few dozen bytes, a description a paragraph.
MAX_NAME = 1024
MAX_DESCRIPTION = 64 << 10
# Every generated initializer, selector and featureValue branch lists every input, so output grows with the number of
# features times their names: both are bounded per model (a large real model has a few hundred short-named features).
MAX_FEATURES = 4096
MAX_NAME_BYTES = 256 << 10


def _text(message, number, limit, what):
    data = _bytes(message, number) or b''
    if len(data) > limit:
        raise ValueError('a feature %s is longer than %d bytes' % (what, limit))
    return data.decode('utf-8')


def _feature(data, budget):
    message = _message(data, budget)
    name = _text(message, 1, MAX_NAME, 'name')
    if not name or any(unicodedata.category(c) in ('Cc', 'Zl', 'Zp') for c in name):
        raise ValueError('unsupported feature name: ' + repr(name))
    typ = _message(_bytes(message, 3) or b'', budget)
    kinds = [n for n, w, v in typ if 1 <= n <= 8 and w == 2]
    if len(kinds) != 1:
        raise ValueError('feature has no single known type: ' + name)
    if kinds[0] == 8:
        raise ValueError('stateful model code generation is not supported: ' + name)
    kind = KINDS[kinds[0]]
    body = _message(_bytes(typ, kinds[0]), budget)
    feature = {'name': name, 'description': _text(message, 2, MAX_DESCRIPTION, 'description'),
               'optional': bool(_int(typ, 1000)), 'kind': kind}
    if kind == 'image':
        feature.update(width=_int(body, 1), height=_int(body, 2), color=_int(body, 3))
    elif kind == 'array':
        feature.update(shape=_ints(body, 1, budget), dtype=_int(body, 2))
    elif kind == 'dictionary':
        feature['int_keys'] = _bytes(body, 1) is not None
    elif kind == 'sequence':
        feature['ints'] = _bytes(body, 1) is not None
    return feature


def description(data):
    budget = Budget()
    top = _message(data, budget)
    descriptions = _all(top, 2)
    if len(descriptions) != 1:
        raise ValueError('expected one Core ML model description')
    interface = _message(descriptions[0], budget)
    inputs, outputs, states = 1, 10, 13
    functions = [_message(f, budget) for f in _all(interface, 20)]
    if functions:
        # A multi-function model (an ML program): the default function's interface is the model's.
        default = (_bytes(interface, 21) or b'')
        chosen = [f for f in functions if (_bytes(f, 1) or b'') == default]
        if len(chosen) != 1:
            raise ValueError('multi-function model names no default function')
        interface, inputs, outputs, states = chosen[0], 2, 3, 6
    if _all(interface, states):
        raise ValueError('stateful model code generation is not supported')
    result = {'spec': _int(top, 1), 'inputs': [], 'outputs': []}
    name_bytes = 0
    for key, number in (('inputs', inputs), ('outputs', outputs)):
        seen = set()
        features = _all(interface, number)
        if len(features) > MAX_FEATURES:
            raise ValueError('model has more than %d %s' % (MAX_FEATURES, key))
        for data in features:
            feature = _feature(data, budget)
            name_bytes += len(feature['name'].encode('utf-8'))
            if name_bytes > MAX_NAME_BYTES:
                raise ValueError('feature names are longer than %d bytes in all' % MAX_NAME_BYTES)
            if feature['name'] in seen:
                raise ValueError('duplicate feature name: ' + feature['name'])
            seen.add(feature['name'])
            result[key].append(feature)
    if not result['inputs'] or not result['outputs']:
        raise ValueError('model has no input or output features')
    return result


# Host-side reads of project content are bounded: the interface (Model.description) is all generation needs, and a
# model's parameters (often hundreds of MB) are skipped, never read.
MAX_MANIFEST = 1 << 20
MAX_INTERFACE = 64 << 20
MAX_PACKAGE_ENTRIES = 8192
MAX_TOP_LEVEL_FIELDS = 4096     # Model has a few dozen field numbers, none repeated


def _open(path, follow):
    """A regular file's descriptor; inside a package the last component must not be a link either."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | (0 if follow else os.O_NOFOLLOW))
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError('package contains a symbolic link: %s' % path)
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError('not a regular file: %s' % path)
    return fd


def _read(stream, size, what):
    """Exactly size bytes, failing on a short file."""
    data = bytearray()
    while len(data) < size:
        block = stream.read(min(size - len(data), 1 << 20))
        if not block:
            raise ValueError('truncated ' + what)
        data += block
    return bytes(data)


def _varint(stream):
    value = 0
    for shift in range(0, 70, 7):
        byte = stream.read(1)
        if not byte:
            raise ValueError('truncated protobuf varint')
        value |= (byte[0] & 127) << shift
        if byte[0] < 128:
            return value
    raise ValueError('oversized protobuf varint')


def interface_bytes(fd):
    """The top-level Model fields generation reads (specificationVersion and description), re-encoded; other top-level
    fields (the parameters) are skipped by seeking. Reads are buffered; one description of at most MAX_INTERFACE bytes
    and at most MAX_TOP_LEVEL_FIELDS fields are accepted, so a hostile file cannot make the read large or slow."""
    size = os.fstat(fd).st_size
    stream = io.BufferedReader(io.FileIO(fd, closefd=False), 1 << 16)
    out, described, count = bytearray(), False, 0
    while stream.tell() < size:
        count += 1
        if count > MAX_TOP_LEVEL_FIELDS:
            raise ValueError('model has more than %d top-level fields' % MAX_TOP_LEVEL_FIELDS)
        tag = _varint(stream); number, wire = tag >> 3, tag & 7
        if not number:
            raise ValueError('invalid protobuf field number')
        if wire == 0:
            value = _varint(stream)
            if number == 1:
                out += bytes([8]) + _encode(value)
            continue
        length = _varint(stream) if wire == 2 else {1: 8, 5: 4}.get(wire)
        if length is None:
            raise ValueError('unsupported protobuf wire type')
        if stream.tell() + length > size:
            raise ValueError('truncated protobuf field')
        if number == 2 and wire == 2:
            if described:
                raise ValueError('expected one Core ML model description, found another')
            if length > MAX_INTERFACE:
                raise ValueError('model interface is larger than %d bytes' % MAX_INTERFACE)
            described = True
            out += bytes([18]) + _encode(length) + _read(stream, length, 'model interface')
        else:
            stream.seek(length, os.SEEK_CUR)
    return bytes(out)


def _encode(value):
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128); value >>= 7
    out.append(value)
    return bytes(out)


def _no_links(package):
    """Refuse a symbolic link anywhere in the package (lstat, never followed), Data and Manifest.json included."""
    count = 0
    def unreadable(error):
        raise ValueError('package folder cannot be read: %s' % os.path.relpath(error.filename, package))
    for top, dirs, files in os.walk(package, onerror=unreadable, followlinks=False):
        for name in dirs + files:
            count += 1
            if count > MAX_PACKAGE_ENTRIES:
                raise ValueError('package has more than %d entries' % MAX_PACKAGE_ENTRIES)
            if stat.S_ISLNK(os.lstat(os.path.join(top, name)).st_mode):
                raise ValueError('package contains a symbolic link: ' + os.path.relpath(os.path.join(top, name), package))


def spec_path(source):
    """A .mlmodel file is its own specification; an .mlpackage's Manifest.json names its root model under Data/."""
    source = Path(source)
    if not source.is_dir():
        return source
    root = source.resolve()
    _no_links(root)
    fd = _open(root / 'Manifest.json', follow=False)
    try:
        size = os.fstat(fd).st_size
        if size > MAX_MANIFEST:
            raise ValueError('package Manifest.json is larger than %d KiB' % (MAX_MANIFEST >> 10))
        text = _read(io.FileIO(fd, closefd=False), size, 'Manifest.json')
    finally:
        os.close(fd)
    try:
        manifest = json.loads(text)
        path = manifest['itemInfoEntries'][manifest['rootModelIdentifier']]['path']
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError('package has no readable Manifest.json root model: %s' % error)
    if not isinstance(path, str) or not path:
        raise ValueError('package Manifest.json root model path is not a string: ' + repr(path))
    data = root / 'Data'
    spec = (data / path).resolve()
    if data not in spec.parents or not spec.is_file():
        raise ValueError('package root model is not a file inside its Data folder: ' + repr(path))
    return spec


def load(source):
    source = Path(source)
    fd = _open(spec_path(source), follow=not source.is_dir())
    try:
        return description(interface_bytes(fd))
    finally:
        os.close(fd)
