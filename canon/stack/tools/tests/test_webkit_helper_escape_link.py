"""A WebKit helper (WebContent, Networking, GPU) is started by the bridge with `mldr <host path>`, whose open() is a raw Linux open.
In a resource view the builder could not hard link (the layer and the view are different mounts of the shared store: a one-person
box, tenancy P2) the helper's executable is a link whose text is Darling's form of a host path, `/Volumes/SystemRoot/<host path>`,
which only the Darwin side follows: every web launch of the personal canary box died with `Cannot open <view path>: No such file or
directory` and Safari's abort (canary 12-01 r16, check 5 `open-url`, rc 8). The bridge reads such a link the way the Darwin side
does before it hands the path to mldr. The C below is the same loop, run on a real link; the source test holds the bridge to it."""

import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

BRIDGE = (
    Path(__file__).resolve().parents[4] / "runtime/linux-webkit-bridge/webkit_bridge.m"
)


class WebkitHelperEscapeLinkTest(unittest.TestCase):
    def test_the_bridge_resolves_the_escape_link_before_it_opens_and_hands_over_the_path(
        self,
    ) -> None:
        text = BRIDGE.read_text()
        func = text[
            text.index("static NSString *wkb_host_target(") : text.index(
                "static void wkb_launch("
            )
        ]
        self.assertIn("READLINKAT", func)
        self.assertIn('hasPrefix:@"/Volumes/SystemRoot/"', func)
        self.assertIn(
            "substringFromIndex:19", func
        )  # len("/Volumes/SystemRoot") keeps the slash of the host path
        launch = text[text.index("static void wkb_launch(") :]
        resolve, canonical = (
            launch.index("host = wkb_host_target(host);"),
            launch.index("O_PATH"),
        )
        self.assertLess(
            resolve, canonical, "the canonical path is read from the resolved file"
        )
        self.assertLess(
            canonical,
            launch.index(
                "char *argv[] = { wkb_mldr, (char *)host.fileSystemRepresentation"
            ),
        )

    def test_the_loop_follows_an_escape_link_and_leaves_a_plain_file_and_any_other_link_alone(
        self,
    ) -> None:
        text = BRIDGE.read_text()
        func = text[
            text.index("static NSString *wkb_host_target(") : text.index(
                "static void wkb_launch("
            )
        ]
        found = re.search(r"for \(int hop.*?\n    \}\n", func, re.S)
        assert found is not None
        body = found.group(0)
        self.assertIn('hasPrefix:@"/Volumes/SystemRoot/"', body)
        self.assertIn(
            "else break;", body
        )  # any other link text is the kernel's to follow
        self.assertIn("hop < 8", body)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t.c"
            real = Path(tmp) / "real"
            real.write_text("x")
            (Path(tmp) / "escape").symlink_to("/Volumes/SystemRoot" + str(real))
            (Path(tmp) / "relative").symlink_to("real")
            src.write_text(
                textwrap.dedent(r"""
                #include <limits.h>
                #include <stdio.h>
                #include <string.h>
                #include <unistd.h>
                static const char *target(const char *in, char *out) {
                    strcpy(out, in);
                    for (int hop = 0; hop < 8; hop++) {
                        char text[PATH_MAX];
                        long n = readlink(out, text, sizeof(text) - 1);
                        if (n <= 0 || n >= (long)sizeof(text) - 1) break;
                        text[n] = 0;
                        if (!strncmp(text, "/Volumes/SystemRoot/", 20)) strcpy(out, text + 19);
                        else break;
                    }
                    return out;
                }
                int main(int argc, char **argv) { char o[PATH_MAX]; for (int i = 1; i < argc; i++) puts(target(argv[i], o)); return 0; }
            """)
            )
            exe = Path(tmp) / "t"
            subprocess.run(["cc", "-o", str(exe), str(src)], check=True)
            out = subprocess.run(
                [str(exe), f"{tmp}/escape", f"{tmp}/real", f"{tmp}/relative"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.split()
        self.assertEqual(out, [str(real), str(real), f"{tmp}/relative"])


if __name__ == "__main__":
    unittest.main()
