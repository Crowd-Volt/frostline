package codemode

import (
	"os"
	"strings"
	"testing"
)

// docs/reference/agent-api.md is generated from the catalog: a call added, renamed or removed fails this test until the page
// is rewritten (go test ./codemode -run ReferenceFile -update, in canon/go).
func TestReferenceFileIsCurrent(t *testing.T) {
	const file = "../../../" + ReferenceFile
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	got := surface.Reference()
	if *updateCheckTypes {
		if writeErr := os.WriteFile(file, []byte(got), 0o644); writeErr != nil { //nolint:gosec // a source file
			t.Fatal(writeErr)
		}
	}
	want, err := os.ReadFile(file)
	if err != nil {
		t.Fatal(err)
	}
	if got != string(want) {
		t.Fatalf("Reference() differs from %s (go test ./codemode -run ReferenceFile -update):\n%s", ReferenceFile, firstDifference(got, string(want)))
	}
	for _, e := range surface.Entries() {
		if !strings.Contains(got, "### `"+e.Path+"`") {
			t.Errorf("%s has no heading in %s", e.Path, ReferenceFile)
		}
	}
}
