package lifecycle

import (
	"slices"
	"strings"
)

// DiagnosticWords and DiagnosticPrefixes are the variant words a recipe never keeps: probes, diagnostic modes, logs,
// captures, A/B and experiment arms, and the prebuilt recording. A launch that asks for one gets it, but a diagnostic run
// once is not replayed on every later up. frostline_human.DIAGNOSTIC_TOKENS and DIAGNOSTIC_PREFIXES are the same
// (test_dj_launch_recipe checks both).
var (
	DiagnosticWords = []string{
		"admitfull", "audiowav", "commitprobe", "cpu45", "cpu47", "cpuall", "daemondiag", "diagverbs", "dmgoff", "dmgprobe", "dmgverify", "frameprobe",
		"fullrecord", "iosurfemu", "monframes", "monpng", "noophold0", "ntdiag", "pacediag", "pastedlogs", "pbrec", "ukmarkonly",
	}
	DiagnosticPrefixes = []string{"logs.", "debuglogs."}
)

func diagnostic(w string) bool {
	return slices.Contains(DiagnosticWords, w) || slices.ContainsFunc(DiagnosticPrefixes, func(p string) bool { return strings.HasPrefix(w, p) })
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
