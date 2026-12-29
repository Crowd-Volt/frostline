"""The kernels of examples/tiles and the sea that its shaders draw, on a phone, against the values that the same texts give with Metal's own compiler on a Mac (tiles-values.json, made
once; n_classes is worked out by hand). The example writes what it got to Documents/numbers.json on its phone.
usage: tiles.py NUMBERS.json    prints every kernel that is not the same and ends with 1 when one that is not in KNOWN is further away than Metal allows"""
import base64
import json
import re
import struct
import sys
from pathlib import Path

HALF = 'half is computed as float here, so a sum of halves is not rounded to 16 bits'
DRIVER = "the phone's driver works it out from other functions, less exactly than Metal asks for"
KNOWN = {**dict.fromkeys(('n_half_sum', 'n_half_sine', 'n_half_round', 'n_half_root', 'n_half_mix', 'n_half_memory', 'n_half_product'), HALF), **dict.fromkeys(('n_asin', 'n_acos', 'n_atan', 'n_atan2'), DRIVER),
         'n_tanpi': 'next to a pole', 'n_noise': 'the sine of a large number, times a large number', 'n_texture': 'a sampler of a GPU mixes with 8 bits, the driver with more', 'n_asinh': "Metal's own fast form is the one that is off: its precise one lies 3 steps from this"}
# how many steps of a float the language allows (Metal Shading Language Specification, 8.1)
ULP = dict(sin=4, cos=4, tan=6, asin=5, acos=5, atan=5, sinh=5, cosh=5, tanh=5, exp=5, exp2=4, log=4, log2=4, pow=16, powr=16, atan2=6, asinh=5, acosh=5, atanh=5, sinpi=4, cospi=4, tanpi=6, exp10=4, log10=4, sqrt=1, rsqrt=2, quotient=2.5, fmod=0)
WHOLE = set('''add multiply divide remainder divide_unsigned shift_left shift_right bits clz ctz popcount reverse_bits rotate extract_bits insert_bits mulhi absdiff char_wraps int_minimum select to_int to_uint unorm8 mulhi_signed madhi
madhi_signed addsat addsat_signed subsat subsat_signed madsat madsat_signed hadd hadd_signed rhadd rhadd_signed three_whole three_unsigned short_wraps layout atomic atomic_named groups reduce_largest add_int'''.split())


def step(bits):
    return bits if bits < 1 << 31 else (1 << 31) - bits


def compare(name, theirs, ours):
    """'same', 'near' (each number inside of what the language allows, or 2^-20 of the largest number there) or 'other', and in words where"""
    if theirs == ours:
        return 'same', ''
    a, b = (struct.unpack('<%dI' % (len(x) // 4), x) for x in (theirs, ours))
    if name[2:] in WHOLE or re.match(r'n_u?(?:char|long)_', name):
        i = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
        return 'other', 'number %d is %#x and not %#x' % (i, b[i], a[i])
    va, vb = (struct.unpack('<%df' % (len(x) // 4), x) for x in (theirs, ours))
    size = max([abs(x) for x in va if abs(x) < float('inf')] or [0])
    steps = [0 if v != v and w != w else 1 << 32 if (v == v) != (w == w) else abs(step(x) - step(y)) for x, y, v, w in zip(a, b, va, vb)]
    far = max(range(len(a)), key=steps.__getitem__)
    near = all(s <= ULP.get(name[2:], 4) or abs(v - w) <= size * 2 ** -20 for s, v, w in zip(steps, va, vb))
    return 'near' if near else 'other', 'number %d is %r and not %r, %d steps of a float' % (far, vb[far], va[far], steps[far])


def main(numbers):
    table = json.loads((Path(__file__).parent / 'tiles-values.json').read_text())
    said = json.loads(Path(numbers).read_text())
    sea = [bytes.fromhex(one) for one in table.pop('sea').split()], [bytes.fromhex(one) for one in said['sea']['sea'].split()]
    far = max(abs(a - b) for one, other in zip(*sea, strict=True) for a, b in zip(one, other, strict=True))
    print('the sea: 64 of its points, furthest %d of 255 apart' % far)
    ours, count, wrong = {**said['kernels'], **said['package']}, {}, far > 2
    for name, value in sorted(table.items()):
        got = ours.get(name, 'error: it did not run')
        how, words = ('missing', got) if got.startswith('error') else compare(name, base64.b64decode(value), b''.join(struct.pack('<I', int(got[i:i + 8], 16)) for i in range(0, len(got), 8)))
        count[how] = count.get(how, 0) + 1
        if how in ('missing', 'other'):
            print('%-8s %s: %s%s' % (how, name, words, ' (%s)' % KNOWN[name] if how == 'other' and name in KNOWN else ''))
            wrong += how == 'missing' or name not in KNOWN
    print('%d kernels: %s' % (len(table), ', '.join('%d %s' % (n, how) for how, n in sorted(count.items(), key=lambda one: -one[1]))))
    return bool(wrong)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]) if len(sys.argv) == 2 else __doc__)
