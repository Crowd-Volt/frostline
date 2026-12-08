package lifecycle

import (
	"math"
	"slices"
	"strings"
	"testing"
)

func f64(v float64) *float64 { return &v }

// The strings are what frostline_core.down_mismatch printed for the same inputs (read from the Python at main 844cc3166).
func TestDownMismatchSaysWhatThePythonSaid(t *testing.T) {
	live := &DownSession{ID: "s2", TUp: 1_700_000_100}
	claimed := &DownSession{ID: "s3", TUp: 1_700_000_000, ClaimedAt: 1_700_000_200, ClaimBundleID: "com.x.app"}
	cases := []struct {
		s      *DownSession
		name   string
		device string
		want   string
		ask    DownAsk
	}{
		{name: "a person's down means whatever is there", ask: DownAsk{}, device: "bgcache", s: live},
		{name: "no session named, none there", ask: DownAsk{}},
		{name: "the session meant", ask: DownAsk{Session: "s2"}, device: "d1", s: live},
		{name: "another session", ask: DownAsk{Session: "s1"}, device: "d1", s: live,
			want: "session s1 is not on device d1 now (it runs session s2)"},
		{name: "no session now, solo device", ask: DownAsk{Session: "s1"},
			want: "session s1 is not on device default now (no session)"},
		{name: "started after the keeper's time", ask: DownAsk{StartedBefore: f64(1_700_000_050)}, device: "d1", s: live,
			want: "session s2 on device d1 began at 22:15:00, after 22:14:10: a stop meant for an earlier session leaves it alone"},
		{name: "started before", ask: DownAsk{StartedBefore: f64(1_700_000_500)}, device: "d1", s: live},
		{name: "a standby claimed since", ask: DownAsk{Unclaimed: true}, device: "d1", s: claimed,
			want: "the standby s3 on device d1 was claimed for com.x.app at 22:16:40: a stop meant for the unclaimed standby leaves it alone"},
		{name: "an unclaimed standby", ask: DownAsk{Unclaimed: true}, device: "d1", s: live},
		{name: "a claim with no app named", ask: DownAsk{Unclaimed: true}, device: "d1", s: &DownSession{ID: "s4", ClaimedAt: 1_700_000_200},
			want: "the standby s4 on device d1 was claimed for an app at 22:16:40: a stop meant for the unclaimed standby leaves it alone"},
	}
	for _, c := range cases {
		if got := DownMismatch(c.ask, c.device, c.s); got != c.want {
			t.Errorf("%s: %q, want %q", c.name, got, c.want)
		}
	}
}

func TestSessionStartedIsTheLaterOfUpAndClaim(t *testing.T) {
	if got := (&DownSession{TUp: 5, ClaimedAt: 9}).Started(); got != 9 {
		t.Fatalf("started %v, want the claim", got)
	}
	if got := (&DownSession{TUp: 5}).Started(); got != 5 {
		t.Fatalf("started %v, want the up", got)
	}
}

func TestStartedBeforeRange(t *testing.T) {
	for v, want := range map[float64]bool{0: true, 1.7e9: true, 99999999999: true, -1: false, 1e11: false, math.NaN(): false, math.Inf(1): false} {
		if got := ValidStartedBefore(v); got != want {
			t.Errorf("%v: %v, want %v", v, got, want)
		}
	}
}

func TestDownAllRefusesFlagsThatNameOneSession(t *testing.T) {
	for _, ask := range []DownAsk{{Session: "s"}, {StartedBefore: f64(1)}, {Unclaimed: true}} {
		if !strings.Contains(DownAllUsage(ask), "use --device DEV down --session SID") {
			t.Errorf("%+v was not refused", ask)
		}
	}
	if DownAllUsage(DownAsk{}) != "" {
		t.Fatal("a plain --all was refused")
	}
}

// A member stops only their own sessions and sees no leftover of anyone else's; an admin or a single-user box stops every
// device of the box and lists the others' leftovers too (_down_all).
func TestDownAllScopeByCaller(t *testing.T) {
	rows := []DownRow{
		{Device: "a", Session: "1", Owner: "alice", State: "ready"},
		{Device: "b", Session: "2", Owner: "bob", State: "standby"},
		{Device: "c", Session: "3", Owner: "alice", State: "standby"},
	}
	mine, others := DownAllScope(rows, "alice", true)
	if got := devices(mine); !slices.Equal(got, []string{"a", "c"}) || others {
		t.Fatalf("member: %v, scan others %v", got, others)
	}
	all, others := DownAllScope(rows, "root", false)
	if len(all) != 3 || !others {
		t.Fatalf("admin: %d rows, scan others %v", len(all), others)
	}
	if got := rows[1].StopsOne(); got.Session != "2" || !got.Unclaimed {
		t.Fatalf("a standby's row must name its session and stay unclaimed: %+v", got)
	}
	if got := rows[0].StopsOne(); got.Session != "1" || got.Unclaimed {
		t.Fatalf("a ready row names its session only: %+v", got)
	}
}

func devices(rows []DownRow) []string {
	out := make([]string, 0, len(rows))
	for i := range rows {
		out = append(out, rows[i].Device)
	}
	return out
}

func TestDownWhyIsOneCappedLine(t *testing.T) {
	if got := DownWhy("  kit  update:\n the old\twarm-up "); got != "kit update: the old warm-up" {
		t.Fatalf("%q", got)
	}
	if got := DownWhy(strings.Repeat("é", 200)); len([]rune(got)) != 160 {
		t.Fatalf("%d runes", len([]rune(got)))
	}
}

// A launch made by starting the device again is the old launch continued: a stop meant for the older one (the keeper's
// --started-before) means it too, and one meant for a session that began later still leaves it alone.
func TestARestartedLaunchBeganWhenTheOneItContinuesDid(t *testing.T) {
	restarted := &DownSession{ID: "s2", TUp: 2000, Continues: 1000}
	if got := restarted.Started(); got != 1000 {
		t.Fatalf("began at %v", got)
	}
	before := 1500.0
	if miss := DownMismatch(DownAsk{StartedBefore: &before}, "d1", restarted); miss != "" {
		t.Fatalf("the continued launch was left alone: %s", miss)
	}
	if miss := DownMismatch(DownAsk{StartedBefore: &before}, "d1", &DownSession{ID: "s2", TUp: 2000}); miss == "" {
		t.Fatal("a newer launch was stopped by a stop meant for an earlier one")
	}
}

// A launch that took the place of another (a relaunch's restart, open-url's switch to Safari) answers to that one's id: a
// teardown that names the launch it started stops what now runs in its place, and nothing else.
func TestAStopForALaunchMeansTheOneThatTookItsPlace(t *testing.T) {
	safari := &DownSession{ID: "agent-2", TUp: 2000, Lineage: []string{"fc-check", "s0"}}
	for _, named := range []string{"agent-2", "fc-check", "s0"} {
		if miss := DownMismatch(DownAsk{Session: named}, "d1", safari); miss != "" {
			t.Fatalf("%s: %s", named, miss)
		}
	}
	if miss := DownMismatch(DownAsk{Session: "other"}, "d1", safari); miss != "session other is not on device d1 now (it runs session agent-2)" {
		t.Fatalf("a stop meant for an unrelated session: %q", miss)
	}
}
