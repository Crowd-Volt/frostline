// Package suite runs a folder of Maestro flows on several of the caller's devices: `frostline test flow DIR --devices N`. It is a
// workflow of the front, built from the ordinary verbs (up, test flow FILE, down) run as the caller, so it works the same through a
// context as on the box. Devices come up at once, and each runs flows as soon as its own up is done, while the others still come
// up; the flows run in parallel, the longest first, each on the device that frees first. It
// writes one JUnit file, summary.json and summary.txt, and exits as one flow does: 0 all passed, 11 a flow failed.
package suite

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/domain/nextstep"
)

// MaxDevices is how many devices one suite brings up. Eight because an 8-vCPU, 32 GB box ran a full suite on 8 devices:
// 42 flows, 7 of 7 runs green, ~380 s against ~510 s on 4 (devices come up at once). The box itself still admits at
// most one device per CPU within its memory (device_budget).
const MaxDevices = 8

// Options is one suite call.
type Options struct {
	Dir     string // the suite folder, absolute
	App     string // the added app each device runs
	Config  string // the Maestro workspace config (FOLDER/config.yaml when it exists)
	Output  string // where junit.xml, summary.json, summary.txt and each flow's folder go
	Timings string // a previous run's summary.json
	// IncludeTags and ExcludeTags are added to the config's.
	IncludeTags, ExcludeTags []string
	Pins                     []string // flows that run one after another, on the first healthy device
	Notes                    []string // what the config asks for and a suite does not do; Select writes them, the run says them
	Pass                     []string // flags every flow call gets as given (--strict, -e, --env-file, ...)
	Up                       []string // --device-type and --runtime, as given: what each device is started as
	Devices                  int
	DryRun                   bool
	// AdoptUp: a device that is already up and ready is moved to the app's new build (relaunch --app, else down and up) instead of
	// being refused as busy. Off unless asked: nothing tells a device this job started apart from one another job of the same
	// account is using.
	AdoptUp bool
}

// Error is a suite call that cannot start, with its exit code (2: usage).
type Error struct {
	Kind, Message string
	Next          nextstep.Step
	Code          int
}

func usage(format string, a ...any) *Error {
	return &Error{Kind: "usage", Message: fmt.Sprintf(format, a...), Next: nextstep.Help("test flow"), Code: 2}
}

// The flags of `test flow` (canon/stack/tools/verbs.json): which take a value, and which a suite passes to every flow.
var (
	valued = map[string]bool{"--output": true, "--failure-as": true, "--flow-root": true, "--app": true, "--status-bar-time": true,
		"--secrets": true, "--variant": true, "--env": true, "--env-file": true, "--app-id": true, "--deadline": true, "--devices": true,
		"--config": true, "--include-tags": true, "--exclude-tags": true, "--pin": true, "--timings": true, "--device-type": true, "--runtime": true}
	switches = map[string]bool{"--dry-run": true, "--observe": true, "--strict": true, "--live": true, "--no-fixtures": true, "--help": true,
		"--adopt-up": true}
	passed = map[string]bool{"--status-bar-time": true, "--variant": true, "--env": true, "--env-file": true, "--app-id": true,
		"--deadline": true, "--strict": true}
	suiteOnly = []string{"--devices", "--config", "--include-tags", "--exclude-tags", "--pin", "--timings", "--adopt-up", "--device-type", "--runtime"}
	// inFull are the flags that no shorter word means: --dev was --devices before --device-type came.
	inFull     = map[string]bool{"--device-type": true, "--runtime": true}
	notInSuite = map[string]string{"--failure-as": "each flow's picture is in its folder under --output", "--flow-root": "the suite folder is every flow's root",
		"--secrets": "a YAML flow takes --env-file", "--live": "--live is for .json flows", "--no-fixtures": "--no-fixtures is for .json flows",
		"--observe": "--observe is for one flow"}
)

// long is the full name of a flag as argparse reads it: -e is --env, -h is --help, and a unique prefix of a long flag is that flag.
func long(word string) (string, bool) {
	switch word {
	case "-e":
		return "--env", true
	case "-h":
		return "--help", true
	}
	if valued[word] || switches[word] {
		return word, true
	}
	if !strings.HasPrefix(word, "--") {
		return "", false
	}
	found := ""
	for _, table := range []map[string]bool{valued, switches} {
		for name := range table {
			if strings.HasPrefix(name, word) && !inFull[name] {
				if found != "" {
					return "", false
				}
				found = name
			}
		}
	}
	return found, found != ""
}

// Parse reads the words after `test flow`. It reports whether they ask for a suite: the positional is a folder, or a suite-only
// flag is given. Anything else (a flow file, help) is not a suite and goes to the box as it always did.
func Parse(words []string, cwd string) (Options, bool, *Error) {
	type given struct{ name, value string }
	var flags []given
	var positionals []string
	for i := 0; i < len(words); i++ {
		word := words[i]
		if word == "--" {
			positionals = append(positionals, words[i+1:]...)
			break
		}
		if !strings.HasPrefix(word, "-") || word == "-" {
			positionals = append(positionals, word)
			continue
		}
		name, value, inline := strings.Cut(word, "=")
		full, ok := long(name)
		if !ok {
			flags = append(flags, given{name: word})
			continue
		}
		if full == "--help" {
			return Options{}, false, nil
		}
		if valued[full] && !inline {
			if i+1 >= len(words) {
				flags = append(flags, given{name: full, value: "\x00"})
				continue
			}
			i++
			value = words[i]
		}
		flags = append(flags, given{name: full, value: value})
	}
	suite := false
	for _, f := range flags {
		for _, only := range suiteOnly {
			suite = suite || f.name == only
		}
	}
	for _, word := range positionals {
		if info, err := os.Stat(absolute(word, cwd)); err == nil && info.IsDir() {
			suite = true
		}
	}
	if !suite {
		return Options{}, false, nil
	}
	for _, f := range flags {
		if !valued[f.name] && !switches[f.name] {
			return Options{}, true, usage("unrecognized argument for a suite: %s", f.name)
		}
	}
	if len(positionals) != 1 {
		return Options{}, true, usage("a suite takes one folder: frostline test flow DIR --devices N")
	}
	o := Options{Dir: absolute(positionals[0], cwd), Devices: 1}
	if info, err := os.Stat(o.Dir); err != nil || !info.IsDir() {
		return Options{}, true, usage("--devices, --config, --include-tags, --exclude-tags, --pin, --timings, --adopt-up, --device-type and --runtime run a folder of flows; %s is not a folder. "+
			"One flow runs on the device that is up: frostline up takes --device-type and --runtime", positionals[0])
	}
	for _, f := range flags {
		if f.value == "\x00" {
			return Options{}, true, usage("%s takes a value", f.name)
		}
		if why, refused := notInSuite[f.name]; refused {
			return Options{}, true, usage("%s is not for a suite: %s", f.name, why)
		}
		switch {
		case f.name == "--devices":
			n, err := strconv.Atoi(f.value)
			if err != nil || n < 1 || n > MaxDevices {
				return Options{}, true, usage("--devices takes 1 to %d (devices of one suite; the box admits fewer when it is short of CPUs or memory)", MaxDevices)
			}
			o.Devices = n
		case f.name == "--app":
			o.App = f.value
		case f.name == "--config":
			o.Config = absolute(f.value, cwd)
		case f.name == "--output":
			o.Output = absolute(f.value, cwd)
		case f.name == "--timings":
			o.Timings = absolute(f.value, cwd)
		case f.name == "--include-tags" || f.name == "--exclude-tags":
			list := &o.IncludeTags
			if f.name == "--exclude-tags" {
				list = &o.ExcludeTags
			}
			before := len(*list)
			for _, tag := range strings.Split(f.value, ",") {
				if tag = strings.TrimSpace(tag); tag != "" {
					*list = append(*list, tag)
				}
			}
			if len(*list) == before {
				return Options{}, true, usage("%s takes one or more tags: %s smoke,login", f.name, f.name)
			}
		case f.name == "--pin":
			o.Pins = append(o.Pins, f.value)
		case f.name == "--device-type" || f.name == "--runtime":
			o.Up = append(o.Up, f.name, f.value)
		case f.name == "--dry-run":
			o.DryRun = true
		case f.name == "--adopt-up":
			o.AdoptUp = true
		case passed[f.name] && switches[f.name]:
			o.Pass = append(o.Pass, f.name)
		case f.name == "--env-file":
			o.Pass = append(o.Pass, f.name, absolute(f.value, cwd))
		case passed[f.name]:
			o.Pass = append(o.Pass, f.name, f.value)
		}
	}
	if o.App == "" && !o.DryRun {
		return Options{}, true, usage("a suite needs --app NAME (an added app: frostline app list): each device runs it")
	}
	if o.Config == "" {
		for _, name := range []string{"config.yaml", "config.yml"} {
			if info, err := os.Stat(filepath.Join(o.Dir, name)); err == nil && info.Mode().IsRegular() {
				o.Config = filepath.Join(o.Dir, name)
				break
			}
		}
	}
	return o, true, nil
}

func absolute(path, cwd string) string {
	if path == "" || filepath.IsAbs(path) {
		return filepath.Clean(path)
	}
	return filepath.Join(cwd, path)
}
