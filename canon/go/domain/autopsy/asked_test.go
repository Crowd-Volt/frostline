package autopsy

import (
	"strings"
	"testing"
)

const (
	joined   = "linux-display service-joined name=com.apple.spotlight.IndexAgent sender=41 label=com.apple.corespotlightservice tag=corespotlightservice names=1 idx=50 mono_us=2\n"
	ready    = "linux-display job-demand-armed tag=axassetsd idx=27 names=3 (first message launches it) mono_us=1\n"
	ofIOS    = "linux-display extension-spawn tag=vs_x_mauiausp idx=51 pid=78 service=com.apple.MauiAUSP mono_us=2\n"
	ofTheApp = "linux-display extension-spawn tag=vs_x_share idx=52 pid=79 service=dev.example.app.share mono_us=2\n"
)

// crashOf is a crash as the core writes it, of another process of the phone than the app.
func crashOf(pid string) string { return strings.ReplaceAll(trapLines, "id=41", "id="+pid) }

// A program of iOS that a question started ends by itself: that is told, and the app is not said to have crashed. Its crash
// does not stand before the app's own either. Every other crash on the phone is one as before: of the app's own extension, of a service
// that no question started, and of the app that writes such a line itself.
func TestACrashOfAServiceThatTheAppAskedForIsNotTheApps(t *testing.T) {
	t.Parallel()
	const beside = " Not the app: iOS's own "
	fine := "Run is ready with no crash, hang, OOM, or limit failure detected."
	for name, c := range map[string]struct {
		files              memFolder
		log, kind, summary string
	}{
		"a service":                                {memFolder{"corespotlightservice.stderr": crashOf("77")}, appLaunched + joined, "ok", fine + beside + "corespotlightservice (SIGTRAP, frames/corespotlightservice.stderr:1) ended by itself, after a question had started it."},
		"a service that was laid ready":            {memFolder{"axassetsd.stderr": crashOf("77")}, ready + appLaunched, "ok", fine + beside + "axassetsd (SIGTRAP, frames/axassetsd.stderr:1) ended by itself, after a question had started it."},
		"an extension of iOS, at its second start": {memFolder{"vs_x_mauiausp.2.stderr": crashOf("78")}, appLaunched + ofIOS, "ok", fine + beside + "vs_x_mauiausp (SIGTRAP, frames/vs_x_mauiausp.2.stderr:1) ended by itself, after a question had started it."},
		"a service that ends with a status":        {memFolder{"corespotlightservice.stderr": "darling: exit-trace status=1 tid=77 pc=0x1\n"}, appLaunched + joined, "ok", fine + beside + "corespotlightservice (exit status 1, frames/corespotlightservice.stderr:1) ended by itself, after a question had started it."},
		"a service that ends well":                 {memFolder{"corespotlightservice.stderr": "darling: exit-trace status=0 tid=77 pc=0x1\n"}, appLaunched + joined, "ok", fine},
		"a service, and then the app": {memFolder{"corespotlightservice.stderr": crashOf("77")}, appLaunched + joined + trapLines + trapEnd, "crash", "app crashed with SIGTRAP in a call from EndsEarly+0x1440." + beside +
			"corespotlightservice (SIGTRAP, frames/corespotlightservice.stderr:1) ended by itself, after a question had started it."},
		"the app's own extension":         {memFolder{"vs_x_share.1.stderr": crashOf("79")}, appLaunched + ofTheApp, "crash", "vs_x_share.1 crashed with SIGTRAP in a call from EndsEarly+0x1440."},
		"a service that nobody asked for": {memFolder{"securityd.stderr": crashOf("80")}, appLaunched + joined, "crash", "securityd crashed with SIGTRAP in a call from EndsEarly+0x1440."},
		"the app with such a line in its own log": {memFolder{}, appLaunched + strings.ReplaceAll(joined, "tag=corespotlightservice", "tag=app") + trapLines + trapEnd, "crash",
			"app crashed with SIGTRAP in a call from EndsEarly+0x1440."},
	} {
		v := autopsyOf(c.log, NewObj("state", "ready", "ui", true), c.files).Obj("verdict")
		if v.Str("kind") != c.kind || v.Str("summary") != c.summary {
			t.Errorf("%s: %q, %q", name, v.Str("kind"), v.Str("summary"))
		}
	}
	four := memFolder{}
	log := appLaunched
	for _, tag := range []string{"a", "b", "c", "d"} {
		log += strings.ReplaceAll(joined, "tag=corespotlightservice", "tag="+tag)
		four[tag+".stderr"] = crashOf("77") + crashOf("78")
	}
	if s := autopsyOf(log, NewObj("state", "ready", "ui", true), four).Obj("verdict").Str("summary"); !strings.Contains(s, "c (SIGTRAP, frames/c.stderr:1) and 1 more ended") {
		t.Errorf("%q", s)
	}
	if !deathLine([]byte(joined)) || !deathLine([]byte(ofIOS)) || !deathLine([]byte(ready)) {
		t.Error("the middle of a long log keeps no line that says whose crash it is")
	}
}
