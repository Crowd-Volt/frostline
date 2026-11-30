package lifecycle

import (
	"errors"
	"fmt"
	"slices"
	"strings"
)

// PushPlaces is where `push-file --to PLACE` puts a file in the app's home (frostline_core.PUSH_PLACES).
var pushPlaces = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"documents": "Documents",
	"files":     "Library/Group Containers/group.com.apple.FileProvider.LocalStorage/File Provider Storage",
	"home":      "",
}

// PushMaxDepth is the deepest destination: 32 components of DEST and the place the file lands in.
const PushMaxDepth = 37

// ErrPushPath is a destination that is not a relative path inside the app's home.
var ErrPushPath = errors.New("DEST must be a relative path inside the app's home without \"..\"")

// SafePushRel is frostline_core._safe_rel: rel as a clean relative path of at most depth components, or ErrPushPath.
func SafePushRel(rel string, depth int) (string, error) {
	parts := strings.FieldsFunc(rel, func(r rune) bool { return r == '/' })
	if strings.HasPrefix(rel, "/") || len(parts) == 0 || len(parts) > depth || strings.ContainsRune(rel, 0) ||
		slices.Contains(parts, ".") || slices.Contains(parts, "..") || strings.HasPrefix(parts[0], ".frostline") {
		return "", fmt.Errorf("%w: %s", ErrPushPath, rel)
	}
	return strings.Join(parts, "/"), nil
}

// PushDestination is where each source goes in the app's home, in the order sent: place, then DEST when given (a folder when it
// ends in "/" or when several sources are sent: each source is then put in it under its own name), else the source's name.
// The error is a usage refusal in the CLI's words.
func PushDestination(names []string, dest, to string) ([]string, error) {
	place, ok := pushPlaces[to]
	if !ok {
		return nil, fmt.Errorf("--to takes documents, files or home, not %q", to)
	}
	if to == "home" && dest == "" {
		return nil, errors.New("--to home needs DEST (a path relative to the app's home)")
	}
	if len(names) == 0 {
		return nil, errors.New("nothing to push (plain files and folders only)")
	}
	if dest != "" && len(names) > 1 && !strings.HasSuffix(dest, "/") {
		return nil, errors.New("several sources: DEST must be a folder (end it with /)")
	}
	out := make([]string, 0, len(names))
	for _, name := range names {
		rel := name
		if dest != "" {
			safe, err := SafePushRel(dest, 32)
			if err != nil {
				return nil, err
			}
			rel = safe
			if strings.HasSuffix(dest, "/") || len(names) > 1 {
				rel += "/" + name
			}
		}
		if place != "" {
			rel = place + "/" + rel
		}
		full, err := SafePushRel(rel, PushMaxDepth)
		if err != nil {
			return nil, err
		}
		out = append(out, full)
	}
	return out, nil
}

// PushDataKey is frostline_core.app_data_device for a push: the key of the saved app data of a caller's device. On a team box it
// is the account, and for any device but the account's own default one the account and the device ("@bob", "@bob@bob-2");
// otherwise the device's name, "default" for the unnamed one and for `auto`.
func PushDataKey(team bool, account, device, defaultDevice string) string {
	if team && account != "" {
		if device == "" || device == defaultDevice {
			return "@" + account
		}
		return "@" + account + "@" + device
	}
	if device == "" || device == "auto" {
		return "default"
	}
	return device
}

// ShellQuote is shlex.quote.
func ShellQuote(s string) string {
	if s == "" {
		return "''"
	}
	safe := true
	for _, r := range s {
		if (r < 'a' || r > 'z') && (r < 'A' || r > 'Z') && (r < '0' || r > '9') && !strings.ContainsRune("@%+=:,./-_", r) {
			safe = false
			break
		}
	}
	if safe {
		return s
	}
	return "'" + strings.ReplaceAll(s, "'", `'"'"'`) + "'"
}
