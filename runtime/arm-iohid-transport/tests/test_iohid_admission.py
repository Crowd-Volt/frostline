"""Host-C controls for the com.apple.iohideventsystem admission in bootstrap_wire.h.

Bodies use the serialization bootstrap_decode_request parses, with the exact keys
libxpc bootstrap_look_up3 (0x18250) and __bootstrap_create_request (0x181a8) send
for IOKit's bootstrap_look_up2(bp, name, &port, 0, 8). Also re-runs main's existing
test_bootstrap_wire.py against the given header so unrelated policy is unchanged.
Usage: test_iohid_admission.py <directory containing bootstrap_wire.h>
"""
import ctypes
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

HEADER_DIR = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / 'arm-display'
MAIN = 'a22fb9af91f2a92022f033a37fe9ce64549fa516'


def key(name):
    raw = name.encode() + b'\0'
    return raw + b'\0' * (-len(raw) % 4)


def body(name='com.apple.iohideventsystem', flags=8, handle=0, type_=7, targetpid=0, instance=bytes(16), drop=None):
    entries = []
    for k, tag, value in [('handle', 0x4000, struct.pack('<Q', handle)), ('instance', 0xa000, instance),
                          ('flags', 0x4000, struct.pack('<Q', flags)),
                          ('name', 0x9000, None), ('type', 0x4000, struct.pack('<Q', type_)),
                          ('targetpid', 0x3000, struct.pack('<q', targetpid))]:
        if k == drop:
            continue
        if value is None:
            raw = name.encode() + b'\0'
            value = struct.pack('<I', len(raw)) + raw + b'\0' * (-len(raw) % 4)
        entries.append(key(k) + struct.pack('<I', tag) + value)
    payload = struct.pack('<I', len(entries)) + b''.join(entries)
    return struct.pack('<III', 0x7870633f, 5, 0xf000) + struct.pack('<I', len(payload)) + payload


class Admission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='iohid-admission-')
        source = Path(cls.tmp.name) / 'check.c'
        source.write_text('#include "bootstrap_wire.h"\n'
                          'void admit(unsigned port){bootstrap_admit_iohid_event_system(port);}\n'
                          'int policy(unsigned routine,const void *b,size_t n){struct bootstrap_lookup r;'
                          'int decoded=bootstrap_decode_request(b,n,routine,&r)==0;'
                          'return bootstrap_lookup_error(routine,decoded?&r:0);}\n'
                          'unsigned port(unsigned routine,const void *b,size_t n){struct bootstrap_lookup r;'
                          'if(bootstrap_decode_request(b,n,routine,&r))return 0xffffffffu;'
                          'return bootstrap_lookup_port(&r);}\n'
                          'int complex_refusal(const void *b,size_t n){return bootstrap_complex_refusal(b,n);}\n')
        lib = Path(cls.tmp.name) / 'check.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-Wall', '-Wextra', '-Werror', '-I', str(HEADER_DIR),
                        str(source), '-o', str(lib)], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.admit.argtypes = [ctypes.c_uint]
        cls.lib.policy.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t]
        cls.lib.policy.restype = ctypes.c_int
        cls.lib.port.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t]
        cls.lib.port.restype = ctypes.c_uint

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def tearDown(self):
        self.lib.admit(0)

    def policy(self, b, routine=207):
        return self.lib.policy(routine, b, len(b))

    def test_unadmitted_is_unknown_service_like_main(self):
        self.assertEqual(self.policy(body()), 124)
        self.assertEqual(self.lib.port(207, body(), len(body())), 0)

    def test_exact_iokit_lookup_admitted_with_actual_right(self):
        self.lib.admit(4243)
        self.assertEqual(self.policy(body()), 0)
        self.assertEqual(self.lib.port(207, body(), len(body())), 4243)

    def test_other_shapes_get_no_right(self):
        self.lib.admit(4243)
        for changed in [dict(flags=0), dict(flags=9), dict(flags=8 | 512), dict(handle=1), dict(type_=6),
                        dict(targetpid=1), dict(instance=b'\1' + bytes(15))]:
            with self.subTest(**{k: str(v) for k, v in changed.items()}):
                self.assertEqual(self.policy(body(**changed)), 45)
        self.assertEqual(self.policy(body(), routine=804), 45)  # not a routine-804 body: undecodable
        self.assertEqual(self.policy(body(drop='flags')), 45)

    def test_retired_admission_is_unknown_again(self):
        self.lib.admit(4243)
        self.lib.admit(0)
        self.assertEqual(self.policy(body()), 124)

    def test_neighbouring_names_unaffected(self):
        self.lib.admit(4243)
        for name in ['com.apple.iohideventsystem.available', 'com.apple.iohideventsystem2', 'com.apple.backboard.hid.services']:
            with self.subTest(name=name):
                self.assertEqual(self.policy(body(name=name)), 124)
                self.assertEqual(self.lib.port(207, body(name=name), len(body(name=name))), 0)

    def test_existing_main_wire_tests_pass_with_this_header(self):
        repo = Path(__file__).resolve()
        while not (repo / '.git').exists():
            repo = repo.parent
        work = Path(self.tmp.name) / 'existing'
        (work / 'tests').mkdir(parents=True)
        shutil.copyfile(HEADER_DIR / 'bootstrap_wire.h', work / 'bootstrap_wire.h')
        for name in ['test_bootstrap_wire.py', 'bootstrap-lookup.hex', 'diagnostic-lookup.hex']:
            data = subprocess.run(['git', '-C', str(repo), 'show', f'{MAIN}:runtime/arm-display/tests/{name}'],
                                  check=True, capture_output=True).stdout
            (work / 'tests' / name).write_bytes(data)
        result = subprocess.run([sys.executable, '-B', str(work / 'tests' / 'test_bootstrap_wire.py')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])


if __name__ == '__main__':
    unittest.main()
