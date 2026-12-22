"""What DisplayHost moves out of the frames folder when it replaces the app alone (display.c app_only_archive): the old app's text
channel, its evidence, its ui-ready file and its Metal record. A file left there is read as the new app's. The function is
compiled as it stands, with a temporary folder in place of /frames."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / "display.c").read_text()
CC = shutil.which("cc") or shutil.which("clang")
OLD_APPS = (
    "frostline-text-cmd-3.txt",
    "frostline-text-result-3.json",
    "frostline-ui-ready",
    "frostline-uis-counts.json",
    "render-pending",
    "uis-independent-audit.msg",
    "uis-initialization-0.json",
)
DEVICES = (
    "animation-pending",
    "appearance",
    "app-only.taken",
    "bluetooth-radio",
    "device-orientation",
    "display.rgba",
    "frostline-input-plan-4.bin",
    "frostline-plan-result-4.json",
    "frostline-system-alert.json",
    "location-status",
    "privacy-status",
    "scene-foreground",
    "scene-regions",
)


@unittest.skipUnless(CC, "needs a C compiler")
class AppOnlyArchive(unittest.TestCase):
    def test_the_old_apps_files_go_and_the_devices_stay(self) -> None:
        body = re.search(
            r"^static void app_only_archive\(unsigned cycle\) \{\n.*?^\}\n",
            SOURCE,
            re.M | re.S,
        ).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            frames = Path(tmp) / "frames"
            frames.mkdir()
            for name in OLD_APPS + DEVICES:
                (frames / name).write_text(name)
            self.assertIn('"/frames', body)
            program = Path(tmp) / "archive.c"
            program.write_text(
                "#include <dirent.h>\n#include <errno.h>\n#include <stdio.h>\n#include <string.h>\n#include <sys/stat.h>\n"
                + body.replace('"/frames', '"frames')
                + "int main(void) { app_only_archive(2); return 0; }\n"
            )
            subprocess.run(
                [CC, "-Wall", "-o", str(program.with_suffix("")), str(program)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [str(program.with_suffix(""))], check=True, capture_output=True, cwd=tmp
            )
            self.assertEqual(
                sorted(p.name for p in (frames / "app-only.2").iterdir()),
                sorted(OLD_APPS),
            )
            self.assertEqual(
                sorted(p.name for p in frames.iterdir() if p.is_file()), sorted(DEVICES)
            )


if __name__ == "__main__":
    unittest.main()
