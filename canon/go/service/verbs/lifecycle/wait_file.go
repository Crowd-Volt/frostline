package lifecycleverbs

import (
	"path/filepath"

	"frostline/domain/nextstep"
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
		rep.stop = &waitStop{message: "cannot look at " + look.Real + " as " + look.Account + " (permission denied)", extra: map[string]any{"why": "permission"},
			step: nextstep.Program("ls", "-ld", filepath.Dir(look.Real)).
				Hint("whose folder is it? Pick a path you can read, or have the folder opened to your account")}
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
