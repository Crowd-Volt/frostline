package main

import (
	"regexp"
	"strings"
)

const runLocally = "Run it yourself on your machine and use `frostline forward PORT`."
const buildLocally = "Build on your machine or build service, then upload the app with `frostline add PATH`."

func removedCommand(argv []string) string {
	if len(argv) == 0 {
		return ""
	}
	flags := make(map[string]bool)
	for _, token := range argv[1:] {
		flag, _, _ := strings.Cut(token, "=")
		flags[flag] = true
	}
	switch argv[0] {
	case "svc", "job", "exec":
		return runLocally
	case "dev":
		if flags["--backend"] {
			return runLocally
		}
		return buildLocally
	case "recipe":
		return "Use `frostline flow FILE`."
	case "project", "flb":
		return buildLocally
	case "down":
		if flags["--purge"] {
			return buildLocally
		}
	case "compare":
		switch {
		case flags["--backend"]:
			return runLocally
		case flags["--base"] || flags["--head"] || flags["--repo"] || flags["--trust-source"]:
			return buildLocally
		case flags["--recipe"]:
			return "Use `frostline compare --flow FILE`."
		}
	case "wait":
		condition := flagValue(argv[1:], "--for")
		if condition == "job" || strings.HasPrefix(condition, "job:") {
			return runLocally
		}
	case "net":
		if len(argv) > 1 && argv[1] == "probe" && (flags["--app-origin"] || flags["--project-origin"]) {
			return runLocally
		}
	}
	return ""
}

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
