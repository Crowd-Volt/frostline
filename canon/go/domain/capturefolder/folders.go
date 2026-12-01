// Package capturefolder names what the core reads of a capture folder the caller hands over (`motion list|timeline|analyze|stutter
// DIR`). The front sends exactly these files and the core keeps exactly these, so the two cannot disagree about a folder: a capture
// is the caller's own, written with the caller's umask (a Code Mode run's is 077, which leaves every file owner-only), and what a
// reader never opens is not sent at all, whoever may read it.
package capturefolder

import "strings"

// motionFiles are the files of a motion export a reader opens, at the folder's root or in a recording's motion/ folder.
var motionFiles = []string{"motion.jsonl", "tree-start.json", "tree-stop.json", "motion-window.json", "frostline-motion.jsonl", "frostline-motion.1.jsonl"}

// MotionFile is whether a reader of a motion export opens the entry NAME of the caller's folder (slash-separated, relative to it);
// dir says the entry is a folder, of which only a recording's motion/ is entered.
func MotionFile(name string, dir bool) bool {
	if dir {
		return name == "motion"
	}
	if rest, nested := strings.CutPrefix(name, "motion/"); nested {
		name = rest
	}
	for _, leaf := range motionFiles {
		if name == leaf {
			return true
		}
	}
	return false
}
