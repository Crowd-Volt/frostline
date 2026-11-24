package main

import (
	"path/filepath"
	"testing"
)

func TestGeneratedCatalog(t *testing.T) {
	input := "../../../stack/tools/verbs"
	checkedIn := "../../schema/catalog_gen.go"
	if err := run(input, checkedIn, true); err != nil {
		t.Fatal(err)
	}
	output := filepath.Join(t.TempDir(), "catalog_gen.go")
	if err := run(input, output, false); err != nil {
		t.Fatal(err)
	}
	if err := run(input, output, true); err != nil {
		t.Fatal(err)
	}
}
