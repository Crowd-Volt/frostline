package lifecycleverbs

import (
	"context"
	"path/filepath"
	"strings"

	"frostline/service/authz"
)

// fileWaitDenied is `wait --for file`'s refusal of a member who names a path outside their own devices: the core reads as the service
// user, which sees every box path, so the verb is no way to probe another member's files or the box's.
const fileWaitDenied = "wait --for file looks only inside your own devices on a shared box (an admin may look anywhere)"

// fileProbe is `wait --for file` (frostline_wait.check_file and file_wait_refusal): the file exists and is not empty. The path is
// judged as it is looked at: links resolved, then checked against the caller's own devices.
func (r *waitRun) fileProbe(ctx context.Context, rep *waitReport) *waitReport {
	h := r.h
	if h.Files == nil {
		rep.refusal = cliFail("device-failed", "the device runtime's records for wait could not be read", nil)
		return rep
	}
	// a member (and any Code Mode run, an admin's too) names only a place inside their own devices, and an absolute one
	member := r.w.Team && r.w.Account != "" && (!r.w.Admin || r.c.RunOwnerOnly)
	if member && !strings.HasPrefix(r.arg, "/") && !strings.HasPrefix(r.arg, "~") {
		rep.stop = &waitStop{message: fileWaitDenied, extra: map[string]any{"why": "denied",
			"next": "frostline wait --for file PATH   (PATH inside one of your own devices)"}}
		return rep
	}
	look := h.Files.Look(r.arg)
	if member {
		trees, err := h.Files.DeviceTrees()
		owners, oerr := h.Owners(ctx)
		if err != nil || oerr != nil {
			rep.refusal = cliFail("device-failed", "the device runtime's records for wait could not be read", nil)
			return rep
		}
		if !authz.MayLookInside(r.w.authz(), false, look.Real, trees, owners) {
			rep.stop = &waitStop{message: fileWaitDenied, extra: map[string]any{"why": "denied",
				"next": "frostline wait --for file PATH   (PATH inside one of your own devices)"}}
			return rep
		}
	}
	switch {
	case look.Denied:
		dir := filepath.Dir(look.Real)
		rep.stop = &waitStop{message: "cannot look at " + look.Real + " as " + look.Account + " (permission denied)", extra: map[string]any{
			"why": "permission", "next": "pick a path you can read, or fix its folder: chmod a+rX " + dir}}
	case !look.Exists:
		if look.Errno != 0 { // the keys in the order the answer sorts them
			rep.seen.set("errno", look.Errno)
		}
		rep.seen.set("exists", false)
	default:
		rep.seen.set("bytes", look.Bytes)
		rep.seen.set("exists", true)
		rep.done = look.Bytes > 0
	}
	return rep
}
