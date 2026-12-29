//go:build linux

package reviewflow

import (
	"slices"
	"strings"
	"testing"

	"frostline/schema"
)

// A review's phones start with the switches its caller typed, those of the core included; the caller's other variables stay out.
func TestAJobIsGivenEverySwitchThatFrostlineTakes(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	environ, want := []string{"AWS_PROFILE=work", "HOME=/h"}, []string{"HOME"}
	for _, name := range cat.EnvKeep {
		if strings.HasPrefix(name, "FROSTLINE_") || strings.HasPrefix(name, "DARLING") {
			name = strings.TrimSuffix(name, "*")
			environ, want = append(environ, name+"=0"), append(want, name)
		}
	}
	if !slices.Contains(want, "DARLING_NETPATH") {
		t.Fatalf("the list of kept names has no switch of the core: %v", want)
	}
	if got := passed(environ); !slices.Equal(got, want) {
		t.Errorf("a job is given %v, want %v", got, want)
	}
}
