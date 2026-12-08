package lifecycle

import (
	"slices"
	"strings"
)

// DiagnosticWords and DiagnosticPrefixes are the variant words a recipe never keeps: probes, diagnostic modes, logs,
// captures, A/B and experiment arms, and the prebuilt recording. A launch that asks for one gets it, but a diagnostic run
// once is not replayed on every later up. RetiredWords are the words the runner no longer has (#2352): a launch that names
// one is refused, but a recipe stored before they went may keep one, so it is dropped the same way.
// frostline_human.DIAGNOSTIC_TOKENS, DIAGNOSTIC_PREFIXES and RETIRED_TOKENS are the same (test_dj_launch_recipe checks them).
var (
	DiagnosticWords = []string{
		"audiowav", "cpu45", "cpu47", "cpuall", "diagverbs", "dmgoff", "frameprobe", "fullrecord", "iosurfemu", "monframes", "monpng",
		"ntdiag", "pacediag", "pbrec",
	}
	DiagnosticPrefixes = []string{"logs.", "debuglogs.", "core-"}
	RetiredWords       = []string{
		"admitfull", "commitprobe", "daemondiag", "dmgprobe", "dmgverify", "ffretry", "jobroot", "noassistant", "noaudio",
		"nocfprefsd", "nodaemoncache", "nodaemontls", "nodemand", "nodeviceids", "nodszc", "noextkit", "nofilecoord",
		"nofileprovider", "nogeod", "noicons", "noiosurfremote", "nolocation", "nolsretry", "nonotifications", "nonotifyd",
		"noophold0", "noprewarm", "nopwcm", "nopwpasted", "nosdfmemo", "nosearchd", "nosecurecontrol", "nospeechxpc",
		"noswpool", "nouikitmark", "noverdict", "noviewsvc", "pasteallow", "pastedlogs", "pwlsd", "scenelaunchactive",
		"skiaraster", "swserial", "ukmarkonly",
	}
)

func diagnostic(w string) bool {
	return slices.Contains(DiagnosticWords, w) || slices.Contains(RetiredWords, w) || slices.ContainsFunc(DiagnosticPrefixes, func(p string) bool { return strings.HasPrefix(w, p) })
}

// WithoutDiagnostics is a stored recipe's variant as an up may replay it: without its diagnostic words. A variant with none
// is returned as it is.
func WithoutDiagnostics(variant string) string {
	words := strings.Split(variant, "+")
	if !slices.ContainsFunc(words, diagnostic) {
		return variant
	}
	kept := slices.DeleteFunc(words, func(w string) bool { return w == "" || diagnostic(w) })
	return strings.Join(kept, "+")
}
