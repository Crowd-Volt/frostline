package lifecycleverbs

import (
	"path/filepath"

	"frostline/domain/lifecycle"
)

// fileProbe is `wait --for file` (frostline_wait.check_file): the file exists and is not empty, judged as it is looked at: links resolved.
func (r *waitRun) fileProbe(rep *waitReport) *waitReport {
	h := r.h
	if h.Files == nil {
		rep.refusal = cliFail("device-failed", "the device runtime's records for wait could not be read", nil)
		return rep
	}
	look := h.Files.Look(r.arg)
	switch {
	case look.Denied:
		dir := filepath.Dir(look.Real)
		rep.stop = &waitStop{message: "cannot look at " + look.Real + " as " + look.Account + " (permission denied)", extra: map[string]any{
			"why": "permission", "next": "pick a path you can read, or fix its folder: chmod a+rX " + lifecycle.ShellQuote(dir)}}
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
