package logs

import (
	"strings"
	"testing"
)

// A frame of a Metro bundle keeps the bundle's name: its options are longer than what a line keeps of a file, so the name was cut away.
func TestAFramesFileKeepsItsName(t *testing.T) {
	options := "//&platform=ios&dev=true&lazy=true&minify=false&inlineSourceMap=false&modulesOnly=false&runModule=true&excludeSource=true&app=host.exp.Exponent"
	long := strings.Repeat("/dir", 50) + "/index.ts.bundle"
	for raw, want := range map[string]string{
		"http://127.150.2.3:8081/index.ts.bundle" + options:     "http://127.150.2.3:8081/index.ts.bundle",
		"/a/node_modules/expo-router/entry.bundle?platform=ios": "/a/node_modules/expo-router/entry.bundle",
		"src/SignIn.tsx":      "src/SignIn.tsx",
		"/p" + long + options: long[len(long)-fileTail:],
	} {
		if got := fileName([]byte(`"`+raw+`"`), nil); got != want {
			t.Errorf("%s: %q, want %q", raw, got, want)
		}
	}
}
