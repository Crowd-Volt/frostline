package lifecycle

import (
	"regexp"
	"strconv"
	"strings"
)

// Runtime is one iOS runtime the kit describes (stack/runtimes/<key>.json), as `up --runtime` chooses among them.
type Runtime struct {
	Key      string // the descriptor key, ios-26.5-23F77
	SetupKey string // its setup key (runtime.cache_key), ios-26.5-23F77-arm64: the launch's runtime.<setup key> token
	Version  string // 26.5
	Build    string // 23F77
	Status   string // complete, opt-in or partial
	Default  bool
	// Derived says this state holds this kit's launch inputs for it: the default's at machine.json's top level, any other's at
	// machine.json runtimes[setup key], derived for this kit's recipe.
	Derived bool
}

var runtimeKeyVersion = regexp.MustCompile(`^ios-([0-9]+(?:\.[0-9]+)+)-`)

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

// PickRuntime is the runtime want names: its version (27.2 or ios-27.2), build, descriptor key or setup key, matched exactly. No
// other runtime stands in for one that does not match. `frostline setup --key` reads names the same way (runtime_named).
func PickRuntime(rts []Runtime, want string) (Runtime, bool) {
	want = strings.TrimSpace(want)
	for i := range rts {
		r := &rts[i]
		if want != "" && (want == r.Version || want == strings.TrimSuffix(r.Key, "-"+r.Build) || want == r.Build || want == r.Key || want == r.SetupKey) {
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
