package main

import (
	"regexp"
	"slices"
	"strings"
)

const runLocally = "Run it yourself on your machine and use `frostline forward PORT`."
const buildLocally = "Build on your machine or build service, then upload the app with `frostline add PATH`."

// A packager belongs to `frostline rn`: the launch and registration options that used to take one name it.
const rnUp = "Use `frostline rn up APP --port PORT`."
const addThenRNUp = "Use `frostline add PATH`, then `frostline rn up APP --port PORT`."

const nameTheDevice = "Name the device on each call with `--device NAME`, or `export FROSTLINE_DEVICE=NAME`; `frostline mcp` still gives each connection its own device."

const lookThenTap = "Use `frostline look --only buttons`, then `frostline tap REF`."

// replaced maps a removed verb to the command that does its job now.
var replaced = map[string]string{
	"recipe":     "Use `frostline flow FILE`.",
	"use":        nameTheDevice,
	"session":    nameTheDevice,
	"explore":    "Walk the app from a script: `frostline run check.ts` (d.look, d.tap).",
	"strip":      "Use `frostline record DIR --seconds N --strip`.",
	"capture":    "Drive the app while `frostline record DIR --seconds N --video` runs.",
	"locate":     lookThenTap,
	"wait-home":  "Use `frostline wait --for first-ui`.",
	"do":         "Save the steps as a file: `frostline run check.ts` or `frostline flow FILE.yaml`.",
	"double-tap": "Use `frostline tap X Y --count 2`.",
	"hold":       "Press and hold: `frostline tap X Y --hold MS`. Drag after a hold: `frostline swipe X1 Y1 X2 Y2 MS --hold MS`.",
	"client":     "On the box run `sudo frostline team add NAME` (a team box); on the laptop run the install line it prints, which runs `frostline login INVITE`.",
}

func removedCommand(argv []string) string {
	if len(argv) == 0 {
		return ""
	}
	if text, ok := replaced[argv[0]]; ok {
		return text
	}
	flags := make(map[string]bool)
	for _, token := range argv[1:] {
		flag, _, _ := strings.Cut(token, "=")
		flags[flag] = true
	}
	own := argv[1:] // the words before `--`: what follows belongs to the app
	if end := slices.Index(own, "--"); end >= 0 {
		own = own[:end]
	}
	packager := func(names ...string) bool {
		return slices.ContainsFunc(own, func(token string) bool {
			flag, _, _ := strings.Cut(token, "=")
			return slices.Contains(names, flag)
		})
	}
	switch argv[0] {
	case "up":
		if packager("--metro", "--metro-url") {
			return rnUp
		}
	case "add":
		if packager("--metro-url") {
			return addThenRNUp
		}
	case "svc", "job", "exec":
		return runLocally
	case "dev":
		if flags["--backend"] {
			return runLocally
		}
		return buildLocally
	case "tap", "type":
		for _, token := range argv[1:] {
			if token == "--" {
				break
			}
			if flag, _, _ := strings.Cut(token, "="); flag == "--locate" {
				return lookThenTap
			}
		}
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
