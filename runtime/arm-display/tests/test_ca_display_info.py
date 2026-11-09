"""Host-only encoder controls; no Apple frameworks, Mach calls or UI claims."""
import ctypes
import mmap
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import uuid

HERE = Path(__file__).resolve().parent


# canon4.2: the owned screen (arm-display/screen_geometry.h): 402x874 at 1x; mode 0x1087800000da8192.
SCREEN_W, SCREEN_H, SCREEN_MODE = 402, 874, 0x1087800000da8192

class WireString(ctypes.Structure):
    _fields_ = [('bytes', ctypes.c_char_p), ('length', ctypes.c_size_t)]


class Resource(ctypes.Structure):
    _fields_ = [('width', ctypes.c_uint32), ('height', ctypes.c_uint32),
                ('scale', ctypes.c_uint32), ('display_id', ctypes.c_uint32),
                ('provider_pid', ctypes.c_uint32), ('modes_address', ctypes.c_uint64),
                ('modes_allocation_bytes', ctypes.c_size_t), ('page_size', ctypes.c_size_t),
                ('uuid', WireString), ('container_id', WireString), ('product_name', WireString),
                ('ndr', ctypes.c_ubyte * 8)]


def string(value):
    return WireString(value, len(value))


class CADisplayInfo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='ca-display-info-')
        source = Path(cls.tmp.name) / 'check.c'
        source.write_text('#include "ca_display_info.h"\n'
                          'size_t encode(unsigned char *b,size_t n,const struct ca_display_info_resource *r,size_t *f)'
                          '{return ca_display_info_encode(b,n,r,f);}\n'
                          'uint64_t mode(uint32_t w,uint32_t h){return ca_display_info_mode(w,h);}\n')
        library = Path(cls.tmp.name) / 'check.so'
        subprocess.run(['cc', '-std=c11', '-shared', '-fPIC', '-Wall', '-Wextra', '-Werror',
                        '-I', str(HERE.parent), str(source), '-o', str(library)], check=True)
        cls.lib = ctypes.CDLL(str(library))
        cls.lib.encode.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                   ctypes.POINTER(Resource), ctypes.POINTER(ctypes.c_size_t)]
        cls.lib.encode.restype = ctypes.c_size_t
        cls.lib.mode.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        cls.lib.mode.restype = ctypes.c_uint64

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        # An actual host allocation backs the descriptor used by positive controls.
        self.page = mmap.mmap(-1, mmap.PAGESIZE)
        self.page_view = (ctypes.c_ubyte * mmap.PAGESIZE).from_buffer(self.page)
        self.address = ctypes.addressof(self.page_view)
        self.page[:8] = struct.pack('<Q', self.lib.mode(SCREEN_W, SCREEN_H))
        self.identity = (str(uuid.uuid4()) + '\0').encode()
        self.container = (str(uuid.uuid4()) + '\0').encode()
        self.product = b'Linux software framebuffer\0'
        self.resource = Resource(SCREEN_W, SCREEN_H, 1, 1, os.getpid(), self.address,
                                 mmap.PAGESIZE, mmap.PAGESIZE,
                                 string(self.identity), string(self.container), string(self.product),
                                 (ctypes.c_ubyte * 8)(0, 0, 0, 0, 1, 0, 0, 0))

    def tearDown(self):
        del self.page_view
        self.page.close()

    def encode(self, capacity=0x35c):
        buf = ctypes.create_string_buffer(b'Z' * (0x35c + 32), 0x35c + 32)
        fixed = ctypes.c_size_t(123)
        length = self.lib.encode(ctypes.byref(buf, 16), capacity,
                                  ctypes.byref(self.resource), ctypes.byref(fixed))
        return length, fixed.value, buf.raw

    def test_independent_client_walk_uses_real_mode_allocation_and_identity(self):
        length, fixed, storage = self.encode()
        self.assertGreater(length, 0)
        data = storage[16:16 + length]
        self.assertEqual(data[:24], bytes(24))  # sender owns the Mach header
        self.assertEqual(struct.unpack_from('<I', data, 24)[0], 5)
        self.assertEqual(data[0x68:0x70], bytes(self.resource.ndr))
        self.assertEqual(struct.unpack_from('<QII', data, 0x1c),
                         (self.address, 0x01000100, mmap.PAGESIZE))
        for descriptor in (0x2c, 0x3c, 0x4c):
            self.assertEqual(struct.unpack_from('<QII', data, descriptor),
                             (0, 0x01000100, 0))
        self.assertEqual(data[0x5c:0x68], bytes(10) + b'\x13\0')

        position = 0x78
        for expected, maximum in ((self.identity, 64), (self.container, 64), (self.product, 256)):
            offset, count = struct.unpack_from('<II', data, position)
            self.assertEqual(offset, 0)
            self.assertLessEqual(count, maximum)
            self.assertEqual(data[position + 8:position + 8 + count], expected)
            position += 8 + ((count + 3) & ~3)
        self.assertEqual(position, fixed)
        self.assertEqual(length - fixed, 0x14c)
        self.assertEqual(length, 0x1dc + sum((len(s) + 3) & ~3
                                          for s in (self.identity, self.container, self.product)))
        self.assertEqual(struct.unpack_from('<4I', data, fixed), (mmap.PAGESIZE, 0, 0, 1))
        actual_mode = struct.unpack_from('<Q', self.page)[0]
        self.assertEqual(struct.unpack_from('<QQ', data, fixed + 0x14), (actual_mode, actual_mode))
        self.assertEqual(actual_mode & 0x3fff, SCREEN_W)
        self.assertEqual((actual_mode >> 14) & 0x3fff, SCREEN_H)
        self.assertEqual(((actual_mode >> 29) & 0x1ffffff) / 65536, 60)
        self.assertEqual(actual_mode, SCREEN_MODE)
        self.assertEqual(struct.unpack_from('<4i', data, fixed + 0x30), (0, 0, SCREEN_W, SCREEN_H))
        self.assertEqual(struct.unpack_from('<4i', data, fixed + 0x40), (0, 0, SCREEN_W, SCREEN_H))
        self.assertEqual(struct.unpack_from('<III', data, fixed + 0x50), (0, 1, os.getpid()))
        self.assertEqual(struct.unpack_from('<4fI', data, fixed + 0x68), (1, 1, 1, 1, 1))
        self.assertEqual(struct.unpack_from('<iiII', data, fixed + 0x84), (SCREEN_W, SCREEN_H, 0, 0))
        self.assertEqual(struct.unpack_from('<3d', data, fixed + 0x9c), (1 / 60,) * 3)
        self.assertEqual(struct.unpack_from('<Q', data, fixed + 0xcc)[0], 0)
        # Genuine client: wire +0x310 relative to its relocated base,
        # fixed payload +0x100 -> display +0x1b8 -> mode preferredScale.
        self.assertEqual(struct.unpack_from('<I', data, fixed + 0x100)[0], 1)
        self.assertEqual(struct.unpack_from('<I', data, fixed + 0xf4)[0], 0)
        self.assertEqual(storage[:16], b'Z' * 16)
        self.assertEqual(storage[16 + length:], b'Z' * (len(storage) - 16 - length))

    def test_short_capacities_refuse_without_partial_output(self):
        length = self.encode()[0]
        for capacity in range(length):
            with self.subTest(capacity=capacity):
                got, fixed, storage = self.encode(capacity)
                self.assertEqual((got, fixed), (0, 0))
                self.assertEqual(storage, b'Z' * len(storage))
        self.assertEqual(self.encode(length)[0], length)

    def test_invalid_resource_metadata_refuses_without_output(self):
        cases = [('width', 0), ('height', 0), ('width', 0x4000), ('height', 0x4000),
                 ('scale', 0), ('scale', 2), ('display_id', 0), ('provider_pid', 0),
                 ('provider_pid', 0x80000000), ('modes_address', 0),
                 ('modes_address', self.address + 1), ('modes_allocation_bytes', 7),
                 ('modes_allocation_bytes', mmap.PAGESIZE - 1),
                 ('modes_allocation_bytes', 0x100000000), ('page_size', 0),
                 ('page_size', mmap.PAGESIZE + 1)]
        for field, invalid in cases:
            with self.subTest(field=field, invalid=invalid):
                old = getattr(self.resource, field)
                setattr(self.resource, field, invalid)
                got, fixed, storage = self.encode()
                self.assertEqual((got, fixed), (0, 0))
                self.assertEqual(storage, b'Z' * len(storage))
                setattr(self.resource, field, old)

    def test_string_limits_alignment_and_nul_controls(self):
        for field, value in [('uuid', b'not-a-uuid\0'), ('container_id', b'x' * 64 + b'\0'),
                             ('product_name', b'x' * 256 + b'\0'),
                             ('product_name', b'embedded\0tail\0'),
                             ('product_name', b'unterminated')]:
            with self.subTest(field=field, value=value[:20]):
                old = WireString.from_buffer_copy(getattr(self.resource, field))
                setattr(self.resource, field, string(value))
                got, fixed, storage = self.encode()
                self.assertEqual((got, fixed), (0, 0))
                self.assertEqual(storage, b'Z' * len(storage))
                setattr(self.resource, field, old)
        for count in (1, 2, 3, 4, 5, 255, 256):
            self.resource.product_name = string(b'x' * (count - 1) + b'\0')
            self.assertGreater(self.encode()[0], 0)
        self.resource.container_id = string(b'x' * 63 + b'\0')
        self.assertGreater(self.encode()[0], 0)


if __name__ == '__main__':
    unittest.main()
