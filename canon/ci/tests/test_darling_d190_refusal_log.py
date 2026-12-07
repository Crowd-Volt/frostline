#!/usr/bin/env python3
"""Regression tests for the review #476 fixes in the D190 patch (canon/darling/series/0180-D190-...).

The series patch is the only form of D190 in this repository, so the checks read the lines it adds. The LOG=0 gate is also compiled
and run: the added dtape_d190_mode / dtape_d190_refusal functions are extracted and linked against a counting stub."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

PATCH = Path(__file__).resolve().parents[2] / 'darling/series/0180-D190-shared-anon-stale-retire-and-refusal-log.patch'


def added_lines():
    return [l[1:] for l in PATCH.read_text().splitlines() if l.startswith('+') and not l.startswith('+++')]


def post_image():
    """Context and added lines of the patch's hunks (the patched text around each change)."""
    out, inside = [], False
    for l in PATCH.read_text().splitlines():
        if l.startswith('@@'):
            inside = True
        elif l.startswith('diff --git'):
            inside = False
        elif inside and l[:1] in (' ', '+'):
            out.append(l[1:])
    return out


def calls(lines, name):
    """Each call of name( joined with its continuation lines up to the closing ');'."""
    out = []
    for i, l in enumerate(lines):
        if name + '(' in l and not l.lstrip().startswith(('static', '/*', '*')):
            text = l
            j = i
            while not text.rstrip().endswith((';', '*/')) and j + 1 < len(lines):
                j += 1
                text += lines[j]
            out.append(text)
    return out


def function(text, signature):
    start = text.index(signature)
    depth = 0
    for k in range(text.index('{', start), len(text)):
        depth += {'{': 1, '}': -1}.get(text[k], 0)
        if depth == 0:
            return text[start:k + 1] + ';\n'
    raise AssertionError('unterminated ' + signature)


class D190Review476(unittest.TestCase):
    def setUp(self):
        self.lines = added_lines()

    def test_p1_appeared_record_snapshot_is_taken_under_the_lock(self):
        self.lines = post_image()
        i = next(k for k, l in enumerate(self.lines) if 'appeared.address = entries[0]->address;' in l)
        unlock = next(k for k in range(i, len(self.lines)) if 'dtape_mutex_unlock(&map->shared_entry_lock);' in self.lines[k])
        self.assertIn('appeared.size = entries[0]->size;', self.lines[i + 1])
        lock = max(k for k in range(i) if 'dtape_mutex_lock(&map->shared_entry_lock);' in self.lines[k])
        self.assertLess(lock, i)
        after = self.lines[unlock + 1:unlock + 8]
        self.assertFalse(any('entries[' in l for l in after), after)
        self.assertTrue(any('"a record appeared during the copy"' in l and '&appeared' in l for l in after), after)

    def test_p2_unfilled_region_is_never_logged(self):
        self.assertTrue(any('source_region = {0}, region_info = {0}' in l for l in self.lines))
        logged = [c for c in calls(self.lines, 'dtape_d190_refusal') + calls(self.lines, 'dtape_export_refusal') if '&region_info' in c]
        self.assertTrue(logged)
        for c in logged:
            self.assertRegex(c, r'(post_copy_region|remapped_region) \? &region_info : NULL', c)
        for flag in ('post_copy_region', 'remapped_region'):
            self.assertTrue(any(re.search(r'bool %s = dtape_hooks->task_get_memory_region_info\(' % flag, l) for l in self.lines), flag)

    def test_p2_every_d190_log_site_is_gated(self):
        raw = calls(self.lines, 'dtape_export_refusal')
        self.assertEqual(len(raw), 1, raw)   # only inside dtape_d190_refusal
        text = '\n'.join(self.lines)
        self.assertIn('dtape_export_refusal', function(text, 'static void dtape_d190_refusal('))
        retired = next(k for k, l in enumerate(self.lines) if '"d190 retired' in l)
        self.assertIn('dtape_d190_mode() != 0 &&', self.lines[retired - 1])
        # the export/import wrappers' d190 lines return early when dtape_d190_mode() == 0
        self.assertGreaterEqual(text.count('if (mode == 0'), 2)

    def test_p2_log_gate_compiled(self):
        cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
        if not cc:
            self.skipTest('no C compiler')
        text = '\n'.join(self.lines)
        src = '''#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
typedef struct { uint64_t start_address, page_count; int shared; } dtape_memory_region_info_t;
typedef struct { uint64_t address, size; } dtape_map_shared_entry_t;
static int refusals;
static void dtape_export_refusal(const char* why, uint64_t start, uint64_t size, const dtape_memory_region_info_t* region,
	const dtape_map_shared_entry_t* entry) { (void)why; (void)start; (void)size; (void)region; (void)entry; refusals++; }
''' + 'static int dtape_d190_mode(void);\n' + function(text, 'static void dtape_d190_refusal(') + function(text, 'static int dtape_d190_mode(void) {') + '''
int main(void) { dtape_d190_refusal("x", 0, 0, NULL, NULL); printf("%d\\n", refusals); return 0; }
'''
        with tempfile.TemporaryDirectory() as d:
            c, exe = Path(d) / 'gate.c', Path(d) / 'gate'
            c.write_text(src)
            subprocess.run([cc, '-std=c11', '-Wall', '-Werror', '-o', str(exe), str(c)], check=True)
            env = {k: v for k, v in os.environ.items() if k != 'DARLINGSERVER_D190_LOG'}
            on = subprocess.run([str(exe)], env=env, capture_output=True, text=True, check=True).stdout.strip()
            off = subprocess.run([str(exe)], env=dict(env, DARLINGSERVER_D190_LOG='0'), capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual((on, off), ('1', '0'))


if __name__ == '__main__':
    unittest.main()
