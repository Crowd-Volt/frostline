package autopsy

import (
	"strings"
	"testing"
)

const (
	greensLine = "dyld: Library not loaded: @rpath/GreensKit.framework/GreensKit Referenced from: <99075C14> /b/Greens.app/Greens Reason: tried: (no such file)"
	greensNext = "the build lacks a library it links: add the complete .app from Build/Products"
	// the stage ends with the app that the loader ended, and every phone writes misses like these
	greensLog = "linux-display launched actual-child pid=41 mono_us=0\n" +
		"darlingserver: mach-msg-error stage=send-copyin mr=0x10000003 msgh_id=2877 port=0x0 pid=30 n=1\n" +
		"dyld: Library not loaded: @rpath/GreensKit.framework/GreensKit\n  Referenced from: <99075C14> /b/Greens.app/Greens\n  Reason: tried: (no such file)\n" +
		"linux-display bootstrap-stage image pid=30 waited=30 status=8600 killed=0 mono_us=9\n"
)

// An app that its loader ended died of what the loader says: that is the verdict, it stands first, and nothing beside it takes its place.
func TestTheLoadersWordsAreTheVerdict(t *testing.T) {
	t.Parallel()
	ended := func() *Obj {
		return NewObj("state", "ready", "ui", false, "app_exited_before_ui", 1.5, "loader_line", greensLine, "loader_next", greensNext)
	}
	out := autopsyOf(greensLog, ended())
	v := out.Obj("verdict")
	text := string(marshal(v))
	if v.Str("kind") != "abort" || !strings.Contains(v.Str("summary"), "GreensKit") || strings.Contains(v.Str("summary"), "bootstrap-stage") {
		t.Errorf("verdict %s", marshal(v))
	}
	if at := strings.Index(text, "GreensKit"); at < 0 || at > 200 {
		t.Errorf("GreensKit stands at %d of %s", at, head(text, 400))
	}
	acts := out.Obj("hints").List("next_actions")
	if len(acts) != 1 || asObj(acts[0]).Str("action") != greensNext {
		t.Errorf("next %s", marshal(out.Obj("hints")))
	}
	// relaunched since: the record's words are those of the app before
	again := ended().Set("relaunches", []value{NewObj("from_pid", int64(41), "pid", int64(57))})
	if v := autopsyOf("linux-display launched actual-child pid=57 mono_us=0\n", again).Obj("verdict"); strings.Contains(v.Str("summary"), "GreensKit") {
		t.Errorf("verdict %s", marshal(v))
	}
}
