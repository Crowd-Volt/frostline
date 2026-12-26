"""Run the actual result collector with isolated per-process snapshots and logs."""
from pathlib import Path
import ast
import contextlib
import errno
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import textwrap
import unittest
from _names import RUNNER_PY

SOURCE = Path(__file__).resolve().parents[4] / RUNNER_PY
GUEST_READERS = {'_GDIR', 'guest_root', 'guest_dir', 'guest_parent', '_guest_temp', 'guest_write', 'guest_open', 'guest_read', 'guest_names', 'guest_lines',
                 'GUEST_LINES_BUDGET', 'GUEST_LINES_CHUNK', 'GUEST_LINE_CAP', 'GUEST_NAMES_MAX', 'gl_shader_names'}


class ShaderCounters(unittest.TestCase):
    def collect(self, snapshots, stderr, cache: dict | None = None):
        source = SOURCE.read_text()
        start = source.index('        # L3-0357: count only')
        stop = source.index("    def save():", start)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'p'; (root / 'frames').mkdir(parents=True)   # the prefix below its write root
            for pid, body in enumerate(snapshots):
                (root / 'frames' / ('gl-shaders-%d.json' % pid)).write_text(body)
            (root / 'stderr.log').write_text(stderr)
            ctx = dict(Path=Path, prefix=root, prefix_fn=lambda: root, run=root, json=json, os=os, re=re, record={'displayhost_cache': cache} if cache else {},   # r2: record_writer takes prefix_fn
                       contextmanager=contextlib.contextmanager, errno=errno, hashlib=hashlib, secrets=secrets, stat=stat, _err={'pos': 0})
            helpers = [n for n in ast.parse(source).body if getattr(n, 'name', None) in GUEST_READERS
                       or any(getattr(t, 'id', None) in GUEST_READERS for t in getattr(n, 'targets', ()))]
            exec(compile(ast.Module(body=helpers, type_ignores=[]), RUNNER_PY, 'exec'), ctx)   # SEC-H2: the real guest file helpers
            exec(textwrap.dedent(source[start:stop]), ctx)
            return ctx['record']

    def test_inactive_is_unknown(self):
        self.assertIsNone(self.collect([], '')['gl_shader_build_failed'])

    def test_counts_across_processes_and_both_pipeline_paths(self):
        result = self.collect([
            '{"gl_shader_counter_active":true,"gl_shader_build_failed":3}',
            '{"gl_shader_counter_active":true,"gl_shader_build_failed":2}',
            '{"gl_shader_counter_active":false,"gl_shader_build_failed":99}',
            'incomplete',
        ], 'frostline-metal-pipeline-failed\nIndium: compute pipeline k (1x1x1) was not created (VkResult -1); its dispatches are skipped\nunrelated\n')
        self.assertEqual(result['gl_shader_build_failed'], 5)
        self.assertEqual(result['metal_pipeline_failed'], 2)

    def test_active_zero_is_observed(self):
        self.assertEqual(self.collect(['{"gl_shader_counter_active":true,"gl_shader_build_failed":0}'], '')['gl_shader_build_failed'], 0)

    def test_repeated_failure_keeps_shader_identity_and_reason_code(self):
        identity = 'ab' * 32
        line = 'frostline-gl-shader-build-failed pid=42 failure=%d shader_sha256=' + identity + ' flags=0x4 rc=521 entry=build_from_source reason=CVMS_ERROR_NO_MEMORY\n'
        result = self.collect(['{"gl_shader_counter_active":true,"gl_shader_build_failed":2}'], line % 1 + line % 2)
        self.assertEqual(result['gl_shader_failures'], [dict(shader_sha256=identity, flags='0x4', return_code=521, count=2)])
        self.assertFalse(result['gl_shader_ids_truncated'])

    def test_failure_log_survives_a_missing_snapshot(self):
        line = 'frostline-gl-shader-build-failed pid=42 failure=1 shader_sha256=' + 'cd' * 32 + ' flags=0x4 rc=521\n'
        result = self.collect([], line)
        self.assertEqual(result['gl_shader_build_failed'], 1)
        self.assertTrue(result['gl_shader_counter_active'])

    def test_metal_source_failure_is_distinct_from_pipeline_failure(self):
        result = self.collect([], 'FLIndiumMetal: newLibraryWithSource: abc (call 1) failed after 31 ms: clang-19 -E failed:\n')
        self.assertEqual(result['metal_shader_build_failed'], 1)
        self.assertEqual(result['metal_pipeline_failed'], 0)

    def test_a_display_server_that_refused_its_cache_is_not_said_to_have_mapped_it(self) -> None:
        """launcher.c ends DisplayHost where the runtime's libraries are in this cache alone and its room for hooks is not there"""
        said = 'frostline-dhcache refused pid=42: /a is not mapped\n'
        mapped = {'ok': True, 'state': 'mapped', 'islands': '/a>/b@0x3f00+0x100'}
        self.assertEqual(self.collect([], said, dict(mapped))['displayhost_cache'],
                         dict(mapped, ok=False, state='refused', reason='pid=42: /a is not mapped'))
        self.assertEqual(self.collect([], 'frostline-dhcache islands ready pid=42\n', dict(mapped))['displayhost_cache'], mapped)
        # any process of the run can write such a line: it never makes more of a cache than the runner said
        off = {'ok': False, 'state': 'uncached', 'reason': 'no admitted cache'}
        self.assertEqual(self.collect([], said, dict(off))['displayhost_cache'], off)
        self.assertNotIn('displayhost_cache', self.collect([], said))
        self.assertIn('"frostline-dhcache refused pid=', (SOURCE.parents[1] / 'arm-display/launcher.c').read_text())
