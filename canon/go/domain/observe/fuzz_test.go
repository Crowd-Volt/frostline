package observe

import (
	"encoding/base64"
	"slices"
	"strings"
	"testing"
)

// FuzzURLSchemes feeds the Info.plist reader arbitrary documents, which a guest app writes (ruling 38: the one guest
// parse left in the core, bounded). It never panics, and its answer is a sorted list of unique, valid, lower-case
// schemes, never nil.
func FuzzURLSchemes(f *testing.F) {
	for _, text := range []string{fixtureBinary, fixtureXML} {
		doc, err := base64.StdEncoding.DecodeString(text)
		if err != nil {
			f.Fatal(err)
		}
		f.Add(doc)
	}
	f.Add(selfReferencingPlist(8))
	f.Add(schemePlist("myapp", sharedRefs(3), 0))
	f.Add(schemePlist("myapp", aliasRefs(3), 2))
	f.Add([]byte("<plist><dict><key>CFBundleURLTypes</key><array/></dict></plist>"))
	f.Fuzz(func(t *testing.T, doc []byte) {
		got := URLSchemes(doc)
		if got == nil || !slices.IsSorted(got) || len(slices.Compact(slices.Clone(got))) != len(got) {
			t.Fatalf("answer %q", got)
		}
		for _, s := range got {
			if !validScheme(s) || s != strings.ToLower(s) {
				t.Fatalf("scheme %q", s)
			}
		}
	})
}
