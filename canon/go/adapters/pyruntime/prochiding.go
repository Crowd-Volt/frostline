package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"

	"frostline/ports"
)

// A host /proc mounted with hidepid (noaccess, invisible or ptraceable) hides a process from its own account when that process is
// non-dumpable, as the core's steps are. Under hidepid=invisible the core asks the namespace service about a caller /proc hides
// (#2134 B'); under noaccess or ptraceable it still refuses its own steps: setup, up, look, tap, record, down and doctor's own
// checks all fail. The mount's gid= group is exempt from hidepid. Doctor names such a mount before it runs the step that would fail,
// so an admin reads why, not "this process may not use Frostline"; the installer has the same check. On a team box doctor also
// warns while /proc does not hide each member's processes from the others (the arbiter's hide_processes did not take).

// procHiding is the hidepid value under which the host's /proc hides processes from this account ("" when it hides none): the last
// mount on /proc in mountinfo, unless one of groups is the mount's gid= (the kernel shows no gid= for group 0, and weighs no group
// under ptraceable: fs/proc/base.c has_pid_permissions).
func procHiding(mountinfo []byte, groups []int) string {
	var opts []string
	for line := range bytes.Lines(mountinfo) {
		pre, post, ok := strings.Cut(strings.TrimSpace(string(line)), " - ")
		fields, tail := strings.Fields(pre), strings.Fields(post)
		if ok && len(fields) > 4 && fields[4] == "/proc" && len(tail) > 2 && tail[0] == "proc" {
			opts = strings.Split(tail[2], ",")
		}
	}
	hide, gid := "", 0
	for _, o := range opts {
		key, value, _ := strings.Cut(o, "=")
		switch key {
		case "hidepid":
			hide = value
		case "gid":
			if n, err := strconv.Atoi(value); err == nil {
				gid = n
			}
		}
	}
	ptraceable := hide == "ptraceable" || hide == "4"
	if hide == "" || hide == "0" || hide == "off" || !ptraceable && slices.Contains(groups, gid) {
		return ""
	}
	return hide
}

// stepsHidden: a /proc hidepid value under which the core cannot admit its own steps (all but invisible).
func stepsHidden(hide string) bool { return hide != "" && hide != "invisible" && hide != "2" }

// teamProcRow is doctor's warning on a team box whose /proc shows each member every other member's processes.
func teamProcRow() map[string]any {
	return map[string]any{
		"name": "proc hiding", "status": "warn",
		"saw": "this is a team box and /proc has no hidepid=invisible: members can list each other's processes and command lines",
		"fix": "run the kit's installer again: its team sync mounts /proc hidepid=invisible,gid=frostline-proc and says why when it cannot",
	}
}

// procHidingRow is doctor's row for a /proc that hides this kit's steps, with the fix.
func procHidingRow(hide string) map[string]any {
	fix := "sudo mount --options-source=mtab -o remount,hidepid=invisible /proc, and use hidepid=invisible on the /proc line in /etc/fstab"
	if hide != "ptraceable" && hide != "4" { // ptraceable weighs no group
		fix += ", or add this account to the mount's gid= group and restart its user manager (it then sees every process)"
	}
	return map[string]any{
		"name":   "proc hiding",
		"status": "fail",
		"saw": "/proc is mounted hidepid=" + hide + ": it hides this kit's own non-dumpable steps from the core, which refuses them, " +
			"so setup, up, look, tap, record and down fail (status and version still answer)",
		"fix": fix,
	}
}

// accountGroups are the groups hidepid's gid= exemption weighs for this process.
func accountGroups() []int {
	groups, _ := os.Getgroups() //nolint:errcheck // no list: only the primary group is weighed
	return append(groups, os.Getegid())
}

// doctor runs doctor's step unless mountinfo shows a /proc that hides the step from the core: then the report is that row alone. On
// a team box (team) whose /proc does not hide members from each other, the step's report gets teamProcRow.
func (r Runtime) doctor(ctx context.Context, as ports.RunAs, q *ports.DoctorQuery, mountinfo []byte, groups []int, team bool) (ports.Report, error) {
	hide := procHiding(mountinfo, groups)
	if !stepsHidden(hide) {
		rep, err := r.report(r.state(ctx, as, "state.doctor", q))
		if all := procHiding(mountinfo, nil); err != nil || !team || all == "invisible" || all == "2" {
			return rep, err
		}
		return withRow(rep, teamProcRow())
	}
	checks, err := json.Marshal([]any{procHidingRow(hide)})
	if err != nil {
		return nil, fmt.Errorf("doctor's /proc row: %w", err)
	}
	return ports.Report{"ok": json.RawMessage(`false`), "status": json.RawMessage(`"fail"`), "checks": checks}, nil
}

// withRow is rep with row added to its checks, its status no better than the row's.
func withRow(rep ports.Report, row map[string]any) (ports.Report, error) {
	var checks []json.RawMessage
	if len(rep["checks"]) > 0 {
		if err := json.Unmarshal(rep["checks"], &checks); err != nil {
			return nil, fmt.Errorf("doctor's checks: %w", err)
		}
	}
	raw, err := json.Marshal(row)
	if err != nil {
		return nil, fmt.Errorf("doctor's row: %w", err)
	}
	all, err := json.Marshal(append(checks, raw))
	if err != nil {
		return nil, fmt.Errorf("doctor's checks: %w", err)
	}
	rep["checks"] = all
	if string(rep["status"]) == `"ok"` {
		rep["status"] = json.RawMessage(`"warn"`)
	}
	return rep, nil
}
