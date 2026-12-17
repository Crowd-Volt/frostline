"""Owned host-C controls against the production decoder and a genuine capture.

These exercise wire parsing only; the real BKS probe supplies IPC evidence.
"""
import ctypes
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class BootstrapWire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='display-wire-')
        source = Path(cls.tmp.name) / 'check.c'
        # bootstrap_wire.h takes the Mach port calls from its includer (launcher.c includes the SDK's mach headers first);
        # on the host they are stubs, and this parsing control never calls them
        source.write_text('#include <stdint.h>\n'
                          '#define MACH_PORT_RIGHT_RECEIVE 1\n#define MACH_MSG_TYPE_MAKE_SEND 20\n'
                          'static inline uint32_t mach_task_self(void){return 0;}\n'
                          'static inline int mach_port_allocate(uint32_t t,int r,uint32_t *p){(void)t;(void)r;*p=0;return 1;}\n'
                          'static inline int mach_port_insert_right(uint32_t t,uint32_t n,uint32_t p,int k)'
                          '{(void)t;(void)n;(void)p;(void)k;return 1;}\n'
                          '#define MACH_PORT_TYPE_DEAD_NAME 0x100000u\n#define MACH_PORT_TYPE_RECEIVE 0x20000u\ntypedef uint32_t mach_port_type_t;\n'
                          'static inline int mach_port_mod_refs(uint32_t t,uint32_t n,int r,int d)'
                          '{(void)t;(void)n;(void)r;(void)d;return 1;}\n'
                          'static inline int mach_port_deallocate(uint32_t t,uint32_t n){(void)t;(void)n;return 1;}\n'
                          'static inline int mach_port_type(uint32_t t,uint32_t n,mach_port_type_t *k){(void)t;(void)n;*k=0;return 1;}\n'
                          '#include "bootstrap_wire.h"\n'
                          'int check(const void *b,size_t n){struct bootstrap_lookup r;'
                          'if(bootstrap_decode_lookup(b,n,&r))return -1;'
                          'if(!bootstrap_lookup_supported(&r))return -2;'
                          'return !strcmp(r.name,"com.apple.backboard.display.services")?1:0;}\n'
                          'int policy(unsigned routine,const void *b,size_t n){struct bootstrap_lookup r;'
                          'int decoded=bootstrap_decode_request(b,n,routine,&r)==0;'
                          'return bootstrap_lookup_error(routine,decoded?&r:0);}\n'
                          'int complex_refusal(const void *b,size_t n){return bootstrap_complex_refusal(b,n);}\n')
        lib = Path(cls.tmp.name) / 'check.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-Wall', '-Wextra', '-Werror',
                        '-I', str(HERE.parent), str(source), '-o', str(lib)], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.check.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        cls.lib.check.restype = ctypes.c_int
        cls.lib.policy.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t]
        cls.lib.policy.restype = ctypes.c_int
        cls.lib.complex_refusal.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        cls.lib.complex_refusal.restype = ctypes.c_int
        cls.body = bytes.fromhex(''.join(line for line in
            (HERE / 'bootstrap-lookup.hex').read_text().splitlines() if not line.startswith('#')))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, body):
        return self.lib.check(bytes(body), len(body))

    def changed(self, offset, value):
        data = bytearray(self.body)
        data[offset:offset + len(value)] = value
        return data

    def test_genuine_capture(self):
        self.assertEqual(self.check(self.body), 1)

    def test_port_bearing_interface_is_only_recognized_for_refusal(self):
        # First 80 bytes of owned h63-L's actual routine-712 receive. The
        # attached right is not dereferenced by this pure parsing control.
        frame = bytes.fromhex(
            '121100805000000013530000030a000000000000c802004001000000'
            '0322000000000000000011003f6370780500000000f0000018000000'
            '01000000736572766963652d706f72740000000000d00000')
        self.assertEqual(len(frame), 80)
        self.assertEqual(self.lib.complex_refusal(frame, len(frame)), 1)
        self.assertEqual(self.lib.policy(712, frame[40:], 40), 45)
        for n in range(len(frame)):
            self.assertEqual(self.lib.complex_refusal(frame[:n], n), 0)
        for offset in [0, 4, 16, 20, 24, 32, 36, 37, 38, 39, *range(40, 80)]:
            changed = bytearray(frame)
            changed[offset] ^= 1
            self.assertEqual(self.lib.complex_refusal(bytes(changed), len(changed)), 0, offset)
        for offset in [8, 12, 28]:
            changed = bytearray(frame)
            changed[offset:offset+4] = bytes(4)
            self.assertEqual(self.lib.complex_refusal(bytes(changed), len(changed)), 0, offset)

    def test_every_truncation_and_trailing_byte(self):
        for n in range(len(self.body)):
            with self.subTest(n=n):
                self.assertEqual(self.check(self.body[:n]), -1)
        self.assertEqual(self.check(self.body + b'\0'), -1)

    def test_header_lengths_count_and_each_value_type(self):
        for offset in [0, 4, 8, 12, 16, 28, 52, 80, 100, 156, 180]:
            with self.subTest(offset=offset):
                self.assertEqual(self.check(self.changed(offset, b'\xff')), -1)

    def test_keys_padding_and_string_boundaries(self):
        for offset in [20, 27, 48, 79, 99, 147, 151, 155, 179]:
            with self.subTest(offset=offset):
                self.assertEqual(self.check(self.changed(offset, b'\xff')), -1)
        self.assertEqual(self.check(self.changed(108, b'\0')), -1)
        self.assertEqual(self.check(self.changed(104, (500).to_bytes(4, 'little'))), -1)
        # Replace an equal-width key with a duplicate, retaining valid framing.
        self.assertEqual(self.check(self.changed(148, b'name\0\0\0\0')), -1)

    def test_nondefault_policy_values_refused(self):
        for offset in [32, 56, 84, 160, 184]:
            with self.subTest(offset=offset):
                self.assertEqual(self.check(self.changed(offset, b'\x01')), -2)

    def test_unknown_service_is_not_provided(self):
        self.assertEqual(self.check(self.changed(108, b'x')), 0)

    def test_other_interfaces_reply_error_without_admission(self):
        self.assertEqual(self.lib.policy(207, self.body, len(self.body)), 0)
        self.assertEqual(self.lib.policy(804, self.body, len(self.body)), 45)
        self.assertEqual(self.lib.policy(207, self.body, 12), 45)
        unknown = bytes(self.changed(108, b'x'))
        self.assertEqual(self.lib.policy(207, unknown, len(unknown)), 124)

    def test_genuine_diagnostic_lookup_is_missing_not_supported(self):
        body = bytes.fromhex(''.join(line for line in
            (HERE / 'diagnostic-lookup.hex').read_text().splitlines() if not line.startswith('#')))
        self.assertEqual(self.lib.policy(804, body, len(body)), 124)
        self.assertEqual(self.lib.policy(207, body, len(body)), 45)
        for n in range(len(body)):
            with self.subTest(n=n):
                self.assertEqual(self.lib.policy(804, body[:n], n), 45)


if __name__ == '__main__':
    unittest.main()
