package pyruntime

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

func mountinfo(procOptions string) []byte {
	return []byte("22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw\n" +
		"24 22 0:22 / /proc rw,nosuid,nodev,noexec,relatime shared:5 - proc proc " + procOptions + "\n" +
		"25 22 0:23 / /sys rw shared:6 - sysfs sysfs rw\n")
}

// Every hidepid mode hides the core's own steps; off, none, or the account in the mount's gid= group hides nothing. The last mount
// on /proc is the one the core sees, and a proc mount elsewhere (a device tree's) is not the host's.
func TestProcHidingNamesTheModesThatHideTheSteps(t *testing.T) {
	cases := []struct {
		info   []byte
		want   string
		groups []int
	}{
		{mountinfo("rw"), "", nil},
		{mountinfo("rw,hidepid=off"), "", nil},
		{mountinfo("rw,hidepid=0"), "", nil},
		{mountinfo("rw,hidepid=invisible"), "invisible", []int{1000}},
		{mountinfo("rw,gid=986,hidepid=invisible"), "invisible", []int{1000}},
		{mountinfo("rw,gid=986,hidepid=invisible"), "", []int{1000, 986}},
		{mountinfo("rw,hidepid=noaccess"), "noaccess", nil},
		{mountinfo("rw,hidepid=ptraceable"), "ptraceable", nil},
		{mountinfo("rw,hidepid=2"), "2", nil},
		{mountinfo("rw,gid=986,hidepid=ptraceable"), "ptraceable", []int{986}}, // the kernel weighs no group under ptraceable
		{mountinfo("rw,gid=986,hidepid=4"), "4", []int{986}},
		{mountinfo("rw,hidepid=invisible"), "", []int{1000, 0}}, // no gid= shown: the group is root's
		{mountinfo("rw,hidepid=invisible"), "invisible", []int{1000}},
		{append(mountinfo("rw,hidepid=invisible"), []byte("40 24 0:30 / /proc rw - proc proc rw\n")...), "", nil},
		{append(mountinfo("rw"), []byte("41 30 0:31 / /x/proc rw - proc proc rw,hidepid=invisible\n")...), "", nil},
		{nil, "", nil},
	}
	for _, c := range cases {
		if got := procHiding(c.info, c.groups); got != c.want {
			t.Errorf("%q groups %v: %q, want %q", c.info, c.groups, got, c.want)
		}
	}
}

// Under hidepid noaccess or ptraceable doctor answers the row without starting its step (the core would refuse that step); in the
// mount's gid= group it runs the step.
func TestDoctorNamesAHidingProcInsteadOfRunningItsStep(t *testing.T) {
	cli := &recorder{answers: []string{`{"ok":true,"status":"ok","checks":[]}`}}
	r := Runtime{CLI: cli}
	as := ports.RunAs{Device: "a1"}
	rep, err := r.doctor(t.Context(), as, &ports.DoctorQuery{}, mountinfo("rw,hidepid=noaccess"), []int{1000}, false)
	if err != nil || len(cli.stdin) != 0 {
		t.Fatalf("%v %v: a step ran", err, cli.stdin)
	}
	var checks []map[string]string
	if err = json.Unmarshal(rep["checks"], &checks); err != nil || len(checks) != 1 {
		t.Fatalf("%s %v", rep["checks"], err)
	}
	if string(rep["ok"]) != "false" || string(rep["status"]) != `"fail"` || checks[0]["status"] != "fail" ||
		!strings.Contains(checks[0]["saw"], "hidepid=noaccess") ||
		!strings.Contains(checks[0]["fix"], "mount --options-source=mtab -o remount,hidepid=invisible") {
		t.Fatalf("%v %v", rep, checks)
	}
	rep, err = r.doctor(t.Context(), as, &ports.DoctorQuery{}, mountinfo("rw,gid=986,hidepid=noaccess"), []int{986}, false)
	if err != nil || string(rep["status"]) != `"ok"` || len(cli.stdin) != 1 {
		t.Fatalf("%v %v %v", rep, err, cli.stdin)
	}
	if method, _ := request(t, cli.stdin[0]); method != "state.doctor" {
		t.Fatalf("%s", method)
	}
}

// hidepid=invisible hides the steps too, but the core asks the namespace service about them (#2134 B'): doctor runs its step. On a
// team box doctor warns while /proc does not hide members from each other, and not once it does.
func TestDoctorRunsUnderInvisibleAndWarnsOnAnOpenTeamBox(t *testing.T) {
	as := ports.RunAs{Device: "a1"}
	for _, c := range []struct {
		opts   string
		status string
		rows   int
		team   bool
	}{
		{"rw,gid=986,hidepid=invisible", `"ok"`, 0, true},
		{"rw,hidepid=2", `"ok"`, 0, false},
		{"rw", `"warn"`, 1, true},
		{"rw", `"ok"`, 0, false},
		{"rw,gid=986,hidepid=noaccess", `"warn"`, 1, true}, // the account is in the group: its steps run, members do not hide
	} {
		cli := &recorder{answers: []string{`{"ok":true,"status":"ok","checks":[]}`}}
		rep, err := Runtime{CLI: cli}.doctor(t.Context(), as, &ports.DoctorQuery{}, mountinfo(c.opts), []int{986}, c.team)
		var checks []map[string]string
		if err == nil {
			err = json.Unmarshal(rep["checks"], &checks)
		}
		if err != nil || len(cli.stdin) != 1 || string(rep["status"]) != c.status || len(checks) != c.rows ||
			c.rows == 1 && (checks[0]["status"] != "warn" || !strings.Contains(checks[0]["fix"], "team sync")) {
			t.Errorf("%+v: %v %v %v", c, rep, checks, err)
		}
	}
}

// In the account's namespace, where the core runs, /etc/frostline holds no team.json: the namespace record's `team` is how
// doctor tells a team box (frostline_config.team_box), so its open-team-box warning reaches a real team box (lab, sec-hardening-12:
// with hidepid off on a team box, doctor said nothing).
func TestDoctorKnowsATeamBoxFromTheNamespaceRecord(t *testing.T) {
	dir := t.TempDir()
	record, team := filepath.Join(dir, "userns.json"), filepath.Join(dir, "team.json") // no team.json, as in a namespace
	oldRecord, oldTeam := teamRecords[0], teamRecords[1]
	t.Cleanup(func() { teamRecords[0], teamRecords[1] = oldRecord, oldTeam })
	teamRecords[0], teamRecords[1] = record, team
	as := ports.RunAs{Device: "a1"}
	for _, c := range []struct {
		record string
		rows   int
	}{{`{"team":true}`, 1}, {`{"team":false}`, 0}} {
		if err := os.WriteFile(record, []byte(c.record), 0o600); err != nil {
			t.Fatal(err)
		}
		cli := &recorder{answers: []string{`{"ok":true,"status":"ok","checks":[]}`}}
		rep, err := Runtime{CLI: cli}.doctorWith(t.Context(), as, &ports.DoctorQuery{}, mountinfo("rw"), []int{986})
		var checks []map[string]string
		if err == nil {
			err = json.Unmarshal(rep["checks"], &checks)
		}
		if err != nil || len(checks) != c.rows {
			t.Errorf("record %s: %v %v %v", c.record, rep, checks, err)
		}
	}
}
