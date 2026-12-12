package lifecycleverbs

import (
	"slices"
	"strings"
)

// systemKeyboard is the system keyboard's entry in AppleKeyboards: the device's first keyboard when the list is not set yet.
const systemKeyboard = "en_US@sw=QWERTY;hw=Automatic"

// keyboardID is a bundle id the preference can hold as it is: letters, digits, '.', '-' and '_', no leading dot, at most 255 bytes.
func keyboardID(s string) bool {
	if s == "" || len(s) > 255 || s[0] == '.' {
		return false
	}
	for _, r := range s {
		if (r < 'a' || r > 'z') && (r < 'A' || r > 'Z') && (r < '0' || r > '9') && r != '.' && r != '-' && r != '_' {
			return false
		}
	}
	return true
}

// parseRegistered reads `pluginkit -m -p com.apple.keyboard-service`: one extension a line, "ID(VERSION)" after pluginkit's
// election marks (+ - ! = ?). Lines that are not a plain id are skipped. The ids come back sorted, once each.
func parseRegistered(text string) []string {
	var ids []string
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimLeft(line, " \t+-!=?")
		id, _, _ := strings.Cut(line, "(")
		if id = strings.TrimSpace(id); keyboardID(id) {
			ids = append(ids, id)
		}
	}
	slices.Sort(ids)
	return slices.Compact(ids)
}

// parseKeyboards reads `defaults read -g AppleKeyboards`: an old-style plist array, one quoted or bare string a line. found is false
// when the preference is not set (defaults prints nothing on stdout for a missing key) or the text is not that shape.
func parseKeyboards(text string) (list []string, found bool) {
	text = strings.TrimSpace(text)
	if !strings.HasPrefix(text, "(") || !strings.HasSuffix(text, ")") {
		return nil, false
	}
	for _, line := range strings.Split(strings.TrimSuffix(strings.TrimPrefix(text, "("), ")"), "\n") {
		item := strings.TrimSuffix(strings.TrimSpace(line), ",")
		if item == "" {
			continue
		}
		if len(item) > 256 || strings.ContainsFunc(item, func(r rune) bool { return r < ' ' || r == 0x7f }) {
			return nil, false // the device prints names; anything else is no list
		}
		if strings.HasPrefix(item, `"`) {
			if len(item) < 2 || !strings.HasSuffix(item, `"`) || strings.ContainsAny(item[1:len(item)-1], `"\`) {
				return nil, false
			}
			item = item[1 : len(item)-1]
		}
		list = append(list, item)
	}
	return list, true
}

// withKeyboard is list with id enabled (added last) or not (removed); an unset list starts as the system keyboard alone.
func withKeyboard(list []string, set bool, id string, enable bool) []string {
	if !set {
		list = []string{systemKeyboard}
	}
	out := slices.DeleteFunc(slices.Clone(list), func(s string) bool { return s == id })
	if enable {
		out = append(out, id)
	}
	return out
}
