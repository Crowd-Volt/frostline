#!/usr/bin/env python3
"""lab 4 L4-0138: tools/drawn.py on synthetic frames (python3 tools/tests/test_drawn.py)"""
import re, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import drawn as D
from PIL import Image, ImageDraw

tmp = Path(tempfile.mkdtemp())
white = Image.new('RGB', (402, 874), (255, 255, 255))
ImageDraw.Draw(white).text((50, 20), '8:45', fill=(0, 0, 0))   # a status bar clock only
white.save(tmp / 'white.png')
text = white.copy()
d = ImageDraw.Draw(text)
d.text((80, 400), 'Define your habits', fill=(0, 0, 0))
d.rectangle((32, 757, 370, 808), fill=(40, 90, 200))   # a filled button
text.save(tmp / 'text.png')
node = {'label': 'Define your habits', 'f': [72.5, 394, 256.9, 36]}
clock = {'label': '8:45', 'f': [55, 21, 37, 22]}
backdrop = {'label': 'LaunchBackground', 'f': [0, 0, 402, 874]}
assert D.frame_blank(tmp / 'white.png')[0] is True
assert D.frame_blank(tmp / 'text.png')[0] is False
assert D.drawn(tmp / 'white.png', node) is False
assert D.drawn(tmp / 'text.png', node) is True
assert D.drawn(tmp / 'text.png', clock) is None                 # above the status bar line: not the app's
assert D.label_nodes([node, clock, backdrop], re.compile(r'^\d{1,2}:\d{2}$')) == [node]
s = D.summary(tmp / 'white.png', [node, clock, backdrop])
assert s == {'labels': 1, 'drawn': 0, 'undrawn_sample': ['Define your habits']}, s
print('ok')
