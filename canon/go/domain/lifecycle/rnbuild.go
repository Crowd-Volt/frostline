package lifecycle

import (
	"io/fs"
	"strings"
)

// devClientMarks are what a React Native or Expo build that loads its JS from Metro carries in its bundle: the Expo dev launcher's
// and dev menu's resource bundles or frameworks (expo-dev-client).
var devClientMarks = []string{"EXDevLauncher.bundle", "EXDevMenu.bundle", "Frameworks/EXDevLauncher.framework", "Frameworks/EXDevMenu.framework"} //nolint:gochecknoglobals // a fixed list

// BakedJS is the name of the JS bundle the .app tree fsys carries at its top (a *.jsbundle, as a React Native or Expo release
// build bakes it; a file or a link the store kept inside the app) when it has no dev client: every JS change of such an app needs
// a new build and a new add, where a Debug or expo-dev-client build and `rn up` reload it from Metro. "" for any other app, or
// when the tree cannot be read.
func BakedJS(fsys fs.FS) string {
	entries, err := fs.ReadDir(fsys, ".")
	if err != nil {
		return ""
	}
	bundle := ""
	for _, e := range entries {
		// "._main.jsbundle" is macOS tar's AppleDouble metadata for main.jsbundle, not a bundle.
		if bundle == "" && strings.HasSuffix(e.Name(), ".jsbundle") && !strings.HasPrefix(e.Name(), "._") &&
			(e.Type().IsRegular() || e.Type()&fs.ModeSymlink != 0) {
			bundle = e.Name()
		}
	}
	if bundle == "" {
		return ""
	}
	for _, mark := range devClientMarks {
		if _, statErr := fs.Stat(fsys, mark); statErr == nil {
			return ""
		}
	}
	return bundle
}

// RNLoopHint is the one line that points an add of a BakedJS build at the JS edit loop: add a dev build once (add, the exact
// command), then run rn up where Metro runs (next).
func RNLoopHint(bundle, add, next string) string {
	return "Tip: this build has its JS baked in (" + bundle + "), so each JS change means a new build and add. For a live JS loop, " +
		"add a Debug simulator (or expo-dev-client) build once:  " + add + "   then, on the machine running Metro:  " + next
}
