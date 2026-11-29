package main

import (
	"regexp"
	"strings"
)

var appArgURL = regexp.MustCompile(`(?i)(?:^|=)[a-z][a-z0-9+.-]*://([^/?#]*)([^\s]*)`)

func exposesAppURL(argv []string) bool {
	if len(argv) > 0 && strings.HasPrefix(strings.ToLower(argv[0]), "https://") {
		return true
	}
	for i, token := range argv {
		if token == "--" {
			break
		}
		flag, value, inline := strings.Cut(token, "=")
		if !strings.HasPrefix(flag, "--app-a") || !isAppArgPrefix(flag) {
			continue
		}
		if !inline && i+1 < len(argv) {
			value = argv[i+1]
		}
		if parts := appArgURL.FindStringSubmatch(value); len(parts) == 3 && (strings.Contains(parts[1], "@") || strings.ContainsAny(parts[2], "?#")) {
			return true
		}
	}
	return false
}

func isAppArgPrefix(flag string) bool {
	const option = "--app-arg"
	return len(flag) <= len(option) && option[:len(flag)] == flag
}
