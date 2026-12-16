package typecheck

import "bytes"

const maxOutput = 256 << 10

// capped keeps the first limit bytes written to it and remembers that there was more.
type capped struct {
	kept  bytes.Buffer
	limit int
	over  bool
}

func (c *capped) Write(p []byte) (int, error) {
	if room := c.limit - c.kept.Len(); len(p) > room {
		c.over = true
		c.kept.Write(p[:max(0, room)])
	} else {
		c.kept.Write(p)
	}
	return len(p), nil
}

// Pinned is the kit's compiler: Folder holds tsc and its libraries, and tsc must have the digest in Folder.sha256. It runs
// in a systemd user scope with its own limits, confined by Self's Jail command to Folder and the check folder.
type Pinned struct {
	Folder string
	Self   string // the front, which has the jail command
	Jail   string // the jail command's name
	// Env is the jail front's environment (nil: this process's); the jail starts the compiler with a fixed one.
	Env []string
	// Unscoped runs the jail without systemd (a test on a machine with no user manager).
	Unscoped bool
}
