"""A Metal library as a file, and what lies between a shader's source and it.

A library (.metallib) is a list of functions, each with its name, its kind and its code as LLVM bitcode. What `metal -c` makes of one source file here is an
object of our own format: "FLO1", the length of a description, the description in JSON, the code before it is linked, and the finished library of this file alone.

Functions that Apple's compiler makes and this one does not are written down in the library itself, behind its last byte that Metal reads: JSON {name: reason},
its length, "FLMSLRF1". build.py reads them there at the end of each build, so nobody has to find a missing function by a black picture."""
import json
import struct

VERTEX, FRAGMENT, KERNEL = range(3)
KINDS = {'vertex': VERTEX, 'fragment': FRAGMENT, 'kernel': KERNEL}
OBJECT, MISSING = b'FLO1', b'FLMSLRF1'
MOST = 65536                # names in one library; a file that says more is damaged


def tag(name, data):
    return name.encode() + struct.pack('<H', len(data)) + data


def container(entries):
    """A library with ENTRIES, [(name, kind, bitcode)]. Functions with the same code share it."""
    groups, code, places = [], bytearray(), {}
    for name, kind, bitcode in entries:
        if bitcode not in places:
            places[bitcode] = len(code)
            code.extend(bitcode)
        body = tag('NAME', name.encode() + b'\0') + tag('TYPE', bytes([kind])) + tag('MDSZ', struct.pack('<Q', len(bitcode))) + tag('OFFT', struct.pack('<QQQ', 0, 0, places[bitcode])) + b'ENDT'
        groups.append(struct.pack('<I', len(body) + 4) + body)
    functions = struct.pack('<I', len(groups)) + b''.join(groups)
    end = 88 + len(functions)
    return b'MTLB' + struct.pack('<HHHBBHH', 0x8001, 1, 2, 0, 0x81, 10, 15) + struct.pack('<9Q', end + len(code), 88, len(functions), end, 0, end, 0, end, len(code)) + functions + code


def functions(data):
    """[(name, kind, bitcode)] of a library or of an object"""
    if data.startswith(OBJECT):
        made = read_object(data)
        return [(name, KINDS[stage], made['code']) for stage, name in made['entries']]
    try:
        if len(data) < 92 or data[:4] != b'MTLB':
            raise ValueError('neither an object of this compiler nor a Metal library')
        size, start, length = struct.unpack_from('<QQQ', data, 16)
        code, code_length = struct.unpack_from('<QQ', data, 72)
        if size != len(data) or start < 88 or start + length > size or code + code_length > size:
            raise ValueError('a Metal library whose parts lie outside of it')
        count, = struct.unpack_from('<I', data, start)
        at, found = start + 4, []
        for _ in range(count):
            end = at + struct.unpack_from('<I', data, at)[0]
            if end < at + 8 or end > start + length:
                raise ValueError('a Metal library whose list of functions is damaged')
            at, tags = at + 4, {}
            while at + 4 <= end and data[at:at + 4] != b'ENDT':
                name, long = data[at:at + 4], struct.unpack_from('<H', data, at + 4)[0]
                if at + 6 + long > end:
                    raise ValueError('a Metal library whose list of functions is damaged')
                tags[name], at = data[at + 6:at + 6 + long], at + 6 + long
            offset, long = struct.unpack('<QQQ', tags[b'OFFT'])[2], struct.unpack('<Q', tags[b'MDSZ'])[0]
            if not long or offset + long > code_length:
                raise ValueError('a function of a Metal library whose code lies outside of it')
            found.append((tags[b'NAME'].rstrip(b'\0').decode(), tags[b'TYPE'][0], data[code + offset:code + offset + long]))
            at = end
        return found
    except (struct.error, KeyError, IndexError, UnicodeError) as error:
        raise ValueError('a damaged Metal library: %s' % error) from error


def make_object(entries, code, alone, undefined, wrappers, missing):
    """What `metal -c` writes. ENTRIES is [(stage, name)], ALONE the library of this file by itself, UNDEFINED the names of functions that another file has to have, WRAPPERS whether
    the linker has to take textures and samplers out of their wrappers (compiler: _inline_resource_wrappers)."""
    said = json.dumps({'entries': entries, 'code': len(code), 'undefined': undefined, 'wrappers': wrappers, 'missing': missing}).encode()
    return OBJECT + struct.pack('<I', len(said)) + said + code + alone


def read_object(data):
    try:
        length, = struct.unpack_from('<I', data, 4)
        if data[:4] != OBJECT or length > len(data) - 8:
            raise ValueError('not an object of this compiler')
        said = json.loads(data[8:8 + length])
        body, size = data[8 + length:], said['code']
        said.update(code=body[:size], alone=body[size:])
        if not said['code'].startswith(b'BC\xc0\xde') or any(stage not in KINDS for stage, name in said['entries']):
            raise ValueError('a damaged object of this compiler')
        return said
    except (struct.error, KeyError, TypeError, UnicodeError) as error:
        raise ValueError('a damaged object of this compiler: %s' % error) from error


def with_missing(data, missing):
    """The library DATA with the names in MISSING, {name: reason}, written down behind it"""
    if not missing:
        return data
    said = json.dumps(dict(sorted(missing.items()))).encode()
    out = bytearray(data + said + struct.pack('<I', len(said)) + MISSING)
    struct.pack_into('<Q', out, 16, len(out))                   # Metal compares the length that the head names with the file's
    return bytes(out)


def missing(data):
    """{name: reason} of the functions that a library or an object says it does not have"""
    if data.startswith(OBJECT):
        said = read_object(data)['missing']
    elif len(data) >= 12 and data[-8:] == MISSING:
        length, = struct.unpack_from('<I', data, len(data) - 12)
        if length > len(data) - 12:
            raise ValueError('a Metal library whose list of missing functions is damaged')
        said = json.loads(data[-12 - length:-12])
    else:
        return {}
    if not isinstance(said, dict) or len(said) > MOST or not all(isinstance(one, str) and isinstance(why, str) for one, why in said.items()):
        raise ValueError('a Metal library whose list of missing functions is damaged')
    return said


NAMED = 16                  # more functions than this that are missing for one reason get one line together


def in_words(missing, made=(), where='the library'):
    """The sentences that say what is MISSING in the library WHERE. A name that is in MADE is in it, and the phone cannot run it."""
    groups, lines = {}, []
    for name, why in sorted(missing.items()):
        groups.setdefault((why, name in made), []).append(''.join(c for c in name if c.isprintable()))      # names come out of the project's sources
    for (why, there), names in groups.items():
        for one in names if len(names) <= NAMED else ['%s and %d more functions' % (names[0], len(names) - 1)]:
            lines.append(('the phone cannot run %s of %s: %s' % (one, where, why) if there else '%s does not have %s: %s' % (where, one, why)))
    return sorted(lines)
