package pyruntime

import (
	"encoding/json"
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

// Under hidepid doctor answers the row without starting its step (the core would refuse that step); without, it runs the step.
func TestDoctorNamesAHidingProcInsteadOfRunningItsStep(t *testing.T) {
	cli := &recorder{answers: []string{`{"ok":true,"status":"ok","checks":[]}`}}
	r := Runtime{CLI: cli}
	as := ports.RunAs{Device: "a1"}
	rep, err := r.doctor(t.Context(), as, &ports.DoctorQuery{}, mountinfo("rw,hidepid=invisible"), []int{1000})
	if err != nil || len(cli.stdin) != 0 {
		t.Fatalf("%v %v: a step ran", err, cli.stdin)
	}
	var checks []map[string]string
	if err = json.Unmarshal(rep["checks"], &checks); err != nil || len(checks) != 1 {
		t.Fatalf("%s %v", rep["checks"], err)
	}
	if string(rep["ok"]) != "false" || string(rep["status"]) != `"fail"` || checks[0]["status"] != "fail" ||
		!strings.Contains(checks[0]["saw"], "hidepid=invisible") || !strings.Contains(checks[0]["fix"], "hidepid=off") {
		t.Fatalf("%v %v", rep, checks)
	}
	rep, err = r.doctor(t.Context(), as, &ports.DoctorQuery{}, mountinfo("rw,gid=986,hidepid=invisible"), []int{986})
	if err != nil || string(rep["status"]) != `"ok"` || len(cli.stdin) != 1 {
		t.Fatalf("%v %v %v", rep, err, cli.stdin)
	}
	if method, _ := request(t, cli.stdin[0]); method != "state.doctor" {
		t.Fatalf("%s", method)
	}
}
