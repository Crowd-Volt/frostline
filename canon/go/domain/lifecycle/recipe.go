package lifecycle

import (
	"slices"
	"strings"

	"frostline/domain/lazyre"
)

// DiagnosticWords and DiagnosticPrefixes are the variant words a recipe never keeps: probes, diagnostic modes, logs,
// captures, A/B and experiment arms, and the prebuilt recording. A launch that asks for one gets it, but a diagnostic run
// once is not replayed on every later up. RetiredWords are the words the runner no longer has (#2352): a launch that names
// one is refused, but a recipe stored before they went may keep one, so it is dropped the same way. RetiredPattern is a
// retired word form: scr<NN>, the scene corner radius (no caller since #2769; the radius is the device profile's).
// frostline_human.DIAGNOSTIC_TOKENS, DIAGNOSTIC_PREFIXES, RETIRED_TOKENS and RETIRED_PATTERN are the same
// (test_dj_launch_recipe checks them).
var (
	DiagnosticWords = []string{
		"applogs", "cpu45", "cpuall", "diagverbs", "fullrecord", "instantnav", "machinelocalhost", "nopark", "ownlocalhost", "pacediag", "pbrec",
	}
	DiagnosticPrefixes = []string{"logs.", "debuglogs.", "core-", "job.", "runtime.", "date."} // runtime., date.: up --runtime, --date, never replayed
	RetiredWords       = []string{
		"admitfull", "alertdeny", "audio", "audiowav", "axswitch", "car", "cfprefsd", "commitprobe", "cpu47", "daemoncache",
		"daemondiag", "dmgoff", "dmgon", "dmgprobe", "dmgverify", "ffretry", "frameprobe", "glassoff", "idonly", "iosurfemu",
		"iosurfremote", "jobroot", "kbhost", "l3v25", "l3v27", "maphost", "monframes", "monpng", "noassistant", "noaudio",
		"noaxneg", "nocar", "nocc", "nocfprefsd", "nodaemoncache", "nodaemontls", "nodemand", "nodevenv", "nodeviceids",
		"nodszc", "noearly", "noedge", "noextkit", "nofbact", "nofilecoord", "nofileprovider", "nofill", "nogeod", "nogotls",
		"noguards", "nogz", "noicons", "noiosurfremote", "nojobs", "nol3v25", "nolocation", "nolsappstore", "nolsd",
		"nolsretry", "nomcdef", "nonotifications", "nonotifyd", "noophold0", "noprefixdev", "noprewarm", "nopwcm",
		"nopwpasted", "nortbase", "nosdfmemo", "nosearchd", "nosecurecontrol", "noskiaraster", "nospeechxpc", "nostatusbar",
		"noswpool", "notls", "notrustd", "nouikitmark", "noverdict", "noviewsvc", "ntdiag", "pasteallow", "pastedlogs",
		"period100", "period2000", "photos", "pwlsd", "pwsearchd", "scenelaunchactive", "skiaraster", "softmetal", "swserial",
		"ukmarkonly",
	}
	RetiredPattern = lazyre.New(`^scr[0-9]+$`)
)

func diagnostic(w string) bool {
	return slices.Contains(DiagnosticWords, w) || slices.Contains(RetiredWords, w) || RetiredPattern.MatchString(w) ||
		slices.ContainsFunc(DiagnosticPrefixes, func(p string) bool { return strings.HasPrefix(w, p) })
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
