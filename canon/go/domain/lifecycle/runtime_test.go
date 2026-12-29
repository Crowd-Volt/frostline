package lifecycle

import (
	"slices"
	"testing"
)

func TestPickRuntimeMatchesExactlyOne(t *testing.T) {
	t.Parallel()
	rts := []Runtime{
		{Key: "ios-26.5-23F77", SetupKey: "ios-26.5-23F77-arm64", Version: "26.5", Build: "23F77", Default: true},
		{Key: "ios-27.2-24B8117", SetupKey: "ios-27.2-24B8117-arm64", Version: "27.2", Build: "24B8117"},
	}
	for want, key := range map[string]string{"27.2": "ios-27.2-24B8117", "24B8117": "ios-27.2-24B8117", "ios-26.5-23F77-arm64": "ios-26.5-23F77",
		"ios-26.5-23F77": "ios-26.5-23F77", "ios-27.2": "ios-27.2-24B8117"} {
		if r, ok := PickRuntime(rts, want); !ok || r.Key != key {
			t.Fatalf("%q: %+v %v", want, r, ok)
		}
	}
	for _, want := range []string{"", "27", "27.2.0", "26.4", "ios-27", "ios-26.4", "ios-27.2-"} { // no nearest, newest or prefix match
		if r, ok := PickRuntime(rts, want); ok {
			t.Fatalf("%q picked %+v", want, r)
		}
	}
}

func TestVersionBelowComparesNumbers(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		a, b  string
		below bool
	}{
		{"26.5", "27.0", true}, {"27.2", "26.10", false}, {"26.10", "26.9", false}, {"26.9", "26.10", true},
		{"27", "27.0", false}, {"27.0", "27.0.1", true}, {"27.2", "27.2", false}, {"x", "27", false}, {"27", "", false},
	} {
		if got := VersionBelow(tc.a, tc.b); got != tc.below {
			t.Fatalf("%s below %s: %v", tc.a, tc.b, got)
		}
	}
}

// A printed `up` of a phone that runs another iOS names it, by the version a person types.
func TestTheIOSOfAVariantAsAFlagOfUp(t *testing.T) {
	t.Parallel()
	for variant, key := range map[string]string{
		"": "", "device": "", "scale.3+lean": "", "runtime.": "", "xruntime.ios-27.2-24B8117-arm64": "",
		"runtime.ios-27.2-24B8117-arm64":               "27.2",
		"services+runtime.ios-27.3-24C64-arm64+tz.UTC": "27.3",
		"runtime.other": "other",
	} {
		var want []string
		if key != "" {
			want = []string{"--runtime", key}
		}
		if got := RuntimeWords(variant); !slices.Equal(got, want) {
			t.Errorf("%q: %q, want %q", variant, got, want)
		}
	}
}
