#!/usr/bin/env python3
"""Makes ../patches/0005-system-colours.patch, the table of iOS' system colours for the catalog compiler.

A catalog can say "labelColor" in the place of numbers. Its compiled form holds the name and, for each look, the numbers and the colour space. SystemColors.swift asks UIKit for them.
The compiler refuses a name that is not in the table: it does not make up a colour. For another iOS, with a phone of it up:

  flb build assets/colors                                    # the app; the last line says where it lies
  frostline up .../colors.app
  frostline logs --app-stdout --tail 400 | python3 assets/colors/system_colors.py

What changed in the patch is what Apple changed. The app's page shows the same lines."""
import re
import sys
from pathlib import Path

PATCH = Path(__file__).resolve().parents[1] / 'patches/0005-system-colours.patch'
# As a compiled catalog numbers them. Catalogs from Xcode 26.6 have these for the names that were compared.
SPACES = {'kCGColorSpaceSRGB': 0x101, 'kCGColorSpaceGenericGrayGamma2_2': 0x102, 'kCGColorSpaceExtendedSRGB': 0x104, 'kCGColorSpaceExtendedGray': 0x106}
# The first has the colour of the app and not of the system. The others are plain colours, which a catalog holds as numbers.
NOT_OF_THE_SYSTEM = {'tintColor', 'blackColor', 'blueColor', 'brownColor', 'clearColor', 'cyanColor', 'darkGrayColor', 'grayColor', 'greenColor', 'lightGrayColor', 'magentaColor', 'orangeColor',
                     'purpleColor', 'redColor', 'whiteColor', 'yellowColor'}
SAID = re.compile(r'COLOR (\w+) ([0-3]) (\w+)((?: -?[\d.e-]+)+)')
HEAD = '''accord: the system colours of iOS.

Made by assets/colors/system_colors.py out of what UIKit said on iOS %s. Not by hand.

diff --git a/src/ios_system_colors.rs b/src/ios_system_colors.rs
new file mode 100644
--- /dev/null
+++ b/src/ios_system_colors.rs
@@ -0,0 +1,%d @@
'''
CODE = '''//! What UIKit on iOS %s gives an app that asks for each system colour, for the looks of a catalog: any, dark, any with high contrast, dark with high contrast.
//! A look is the number of its colour space and its components, with three decimals as Xcode writes them.

type Look = (u32, &'static [f32]);

/// The colour that a catalog calls NAME, for one of the four looks
pub fn find(name: &str, look: usize) -> Option<(u32, Vec<f64>)> {
    let (_, looks) = SYSTEM_COLORS.iter().find(|(one, _)| *one == name)?;
    let (space, components) = looks[look];
    Some((space, components.iter().map(|one| f64::from(*one)).collect()))
}

static SYSTEM_COLORS: &[(&str, [Look; 4])] = &[
%s];
'''


def measured(said):
    """(the iOS, {name: its four looks}) out of all that the app printed, as lines or in the JSON of `frostline logs`. Ends the program when a colour is not whole."""
    version, colors = re.search(r'COLOR iOS ([\d.]+)', said), {}
    for one in SAID.finditer(said):
        if one[1] not in NOT_OF_THE_SYSTEM:
            colors.setdefault(one[1], {})[int(one[2])] = SPACES[one[3]], [round(float(part), 3) for part in one[4].split()]
    lacking = sorted(name for name, looks in colors.items() if len(looks) != 4)
    if not version or not colors or lacking:
        sys.exit('this is not all that the app says: %s' % (', '.join(lacking) or 'no iOS or no colour in it'))
    return version[1], colors


def patch(version, colors):
    """The patch that adds the table"""
    rows = ''.join('    ("%s", [\n%s    ]),\n' % (name, ''.join('        (0x%x, &%s),\n' % (space, parts) for _, (space, parts) in sorted(looks.items()))) for name, looks in sorted(colors.items()))
    code = CODE % (version, rows)
    return HEAD % (version, code.count('\n')) + ''.join('+' + line for line in code.splitlines(True))


if __name__ == '__main__':
    PATCH.write_text(patch(*measured(sys.stdin.read())))
    print('%s: %d colours' % (PATCH.name, PATCH.read_text().count('+    ("')))
