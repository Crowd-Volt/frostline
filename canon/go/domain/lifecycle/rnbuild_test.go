package lifecycle

import (
	"io/fs"
	"testing"
	"testing/fstest"
)

func TestBakedJSIsAReleaseBundleWithoutADevClient(t *testing.T) {
	file := &fstest.MapFile{Data: []byte("x")}
	link := &fstest.MapFile{Data: []byte("assets/main.jsbundle"), Mode: fs.ModeSymlink}
	for name, c := range map[string]struct {
		files fstest.MapFS
		want  string
	}{
		"a release build":           {fstest.MapFS{"Info.plist": file, "main.jsbundle": file, "CV": file}, "main.jsbundle"},
		"another bundle name":       {fstest.MapFS{"Info.plist": file, "index.ios.jsbundle": file}, "index.ios.jsbundle"},
		"an Expo dev client":        {fstest.MapFS{"main.jsbundle": file, "EXDevLauncher.bundle/x.png": file}, ""},
		"a dev menu framework":      {fstest.MapFS{"main.jsbundle": file, "Frameworks/EXDevMenu.framework/EXDevMenu": file}, ""},
		"a debug build, no JS":      {fstest.MapFS{"Info.plist": file, "CV": file}, ""},
		"a jsbundle in a folder":    {fstest.MapFS{"assets/main.jsbundle": file}, ""},
		"a native app":              {fstest.MapFS{"Info.plist": file, "Wikipedia": file}, ""},
		"an EAS update build":       {fstest.MapFS{"main.jsbundle": file, "EXUpdates.bundle/app.manifest": file}, "main.jsbundle"},
		"a linked bundle":           {fstest.MapFS{"main.jsbundle": link, "assets/main.jsbundle": file}, "main.jsbundle"},
		"a tar made on a Mac":       {fstest.MapFS{"._main.jsbundle": file, "main.jsbundle": file, "._Info.plist": file}, "main.jsbundle"},
		"a launcher in a framework": {fstest.MapFS{"main.jsbundle": file, "Frameworks/EXDevLauncher.framework/EXDevLauncher.bundle/x": file}, ""},
	} {
		if got := BakedJS(c.files); got != c.want {
			t.Errorf("%s: %q, want %q", name, got, c.want)
		}
	}
}
