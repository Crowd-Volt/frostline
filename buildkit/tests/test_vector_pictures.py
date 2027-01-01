"""The asset compiler of a kit (assets/patches/0009-vector-pictures.patch): the size, place and colours of a picture that it makes of a PDF or an SVG"""
import json
import os
import re
import struct
import zlib
from pathlib import Path

from support import Case, unittest

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))
SVG = '<svg xmlns="http://www.w3.org/2000/svg" %s</svg>'
SQUARE = '<rect width="5" height="5"/>'


def turned_page():
    """A page of 10 x 5 points with /Rotate 90, and a red box of 2 x 1 at its lower left"""
    draw = b'1 0 0 rg 0 0 2 1 re f'
    return (b'%%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n'
            b'3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 10 5]/Rotate 90/Contents 4 0 R>>endobj\n'
            b'4 0 obj<</Length %d>>stream\n%s\nendstream endobj\ntrailer<</Root 1 0 R>>\n' % (len(draw), draw))


def pixels(png):
    """Width, height and the rows of RGBA of a PNG file with 8 bits"""
    at, data, width, height, parts = 8, b'', 0, 0, 0
    while at < len(png):
        length, kind = struct.unpack_from('>I4s', png, at)
        body, at = png[at + 8:at + 8 + length], at + 12 + length
        if kind == b'IHDR':
            width, height, _, color = struct.unpack_from('>IIBB', body)
            parts = {0: 1, 2: 3, 4: 2, 6: 4}[color]
        data += body if kind == b'IDAT' else b''
    data, line, rows = zlib.decompress(data), width * parts, [bytes(width * parts)]
    for y in range(height):
        how, row = data[y * (line + 1)], bytearray(data[y * (line + 1) + 1:(y + 1) * (line + 1)])
        for x in range(line):
            left, up, corner = row[x - parts] if x >= parts else 0, rows[-1][x], rows[-1][x - parts] if x >= parts else 0
            guess = left + up - corner
            row[x] = (row[x] + (0, left, up, (left + up) // 2, min((left, up, corner), key=lambda one: abs(guess - one)))[how]) & 255
        rows.append(bytes(row))
    def full(one):
        return (one[0],) * 3 + (one[1] if parts == 2 else 255,) if parts < 3 else (*one[:3], one[3] if parts == 4 else 255)
    return width, height, [[full(row[x:x + parts]) for x in range(0, line, parts)] for row in rows[1:]]


@unittest.skipUnless((KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class VectorPictures(Case):
    def picture(self, name, data):
        """The picture at one pixel for each point, and what the tool said"""
        at = self.dir / re.sub(r'\W', '-', name)
        self.file(at / 'A.xcassets/Contents.json', '{"info": {"author": "xcode", "version": 1}}')
        self.file(at / 'A.xcassets/one.imageset/Contents.json', json.dumps({'images': [{'idiom': 'universal', 'filename': name}], 'info': {'author': 'xcode', 'version': 1}}))
        self.file(at / 'A.xcassets/one.imageset' / name, data)
        done = self.run_tool(KIT / 'swb/bin/actool', at / 'A.xcassets', '--compile', at, '--platform', 'iphonesimulator', '--target-device', 'iphone', '--target-device', 'ipad',
                             '--minimum-deployment-target', '17.0')
        self.run_tool(KIT / 'bin/accord', 'extract', at / 'Assets.car', at / 'pictures')
        made = at / 'pictures' / (name + '.Scale1.png')
        return pixels(made.read_bytes()) if made.exists() else None, done.stdout + done.stderr

    def test_a_turned_page_of_a_pdf_is_drawn_as_it_is(self):
        (width, height, rows), _ = self.picture('page.pdf', turned_page())
        self.assertEqual((width, height), (10, 5))
        self.assertEqual([(x, y) for y in range(5) for x in range(10) if rows[y][x][3] == 255], [(0, 4), (1, 4)])

    def test_the_size_of_an_svg(self):
        for name, words, size in (('unit.svg', 'width="1cm" height="1in">', (29, 72)),              # an inch has 72 points for Xcode
                                  ('part.svg', 'width="10.2" height="20">', (11, 20)),
                                  ('line.svg', 'stroke-width="1.5" width="24" height="12">', (24, 12)),
                                  ('quotes.svg', "width='24' height='12'>", (24, 12)),
                                  ('box.svg', 'width="100%" height="100%" viewBox="0 0 24 12">', (24, 12))):
            with self.subTest(name):
                made, _ = self.picture(name, SVG % (words + SQUARE))
                self.assertEqual(made and made[:2], size)

    def test_a_gradient_has_the_colours_of_xcode(self):
        made, _ = self.picture('red-to-blue.svg', SVG % ('width="101" height="4"><linearGradient id="g"><stop offset="0" stop-color="#f00"/><stop offset="1" stop-color="#00f"/></linearGradient>'
                                                         '<rect width="101" height="4" fill="url(#g)"/>'))
        middle = made[2][2][50]
        self.assertTrue(all(abs(have - want) <= 2 for have, want in zip(middle, (0x92, 0x22, 0x96, 255))), middle)

    def test_what_looks_different_or_is_missing_is_told(self):
        made, said = self.picture('words.svg', SVG % 'width="40" height="20"><text y="15">Hi</text>')
        self.assertEqual(made[:2], (40, 20))
        self.assertRegex(said, r'warning: \S+/words\.svg: its text is drawn in a font of this machine')
        made, said = self.picture('broken.svg', '<svg xmlns="http://www.w3.org/2000/svg" width="4"><rect>')
        self.assertIsNone(made)
        self.assertRegex(said, r'warning: \S+/broken\.svg: no picture of it is in the app')


if __name__ == '__main__':
    unittest.main()
