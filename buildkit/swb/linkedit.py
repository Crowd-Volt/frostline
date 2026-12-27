"""Mends what llvm-strip and llvm-install-name-tool 18 write: they put the names of the symbols right behind the table of the pointers' symbols, whose entries have four bytes. After an
odd number of them the names begin in the middle of a word, and iOS 27 does not load the file when it was built with its SDK: "Library not loaded ... mis-aligned LINKEDIT string pool"."""
import hashlib
import struct

SYMTAB, SEGMENT, SIGNATURE = 0x2, 0x19, 0x1d
FAT = {b'\xca\xfe\xba\xbe': ('>iIIII', 20), b'\xca\xfe\xba\xbf': ('>iIQQII', 32)}
PAGE = 0x4000


def aligned(data):
    """The Mach-O file DATA, thin or universal, with its names at a multiple of eight; DATA itself where they are"""
    if bytes(data[:4]) not in FAT:
        return one(data)
    form, step = FAT[bytes(data[:4])]
    entries = [list(struct.unpack_from(form, data, 8 + number * step)) for number in range(struct.unpack_from('>I', data, 4)[0])]
    parts = [bytes(data[at:at + size]) for _, _, at, size, *_ in entries]
    mended = [one(part) for part in parts]
    if mended == parts:
        return data
    made = bytearray(data[:8 + len(parts) * step])
    for number, (entry, part) in enumerate(zip(entries, mended)):
        made.extend(bytes(-len(made) % (1 << entry[4])))
        entry[2:4] = len(made), len(part)
        made.extend(part)
        struct.pack_into(form, made, 8 + number * step, *entry)
    return bytes(made)


def one(data):
    found, at = {}, 32
    if data[:4] != b'\xcf\xfa\xed\xfe':
        return data
    for _ in range(struct.unpack_from('<I', data, 16)[0]):
        kind, size = struct.unpack_from('<II', data, at)
        if kind in (SYMTAB, SIGNATURE) or kind == SEGMENT and data[at + 8:at + 24].rstrip(b'\0') == b'__LINKEDIT':
            found[kind] = at
        at += size
    if not {SYMTAB, SEGMENT} <= found.keys():
        return data
    names, length = struct.unpack_from('<II', data, found[SYMTAB] + 16)
    room, end = -names % 8, names + length
    if not room or not length:
        return data
    made = bytearray(data)
    signature = struct.unpack_from('<I', data, found[SIGNATURE] + 8)[0] if SIGNATURE in found else None
    if signature is None and end == len(data):
        made[names:names] = bytes(room)
        size = struct.unpack_from('<Q', data, found[SEGMENT] + 48)[0] + room
        struct.pack_into('<Q', made, found[SEGMENT] + 48, size)
        struct.pack_into('<Q', made, found[SEGMENT] + 32, max(struct.unpack_from('<Q', data, found[SEGMENT] + 32)[0], size + -size % PAGE))
    elif signature is not None and end + room <= signature:                     # it begins at a multiple of 16, so there is room before it
        made[names:end + room] = bytes(room) + data[names:end]
    else:
        raise ValueError('the names of its symbols do not begin at a multiple of 8, and there is no room to move them')
    struct.pack_into('<I', made, found[SYMTAB] + 16, names + room)
    if signature is not None:
        sum_again(made, signature)
    return bytes(made)


def sum_again(data, at):
    """Writes the sums of the pages of DATA into the ad hoc signature at AT, which one of LLVM's tools made: one directory of code with SHA-256"""
    for number in range(struct.unpack_from('>I', data, at + 8)[0]):
        place, start = struct.unpack_from('>II', data, at + 12 + number * 8)
        start += at
        if place or struct.unpack_from('>I', data, start)[0] != 0xfade0c02:
            continue
        sums, pages, limit, size, kind, page = (struct.unpack_from(form, data, start + where)[0] for form, where in (('>I', 16), ('>I', 28), ('>I', 32), ('B', 36), ('B', 37), ('B', 39)))
        if (size, kind) != (32, 2):
            raise ValueError('its signature has sums of a kind that is not known here')
        for one_page in range(pages):
            data[start + sums + one_page * 32:start + sums + one_page * 32 + 32] = hashlib.sha256(data[one_page << page:min((one_page + 1) << page, limit)]).digest()
