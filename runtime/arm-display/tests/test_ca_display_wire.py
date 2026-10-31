"""Independent plist parse of the actual producer, plus bounded-writer controls."""
import ctypes
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class CADisplayWire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='ca-display-wire-')
        source = Path(cls.tmp.name) / 'check.c'
        source.write_text('#include "ca_display_wire.h"\n'
                          'size_t encode(void *b,size_t n){return ca_display_bplist_encode(b,n,1,"LCD","primary");}\n'
                          'int verify(const void *b,size_t n,unsigned id){return ca_display_bplist_verify(b,n,id,"LCD","primary");}\n')
        library = Path(cls.tmp.name) / 'check.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-Wall', '-Wextra', '-Werror',
                        '-I', str(HERE.parent), str(source), '-o', str(library)], check=True)
        cls.lib = ctypes.CDLL(str(library))
        cls.lib.encode.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        cls.lib.encode.restype = ctypes.c_size_t
        cls.lib.verify.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint]
        cls.lib.verify.restype = ctypes.c_int

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def encoded(self):
        buf = ctypes.create_string_buffer(256)
        length = self.lib.encode(buf, len(buf))
        self.assertGreater(length, 0)
        return bytes(buf[:length])

    def test_independent_parser_sees_actual_resource_metadata(self):
        data = self.encoded()
        self.assertEqual(plistlib.loads(data), [{'kCADisplayName': 'LCD',
                                                'kCADisplayDeviceName': 'primary',
                                                'kCADisplayId': 1}])
        self.assertEqual(self.lib.verify(data, len(data), 1), 1)
        self.assertEqual(self.lib.verify(data, len(data), 2), 0)
        self.assertEqual(self.encoded(), data)

    def test_short_buffers_do_not_overrun_and_refuse(self):
        length = len(self.encoded())
        for capacity in range(length):
            with self.subTest(capacity=capacity):
                buf = ctypes.create_string_buffer(b'Z' * 288, 288)
                self.assertEqual(self.lib.encode(ctypes.byref(buf, 16), capacity), 0)
                self.assertEqual(buf.raw[:16], b'Z' * 16)
                self.assertEqual(buf.raw[16 + capacity:], b'Z' * (272 - capacity))

    def test_truncations_and_changed_display_are_refused(self):
        data = self.encoded()
        for length in range(len(data)):
            with self.subTest(length=length):
                self.assertEqual(self.lib.verify(data, length, 1), 0)
        changed = data.replace(b'LCD', b'BAD')
        self.assertEqual(plistlib.loads(changed)[0]['kCADisplayName'], 'BAD')
        self.assertEqual(self.lib.verify(changed, len(changed), 1), 0)


if __name__ == '__main__':
    unittest.main()
