package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
)

// unfinishedMark is the file an installer writes into PREFIX-kits when it stops the core and removes at its very end (install.sh
// CORE_HOLD_SH): from which kit, to which, by whose installer, and a folder in /run that goes with the installer.
const unfinishedMark = ".unfinished"

// CutInstall says whether the last install beside the kit at home stopped before its end (cut off or failed), and what finishes it. frostline_update's
// unfinished_install reads the same mark.
func CutInstall(home string) (saw, fix string) {
	kit, err := filepath.EvalSymlinks(home)
	if err != nil {
		return "", ""
	}
	kits := filepath.Dir(kit)
	prefix, versioned := strings.CutSuffix(kits, "-kits")
	b, err := readBounded(filepath.Join(kits, unfinishedMark), kitFileLimit)
	if err != nil || !versioned {
		return "", ""
	}
	var mark struct{ From, To, By, Runs string }
	if json.Unmarshal(b, &mark) != nil || mark.To == "" || mark.Runs == "" {
		return "", ""
	}
	if _, gone := os.Lstat(mark.Runs); gone == nil {
		return "", "" // it is at work
	}
	fix = "run the same install or update command again (it resumes)"
	if mark.By == mark.From && mark.From != mark.To {
		fix = "frostline update --rollback   (it goes on where it stopped)"
	}
	active, err := filepath.EvalSymlinks(prefix)
	switch {
	case err != nil:
		return "", ""
	case filepath.Base(active) == mark.To:
		return "the last install of a kit did not finish: " + mark.To + " is in, but not every step after the switch ran", fix
	case filepath.Base(active) == mark.From:
		return "the last install of a kit did not finish: nothing was switched, " + mark.From + " is still the active kit", fix
	}
	return "", ""
}
