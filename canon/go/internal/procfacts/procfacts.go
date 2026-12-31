// Package procfacts is what the namespace service reads of a process /proc hides from its own account: hidepid=invisible hides a
// non-dumpable process (a core step, a supervisor) even from its uid (#2134 B'). The core's admission (api/local) and its check of
// device threads (adapters/workspace) ask for it through the service's client (cli/arbiter); this package is the one type they speak.
package procfacts

// Facts is the service's reading of one task of the asker's account (frostline_nsd op_facts). State, Start, Mountinfo and Tgid
// are the view: what the core's check of device threads reads of a thread hidepid hides from it; the service gives them only when
// asked (view).
type Facts struct {
	Cgroup     string    `json:"cgroup"`              // the path of its cgroup v2 line (0::)
	State      string    `json:"state,omitempty"`     // the first letter of its State line (Z: a zombie)
	Start      string    `json:"start,omitempty"`     // its process's start time, field 22 of /proc/TGID/stat (what a stand-in's vouch names)
	Mountinfo  string    `json:"mountinfo,omitempty"` // its mount table
	UIDs       [4]uint32 `json:"uids"`                // real, effective, saved, filesystem
	GIDs       [4]uint32 `json:"gids"`
	Tgid       int32     `json:"tgid,omitempty"` // its process
	NoNewPrivs bool      `json:"nnp"`            // on any thread
}

// Task names one task of the asker's account: its thread id and the inode of its pidfd, which no later task has.
type Task struct {
	Ino uint64
	Pid int32
}

// Seen is what the service read of one task it was asked about with others. Gone: it has no live task of the asker's account by that
// name. Else Cgroup, State, Start, Tgid and Mountinfo are set, and Mountinfo has at least the rows of its mount table whose mount
// point is a folder the question named or lies above one.
type Seen struct {
	Facts

	Gone bool
}
