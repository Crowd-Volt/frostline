package runverbs

import (
	"testing"

	"frostline/codemode/runjson"
)

// F4 (test_install_versioned_kits): an update's lab validation is an admin's step, so a script never reads it as a hint; an
// ordinary next passes.
func TestLabValidationStaysOutOfCodeModeHints(t *testing.T) {
	if _, kept := Project(runjson.Object{"next": "frostline update --rollback --lab-validation"})["next"]; kept {
		t.Fatal("a --lab-validation hint reached the script")
	}
	if got := Project(runjson.Object{"next": "frostline status"})["next"]; got != "frostline status" {
		t.Fatalf("next %v", got)
	}
}
