package main

import (
	"strings"
	"testing"
)

// SEC-3479 F1: each of the route's three refusals stops it before it stages or starts anything; with none of them the line
// gets past to the run (here it then fails: the front cannot call itself, or the port is taken).
func TestAppiumRefusesSudoATeamBoxAndAContext(t *testing.T) {
	line := []string{"appium", "--wda", "/nonexistent/wda.zip", "--app", "/nonexistent/Demo.app", "--json"}
	team := false
	defer func(saved func() bool) { appiumTeamBox = saved }(appiumTeamBox)
	appiumTeamBox = func() bool { return team }
	for _, tc := range []struct {
		name    string
		want    string
		uid     int
		team    bool
		context bool
	}{
		{"sudo", "without sudo", 0, false, false},
		{"team box", "box of one account", 1000, true, false},
		{"context", "runs on the box itself", 1000, false, true},
		{"none", "", 1000, false, false},
	} {
		r := newRig(t, "")
		r.app.uid = func() int { return tc.uid }
		r.app.executable = "/nonexistent/frostline"
		team = tc.team
		args := line
		if tc.context {
			r.save(t, "one", "d1")
			args = append([]string{"--context", "one"}, line...)
		}
		code := r.run(t, args...)
		out := r.stdout.String() + r.stderr.String()
		refused := 0
		for _, refusal := range []string{"without sudo", "box of one account", "runs on the box itself"} {
			if strings.Contains(out, refusal) {
				refused++
			}
		}
		switch {
		case tc.want == "" && (refused != 0 || code == 0):
			t.Errorf("none: exit %d, refused: %s", code, out) // it got past all three (and failed later, as it must here)
		case tc.want != "" && (code != 2 || refused != 1 || !strings.Contains(out, tc.want)):
			t.Errorf("%s: exit %d, output %s", tc.name, code, out)
		}
		if r.got.n != 0 {
			t.Errorf("%s: %d remote calls", tc.name, r.got.n)
		}
	}
}
