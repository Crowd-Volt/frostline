package lifecycle

import (
	"slices"
	"testing"
)

func TestPickRuntimeMatchesExactlyOne(t *testing.T) {
	t.Parallel()
	folding := "ios-27.2-duo-" + "24B91016s"
	rts := []Runtime{
		{Key: "ios-26.5-23F77", SetupKey: "ios-26.5-23F77-arm64", Version: "26.5", Build: "23F77", Default: true},
		{Key: "ios-27.2-24B8117", SetupKey: "ios-27.2-24B8117-arm64", Version: "27.2", Build: "24B8117"},
		{Key: folding, SetupKey: folding + "-arm64", Version: "27.2", Build: "24B91016s"},
	}
	slices.Reverse(rts) // whatever stands first, 27.2 is the ordinary one
	for want, key := range map[string]string{"27.2": "ios-27.2-24B8117", "24B8117": "ios-27.2-24B8117", "ios-26.5-23F77-arm64": "ios-26.5-23F77",
		"ios-26.5-23F77": "ios-26.5-23F77", "ios-27.2": "ios-27.2-24B8117", "27.2-duo": "ios-27.2-duo-24B91016s", "24B91016s": "ios-27.2-duo-24B91016s",
		"ios-27.2-duo": "ios-27.2-duo-24B91016s", "ios-27.2-duo-24B91016s-arm64": "ios-27.2-duo-24B91016s"} {
		if r, ok := PickRuntime(rts, want); !ok || r.Key != key {
			t.Fatalf("%q: %+v %v", want, r, ok)
		}
	}
	for _, want := range []string{"", "27", "27.2.0", "26.4", "ios-27", "ios-26.4", "ios-27.2-", "27.2-", "duo", "27.2-Duo"} { // no nearest, newest or prefix match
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

// What an app saves under another iOS lies beside what it saves under the default one, and the key says both the device and the iOS.
func TestEachIOSHasAKeyOfItsOwnForWhatADevicesAppsSave(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ device, variant, key, name, version string }{
		{"", "", "default", "default", ""}, {"auto", "lean", "default", "default", ""}, {"d1", "", "d1", "d1", ""},
		{"", "runtime.ios-27.2-24B8117-arm64", "default.ios-27.2", "default", "27.2"},
		{"d-ios-1", "lean+runtime.ios-27.2-24B8117-arm64", "d-ios-1.ios-27.2", "d-ios-1", "27.2"},
	} {
		key := StoreKey(tc.device, tc.variant)
		if device, version := StoreDevice(key); key != tc.key || device != tc.name || version != tc.version || StoreKeyOn(tc.device, version) != key {
			t.Errorf("%q %q: %q, of %q on %q", tc.device, tc.variant, key, device, version)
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
		"runtime.ios-27.2-duo-24B91016s-arm64":         "27.2-duo", // Apple's iOS for one phone alone: 27.2 would be the other one
		"runtime.other":                                "other",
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
