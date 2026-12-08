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
// non-dumpable. This kit's core runs its steps non-dumpable and admits a caller only after it reads the caller's /proc entry, so
// under hidepid the core refuses its own steps: setup, up, look, tap, record, down and doctor's own checks all fail (MEASURED on a
// lab, sec-hardening-08). The mount's gid= group is exempt from hidepid. Doctor names the mount before it runs the step that would
// fail, so an admin who turned hidepid on reads why, not "this process may not use Frostline"; the installer has the same check.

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

// procHidingRow is doctor's row for a /proc that hides this kit's steps, with the fix.
func procHidingRow(hide string) map[string]any {
	fix := "sudo mount -o remount,hidepid=off /proc, and take hidepid off the /proc line in /etc/fstab (every account then lists " +
		"every process)"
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

// doctor runs doctor's step unless mountinfo shows a /proc that hides the step from the core: then the report is that row alone.
func (r Runtime) doctor(ctx context.Context, as ports.RunAs, q *ports.DoctorQuery, mountinfo []byte, groups []int) (ports.Report, error) {
	hide := procHiding(mountinfo, groups)
	if hide == "" {
		return r.report(r.state(ctx, as, "state.doctor", q))
	}
	checks, err := json.Marshal([]any{procHidingRow(hide)})
	if err != nil {
		return nil, fmt.Errorf("doctor's /proc row: %w", err)
	}
	return ports.Report{"ok": json.RawMessage(`false`), "status": json.RawMessage(`"fail"`), "checks": checks}, nil
}
