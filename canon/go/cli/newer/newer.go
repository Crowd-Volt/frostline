// Package newer says that a newer release of Frostline is out.
package newer

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// release is what canon/stack/tools/frostline_newer.py found at its daily look.
type release struct {
	Kit string `json:"kit"`
	Tag string `json:"tag"`
}

const (
	foundFile = "newer-release.json"
	saidFile  = "newer-release.said"
	every     = 24 * time.Hour
)

var (
	releasedKit = regexp.MustCompile(`canon([0-9]{1,9}(?:\.[0-9]{1,9}){1,3})`) // as frostline_update.py RELEASE_RE
	kitVersion  = regexp.MustCompile(`^[0-9]{1,9}(\.[0-9]{1,9}){1,3}$`)
	releaseTag  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)
)

// Say says once a day, after a phone came up, that a newer release than the one in the kit folder is out. It only says it: an
// update needs every phone of the machine down, so a person decides when. Whatever goes wrong here is silent: the phone is up.
func Say(stderr io.Writer, state, kit string) { say(stderr, state, kit, time.Now()) }

func say(stderr io.Writer, state, kit string, now time.Time) {
	raw, err := readHostFile(filepath.Join(state, foundFile))
	if err != nil {
		return
	}
	var found release
	have := kitRelease(kit)
	if json.Unmarshal(raw, &found) != nil || !kitVersion.MatchString(found.Kit) || have == "" || !laterVersion(found.Kit, have) {
		return // damaged, or the machine was updated after the look
	}
	said := filepath.Join(state, saidFile)
	if at, err := os.Stat(said); err == nil && now.Sub(at.ModTime()) < every {
		return
	}
	if os.WriteFile(said, nil, 0o600) != nil || os.Chtimes(said, now, now) != nil {
		return // it would be said at every start
	}
	name := "kit " + found.Kit
	if releaseTag.MatchString(found.Tag) && found.Tag != "-" {
		name = "release " + found.Tag + " (kit " + found.Kit + ")"
	}
	_, _ = fmt.Fprintf(stderr, "frostline: %s is out, and this machine has kit %s. When no phone is in use: frostline update\n", name, have)
}

// readHostFile reads one of this machine's two files: what the daily look wrote into the account's state folder, and the installed kit's record.
func readHostFile(path string) ([]byte, error) {
	return os.ReadFile(path) //nolint:gosec // both names are fixed, in folders that no phone writes
}

// kitRelease is the release of an installed kit ("4.41.0"), empty for a kit that is none (a contributor's).
func kitRelease(kit string) string {
	raw, err := readHostFile(filepath.Join(kit, "stack", "KIT-FILES.json"))
	if err != nil {
		return ""
	}
	var files struct {
		Release string `json:"release"`
	}
	if json.Unmarshal(raw, &files) != nil {
		return ""
	}
	if m := releasedKit.FindStringSubmatch(files.Release); m != nil {
		return m[1]
	}
	return ""
}

// laterVersion reports whether a is a later version than b, number by number (both match kitVersion).
func laterVersion(a, b string) bool {
	x, y := strings.Split(a, "."), strings.Split(b, ".")
	for i := range min(len(x), len(y)) {
		m, _ := strconv.Atoi(x[i])
		n, _ := strconv.Atoi(y[i])
		if m != n {
			return m > n
		}
	}
	return len(x) > len(y)
}
