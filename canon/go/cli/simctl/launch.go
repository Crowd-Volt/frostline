package simctl

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// launch starts an app that install has added, on a phone that is booted, and prints `bundle: pid`.
func (s *simctl) launch(ctx context.Context, args []string) int {
	for len(args) > 0 && strings.HasPrefix(args[0], "-") {
		if args[0] != "--terminate-running-process" { // what a launch does here anyway
			return s.fail(exitRefused, "simctl launch "+args[0]+" is not done here: what the app prints is in frostline logs --app-stdout")
		}
		args = args[1:]
	}
	if len(args) < 2 {
		return s.usage("launch", "Missing or wrong arguments")
	}
	if len(args) > 2 {
		return s.fail(exitRefused, "simctl launch takes no arguments for the app here: use frostline up --app-arg")
	}
	d, code := s.running(ctx, args[0])
	if d == nil {
		return code
	}
	if !d.ours {
		return s.fail(exitRefused, "simctl launch: this phone was started by frostline up, and launch ends what runs on it: start one with simctl boot")
	}
	var apps struct {
		Apps []struct {
			Name   string `json:"up"`
			Bundle string `json:"bundle_id"`
		} `json:"apps"`
	}
	if ok, code := s.ask(ctx, &apps, "app", "list"); !ok {
		return code
	}
	for _, app := range apps.Apps {
		if app.Bundle != args[1] {
			continue
		}
		if code, answer := s.Call(ctx, d.name, "down"); code != 0 { // a phone has one app at a time; what it saved stays
			return s.failed("launch", code, answer)
		}
		if code := s.up(ctx, d, app.Name, "launch"); code != 0 {
			return code
		}
		code, answer := s.Call(ctx, d.name, "status")
		var said struct {
			PID int `json:"app_pid"`
		}
		if err := json.Unmarshal(answer, &said); code != 0 || err != nil || said.PID == 0 {
			return s.fail(1, "simctl launch: "+args[1]+" was started and runs no more: frostline --device "+d.name+" logs")
		}
		_, _ = fmt.Fprintf(s.Stdout, "%s: %d\n", args[1], said.PID)
		return 0
	}
	return s.fail(4, fmt.Sprintf("An error was encountered processing the command (domain=FBSOpenApplicationServiceErrorDomain, code=4):\nSimulator device failed to launch %s.\n"+
		"Underlying error (domain=FBSOpenApplicationServiceErrorDomain, code=4):\n\tThe request to open \"%s\" failed.", args[1], args[1]))
}

// io writes a picture of the screen; the other words of `simctl io` are refused.
func (s *simctl) io(ctx context.Context, args []string) int {
	if len(args) < 2 {
		return s.usage("io", "Missing or wrong arguments")
	}
	if args[1] != "screenshot" {
		return s.fail(exitRefused, "simctl io "+args[1]+" is not done here: a film of the screen is frostline record")
	}
	file, display := "", false
	for _, a := range args[2:] {
		option, value, _ := strings.Cut(a, "=")
		switch {
		case option == "--type" && strings.EqualFold(value, "png"), option == "--mask" && (value == "ignored" || value == "alpha" || value == "black"):
		case option == "--type" || option == "--mask":
			return s.fail(exitRefused, "simctl io screenshot "+a+" is not done here: pictures are PNG files")
		case option == "--display":
			display = true
		case strings.HasPrefix(a, "-") && a != "-" || file != "":
			return s.usage("io", "Unknown argument: "+a)
		default:
			file = a
		}
	}
	if file == "" {
		return s.usage("io", "Missing file")
	}
	d, code := s.running(ctx, args[0])
	if d == nil {
		return code
	}
	path := s.absolute(file)
	if file == "-" {
		folder, err := os.MkdirTemp("", "frostline-simctl-")
		if err != nil {
			return s.fail(1, err.Error())
		}
		defer func() { _ = os.RemoveAll(folder) }()
		path = filepath.Join(folder, "screen.png")
	} else if info, err := os.Stat(filepath.Dir(path)); err != nil || !info.IsDir() {
		return s.fail(4, fmt.Sprintf("An error was encountered processing the command (domain=NSCocoaErrorDomain, code=4):\nThe folder “%s” doesn’t exist.\nThe folder doesn’t exist.\n"+
			"Underlying error (domain=NSPOSIXErrorDomain, code=2):\n\tThe operation couldn’t be completed. No such file or directory\n\tNo such file or directory", filepath.Base(path)))
	}
	if code, answer := s.Call(ctx, d.name, "look", "--image", "--out", path); code != 0 {
		return s.failed("io screenshot", code, answer)
	}
	if !display {
		_, _ = fmt.Fprintf(s.Stderr, "Note: No display specified. Defaulting to display: %s (screenID: 1, name: LCD)\n", udid("display "+d.name))
	}
	if file == "-" {
		picture, err := os.Open(path) // #nosec G304 -- the file that was made just now
		if err != nil {
			return s.fail(1, err.Error())
		}
		defer func() { _ = picture.Close() }()
		_, _ = io.Copy(s.Stdout, picture)
		return 0
	}
	_, _ = fmt.Fprintf(s.Stderr, "Detected file type from extension: %s\nWrote screenshot to: %s\n", strings.ToUpper(strings.TrimPrefix(filepath.Ext(path), ".")), path)
	return 0
}
