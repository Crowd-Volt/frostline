"""DESIGN v2 kernel floor: the headless listener needs PIDFD_GET_INFO (Linux 6.13). `frostline doctor` and the installer
name a kernel without it, with the package that fixes it, and only warn: launches and the other verbs do not need it."""

import errno
import os
import re
import sys
import unittest
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import frostline_hostcheck as HC  # noqa: E402
import frostline_tree as tree  # noqa: E402

INSTALL = HERE.parent / "kit" / "install.sh"


Ioctl = Callable[[int, int, bytearray, bool], None]


def refusing(code: int) -> Ioctl:
    def ioctl(fd: int, request: int, buf: bytearray, mutate: bool) -> None:
        raise OSError(code, os.strerror(code))

    return ioctl


class PidfdInfoCheck(unittest.TestCase):
    def test_a_kernel_without_it_warns_with_the_flavour_package(self) -> None:
        for code in (errno.ENOTTY, errno.EINVAL, errno.EOPNOTSUPP):
            with self.subTest(code=code):
                got = HC.pidfd_info_check("6.12.0-1010-azure", ioctl=refusing(code))
                self.assertEqual(got["status"], "warn")
                self.assertIn(
                    "6.12.0-1010-azure has no PIDFD_GET_INFO ioctl", got["saw"]
                )
                self.assertIn("`device spawn` refuse", got["saw"])
                self.assertTrue(
                    got["fix"].startswith(
                        "sudo apt-get install -y linux-azure && sudo reboot"
                    ),
                    got["fix"],
                )

    def test_other_errors_warn_and_name_doctor(self) -> None:
        got = HC.pidfd_info_check("7.0.0", ioctl=refusing(errno.EPERM))
        self.assertEqual(got["status"], "warn")
        self.assertIn("frostline doctor", got["fix"])

    def test_the_query_is_the_listeners(self) -> None:
        seen: dict[str, int] = {}

        def ioctl(fd: int, request: int, buf: bytearray, mutate: bool) -> None:
            seen.update(
                request=request, size=len(buf), mask=int.from_bytes(buf[:8], "little")
            )

        self.assertEqual(
            HC.pidfd_info_check("7.0.0-1020-azure", ioctl=ioctl)["status"], "ok"
        )
        self.assertEqual(seen["request"], tree.PIDFD_GET_INFO)
        self.assertEqual(
            seen["request"], (3 << 30) | (64 << 16) | (0xFF << 8) | 11
        )  # _IOWR(0xFF, 11, 64 bytes)
        self.assertEqual(seen["size"], tree.PIDFD_INFO.size)
        self.assertEqual(
            seen["mask"],
            tree.PIDFD_INFO_CREDS | tree.PIDFD_INFO_CGROUPID,
        )

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux pidfd")
    def test_this_kernel(self) -> None:
        got = HC.pidfd_info_check()
        found = re.match(r"(\d+)\.(\d+)", os.uname().release)
        assert found is not None
        major, minor = (int(x) for x in found.groups())
        if (major, minor) >= (6, 13):
            self.assertEqual(got["status"], "ok", got)
        else:
            self.assertIn(got["status"], ("ok", "warn"), got)  # a backport answers

    def test_installer_probes_the_same_ioctl_and_only_warns(self) -> None:
        text = INSTALL.read_text()
        self.assertIn("0xC040FF0B", text)
        self.assertIn('struct.pack("=QQ12I",6,0,*[0]*12)', text)
        self.assertRegex(text, r'missing\) warn "kernel PIDFD_GET_INFO"')
        self.assertNotRegex(text, r'bad "kernel PIDFD_GET_INFO"')


if __name__ == "__main__":
    unittest.main()
