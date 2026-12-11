"""SEC-2514 MED-1: the scrubber's PEM private-key shape is linear.

The old shape let its marker words (`[A-Z0-9 _-]+`) match the marker text itself, so a run of `-----BEGIN PRIVATE KEY-----`
with no END backtracked cubically: 8 KiB took 0.8 s, 64 KiB about 7 minutes, and a flow failure scrubs three 64 KiB app
logs. Real keys, the legacy encrypted PKCS#1 form with its Proc-Type / DEK-Info headers among them, are still matched."""

import base64
import random
import re
import subprocess
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_scrub as FR  # noqa: E402

BODY = b"\n".join(base64.b64encode(bytes(range(i, i + 48))) for i in range(0, 200, 8))
TIMED = """
import sys, time
sys.path.insert(0, sys.argv[1])
import frostline_scrub as FR
for unit in (b"-----BEGIN PRIVATE KEY-----", b"-----BEGIN RSA PRIVATE KEY-----", b"-----BEGIN PRIVATE KEY-----\\n" + b"A" * 64 + b"-x",
             b"-----END PRIVATE KEY-----", b"-----BEGIN PRIVATE KEY----------END A", b"-----BEGIN PRIVATE KEY-----PRIVATE KEY-----"):
    data = unit * (65536 // len(unit))
    t = time.monotonic()
    FR.scrub_bytes(data, redact_ip_email=False)
    print(round(time.monotonic() - t, 3))
"""

# SEC-2527: memory, not only time. The fits of each marker cost 95 bytes a byte of input (16 MiB took 1.5 GB)
MEASURED = """
import resource, sys
sys.path.insert(0, sys.argv[1])
import frostline_scrub as FR
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
for data in (
    b"x -----BEGIN PRIVATE KEY----- " + b"-----ENDPRIVATE KEY-----" * ((4 << 20) // 24),  # SEC-2527 F1: a run of markers
    b"-----BEGIN PRIVATE KEY-----\\n" + b"A" * (4 << 20),  # SEC-2527-r2 N1: a long body (a lazy one kept a frame a byte)
):
    FR.scrub_bytes(data, redact_ip_email=False)
print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before)
"""
# The shapes before, frozen here so the floor is checked against something pem_keys does not share: the one before SEC-2514
# (cubic, so only short lines), main's linear one, and Go's run of the old one over what the linear one left (wideKey)
OLD_SHAPE = re.compile(
    rb"-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY-----.*?-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY-----",
    re.DOTALL,
)
LINEAR_SHAPE = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----(?:[^-]|-(?!----))*?-----END (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----"
)
PIECES = [
    b"-----BEGIN PRIVATE KEY-----",
    b"-----END PRIVATE KEY-----",
    b"-----BEGIN RSA PRIVATE KEY-----",
    b"-----END RSA PRIVATE KEY-----",
    b"-----END PGP PRIVATE KEY BLOCK-----",
    b"-----BEGINRSA PRIVATE KEY-----",
    b"-----END_X PRIVATE KEY-----",
    b"-----ENDPRIVATE KEY-----",
    b"-----BEGIN ----PRIVATE KEY-----",
    b"-----BEGIN A-----",
    b"PRIVATE KEY-----",
    b"-----",
    b"--",
    b"-",
    b"\n",
    b" ",
    b"A",
    b"X" * 40,
    b"sec",
    b"MIIBsec9",
]


def shows(got: bytes, want: bytes) -> bool:
    """redacttest.Shows: every piece got shows between its markers stands in what want shows, in order, at want's own ends."""
    if got == want:
        return True
    shown, pieces, at = want.replace(b"<redacted>", b"\0"), got.split(b"<redacted>"), 0
    for i, piece in enumerate(pieces):
        if not piece:
            continue
        if i == 0:
            if not shown.startswith(piece):
                return False
            at = len(piece)
        elif i == len(pieces) - 1:
            return len(shown) - len(piece) >= at and shown.endswith(piece)
        elif (j := shown.find(piece, at)) < 0:
            return False
        else:
            at = j + len(piece)
    return True


def key(kind: str, headers: bytes = b"", body: bytes = BODY) -> bytes:
    k = kind.encode() + b" " if kind else b""
    return (
        b"-----BEGIN "
        + k
        + b"PRIVATE KEY-----\n"
        + headers
        + body
        + b"\n-----END "
        + k
        + b"PRIVATE KEY-----"
    )


class PemShape(unittest.TestCase):
    def test_64_kib_of_markers_scrubs_in_well_under_a_second(self) -> None:
        run = subprocess.run(
            [sys.executable, "-I", "-c", TIMED, str(TOOLS)],
            capture_output=True,
            text=True,
            timeout=30,  # the cubic shape took minutes: fail, do not hang the suite
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        for seconds in run.stdout.split():
            self.assertLess(float(seconds), 0.5)

    def test_4_mib_of_markers_takes_a_few_integers_a_marker(self) -> None:
        run = subprocess.run(
            [sys.executable, "-I", "-c", MEASURED, str(TOOLS)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertLess(
            int(run.stdout), 64 << 10, "max RSS grew by this many KiB"
        )  # 380 MB before

    def test_never_shows_what_a_shape_before_hid(self) -> None:
        rng = random.Random(2527)
        for _ in range(3000):
            line = b"".join(rng.choice(PIECES) for _ in range(rng.randint(1, 10)))
            got = FR.pem_keys(line)
            linear = LINEAR_SHAPE.sub(b"<redacted>", line)
            for name, before in (
                ("before SEC-2514", OLD_SHAPE.sub(b"<redacted>", line)),
                ("main", linear),
                ("main Go", OLD_SHAPE.sub(b"<redacted>", linear)),
            ):
                self.assertTrue(
                    shows(got, before),
                    f"{name}: {line!r} -> {got!r}, before {before!r}",
                )

    def test_a_key_inside_a_key_and_a_long_marker_still_go(self) -> None:
        # SEC-2527 F3 (main Go hid the outer key's tail) and F2 (words over 1000 characters, which pre-SEC-2514 hid)
        for line in (
            b"-----BEGIN PRIVATE KEY-----\nAAAA\n-----BEGIN PRIVATE KEY-----\nBBBB\n-----END PRIVATE KEY-----\nSECRETzz9\n-----END PRIVATE KEY-----",
            b"-----BEGIN "
            + b"X" * 996
            + b"----- RSA PRIVATE KEY-----\nMIIBSECRETzz9\n-----END RSA PRIVATE KEY-----",
        ):
            with self.subTest(line[:40]):
                self.assertEqual(
                    FR.scrub_bytes(line, redact_ip_email=False), b"<redacted>"
                )

    def test_a_key_that_runs_over_a_cookie_name_still_hides_the_value(self) -> None:
        # SEC-2527-r2 N2: the old shape after main pairs the outer BEGIN with the END on the cookie's line, so the key's span takes the
        # name "Cookie:" and the cookie slot would never see the value. Pre-SEC-2514 Python, main Python and main Go all hid it.
        line = b"-----BEGIN PRIVATE KEY-----\nAAAA\n-----BEGIN PRIVATE KEY-----\nBBBB\n-----END PRIVATE KEY-----\nCookie: x -----END PRIVATE KEY----- sid=SECRETzz9"
        got = FR.scrub_bytes(line, redact_ip_email=False)
        self.assertNotIn(b"SECRET", got)
        self.assertEqual(
            got, b"<redacted>\n<redacted>"
        )  # what Python before SEC-2514 gave
        # and a key span that a <redacted> turns into one line with the cookie's: the cookie slot after the key read to its end
        joined = b"Set-Cookie: sid=1234; Path=/',-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END RSA PRIVATE KEY-----' sid=SECRETzz9"
        self.assertEqual(
            FR.scrub_bytes(joined, redact_ip_email=False), b"Set-<redacted>"
        )

    def test_a_cookie_window_that_ends_in_a_url_hides_the_rest_of_its_line(
        self,
    ) -> None:
        # SEC-2527-r3 N5: one order's 4096-byte cookie window ends inside user:password, so the URL slot after misses the password
        # the other order's URL slot hid. Each line here shows a value Python before SEC-2514 or main Python hid.
        for pad in (22, 23, 26, 27, 30):
            with self.subTest(pad=pad):
                line = (
                    b"-----BEGIN X_Y PRIVATE KEY-----\nAAAA\nCookie: x -----END PRIVATE KEY-----"
                    + b"a" * (4096 - pad)
                    + b"://user:SECRETzz9@host/"
                )
                self.assertNotIn(b"SECRET", FR.scrub_bytes(line, redact_ip_email=False))
        main_hid = (
            b"Cookie:hw\t-----BEGINPRIVATE KEY----------ENDPRIVATE KEY-----\x00-----ENDDSA PRcookie2:"
            + b"a" * 4051
            + b"://ukkkk:Zq92139k1Wx@"
        )
        self.assertNotIn(
            b"Zq92139k1Wx", FR.scrub_bytes(main_hid, redact_ip_email=False)
        )

    def test_the_cookie_spans_of_the_order_before_sec_2514_join_the_union(self) -> None:
        # SEC-2527-r3 N8: in the old shape's order the key takes "Cookie:" ... END and the cookie slot reads on past the \r; main
        # Python shows the rest. Dropping that order's cookie spans shows ZQ92368K1WX.
        line = b"Cookie:-----BEGINPRIVATE KEY-----\r-----ENDPRIVATE KEY-----ZQ92368K1WX"
        self.assertEqual(FR.scrub_bytes(line, redact_ip_email=False), b"<redacted>")

    def test_real_keys_are_still_scrubbed(self) -> None:
        legacy = b"Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0123456789ABCDEF0123456789ABCDEF\n\n"
        long_body = b"\n".join([BODY] * 12)  # a 16384-bit RSA key is about 13 KB
        for name, pem in {
            "pkcs8": key(""),
            "rsa": key("RSA"),
            "ec": key("EC"),
            "openssh": key("OPENSSH"),
            "encrypted pkcs8": key("ENCRYPTED"),
            "legacy encrypted rsa": key("RSA", legacy),
            "long rsa": key("RSA", body=long_body),
        }.items():
            with self.subTest(name):
                out = FR.scrub_bytes(b"log: " + pem + b" tail", redact_ip_email=False)
                self.assertNotIn(BODY[:40], out)
                self.assertNotIn(b"DEK-Info", out)
                self.assertTrue(out.startswith(b"log: ") and out.endswith(b" tail"))

    def test_what_the_shape_before_sec_2514_hid_still_goes(self) -> None:
        # #2523 follow-up: the linear shape stopped at any "-----", so these showed the secret again
        secret, k = b"Zq9SECRETx7Kp2Lm4Nw", b"-----BEGIN PRIVATE KEY-----\n"
        for name, line in {
            "a stray marker in the body": b"-----BEGIN RSA PRIVATE KEY-----\nAA-----\n"
            + secret
            + b"\n-----END RSA PRIVATE KEY-----",
            "a PGP END line in the body": k
            + b"AAAA\n-----END PGP PRIVATE KEY BLOCK-----\n"
            + secret
            + b"\n-----END PRIVATE KEY-----",
            "a BEGIN with no END before the next key": k
            + secret
            + b"\n"
            + k
            + b"MIIB\n-----END PRIVATE KEY-----",
            "words the old shape read": b"-----BEGINRSA PRIVATE KEY-----"
            + secret
            + b"-----END_X PRIVATE KEY-----",
            "old words over a marker": b"-----BEGIN A PRIVATE KEY----------END B PRIVATE KEY-----"
            + secret
            + b"-----END PRIVATE KEY-----",
            "two keys on one line": k
            + b"MIIB\n-----END PRIVATE KEY----- -----BEGIN RSA PRIVATE KEY-----\n"
            + secret
            + b"\n-----END RSA PRIVATE KEY-----",
        }.items():
            with self.subTest(name):
                self.assertNotIn(
                    secret,
                    FR.scrub_bytes(b"log: " + line + b" tail", redact_ip_email=False),
                )

    def test_a_key_ends_at_its_own_end_line(self) -> None:
        out = FR.scrub_bytes(
            b"a " + key("") + b" b " + key("RSA") + b" c", redact_ip_email=False
        )
        self.assertEqual(out, b"a <redacted> b <redacted> c")


if __name__ == "__main__":
    unittest.main()
