package lifecycle

import (
	"slices"
	"strconv"
	"strings"

	"frostline/domain/lazyre"
)

// Runtime is one iOS runtime the kit describes (stack/runtimes/<key>.json), as `up --runtime` chooses among them.
type Runtime struct {
	Key      string // the descriptor key, ios-26.5-23F77; Apple's iOS for one phone alone has a word more: ios-27.2-duo-24B91016s
	SetupKey string // its setup key (runtime.cache_key), ios-26.5-23F77-arm64: the launch's runtime.<setup key> token
	Version  string // 26.5
	Build    string // 23F77
	Status   string // complete, opt-in or partial
	// Installer is root's installer where root keeps the iOS files, one shared store for every account of the machine, and "" where the
	// account sets an iOS up itself.
	Installer string
	// OnlyModels are the phones (iPhone19,4) that Apple made this runtime for, none for any; NotModels are those that it refuses. Both as
	// the runtime's own profile says it (supportedDeviceTypes, unsupportedDeviceTypes).
	OnlyModels []string
	NotModels  []string
	Default    bool
	// Derived says this state holds this kit's launch inputs for it: the default's at machine.json's top level, any other's at
	// machine.json runtimes[setup key], derived for this kit's recipe.
	Derived bool
	// Tests says the launch inputs hold the user's XCTest files too (derived.additions-xct): `test xctest` runs on this iOS.
	Tests bool
}

var runtimeKeyVersion = lazyre.New(`^ios-([0-9]+(?:\.[0-9]+)+(?:-[a-z]+)?)-`)

// Name is the word that `--runtime` takes for r: its version, 27.2, or for an iOS that Apple made for one phone alone the version with
// that phone's word, 27.2-duo, as its key has it.
func (r *Runtime) Name() string {
	if m := runtimeKeyVersion.FindStringSubmatch(r.Key); m != nil {
		return m[1]
	}
	return r.Version
}

// Runs says that r runs the phone MODEL (iPhone19,4). An unknown model runs wherever no list names the models alone.
func (r *Runtime) Runs(model string) bool {
	if len(r.OnlyModels) > 0 {
		return slices.Contains(r.OnlyModels, model)
	}
	return !slices.Contains(r.NotModels, model)
}

// RuntimeOf is the setup key of the iOS that a launch's variant names, "" for the default one.
func RuntimeOf(variant string) string {
	for tok := range strings.SplitSeq(variant, "+") {
		if key, ok := strings.CutPrefix(tok, "runtime."); ok {
			return key
		}
	}
	return ""
}

// RuntimeWords are the words --runtime and 27.2 for the variant of a phone that runs another iOS than the default one, else none: an `up` of
// its app that a next step gives starts the default iOS without them. As runtime_words in canon/stack/tools/frostline_errors.py.
func RuntimeWords(variant string) []string {
	key := RuntimeOf(variant)
	if key == "" {
		return nil
	}
	if m := runtimeKeyVersion.FindStringSubmatch(key); m != nil {
		key = m[1]
	}
	return []string{"--runtime", key}
}

// otherIOS stands behind a device's name in the key of what its apps save under another iOS than the default one: default.ios-27.2. No
// device name has a dot in it. As OTHER_IOS in canon/stack/tools/frostline_names.py.
const otherIOS = ".ios-"

// StoreKey is the data key of device under the iOS that a launch's variant names: PushDataKey, and that iOS behind it when it is not the
// default one. An iOS brings the keychain and its own databases in the home up to itself, and an older one throws away what it cannot
// read, so a home stays with the iOS that wrote it. As app_data_key in canon/stack/tools/frostline_core.py.
func StoreKey(device, variant string) string {
	words := RuntimeWords(variant)
	if len(words) != 2 {
		return PushDataKey(device)
	}
	return StoreKeyOn(device, words[1])
}

// StoreKeyOn is StoreKey for an iOS by its version, "" for the default one.
func StoreKeyOn(device, version string) string {
	if version == "" {
		return PushDataKey(device)
	}
	return PushDataKey(device) + otherIOS + version
}

// StoreDevice is the device whose data key names, and the version of the iOS that wrote it, "" for the default one.
func StoreDevice(key string) (device, version string) {
	device, version, _ = strings.Cut(key, otherIOS)
	return device, version
}

// PickRuntime is the runtime want names: its name (27.2, 27.2-duo, or with ios- before it), build, descriptor key or setup key, matched exactly. No
// other runtime stands in for one that does not match. `frostline setup --key` reads names the same way (runtime_named).
func PickRuntime(rts []Runtime, want string) (Runtime, bool) {
	want = strings.TrimSpace(want)
	for i := range rts {
		r := &rts[i]
		if want != "" && (want == r.Name() || want == strings.TrimSuffix(r.Key, "-"+r.Build) || want == r.Build || want == r.Key || want == r.SetupKey) {
			return *r, true
		}
	}
	return Runtime{}, false
}

// VersionBelow says iOS version a is below b, compared part by part as numbers (27.2 is above 26.10's 26); a version that is not
// dotted numbers is below none.
func VersionBelow(a, b string) bool {
	pa, oka := versionParts(a)
	pb, okb := versionParts(b)
	if !oka || !okb {
		return false
	}
	for i := 0; i < max(len(pa), len(pb)); i++ {
		x, y := 0, 0
		if i < len(pa) {
			x = pa[i]
		}
		if i < len(pb) {
			y = pb[i]
		}
		if x != y {
			return x < y
		}
	}
	return false
}

func versionParts(v string) ([]int, bool) {
	fields := strings.Split(strings.TrimSpace(v), ".")
	out := make([]int, 0, len(fields))
	for _, f := range fields {
		n, err := strconv.Atoi(f)
		if err != nil || n < 0 {
			return nil, false
		}
		out = append(out, n)
	}
	return out, len(out) > 0
}
