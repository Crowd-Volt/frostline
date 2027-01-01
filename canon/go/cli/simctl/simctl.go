// Package simctl answers the words of Apple's `xcrun simctl` that build scripts and CI lines use, with its texts and exit codes, by commands of frostline.
package simctl

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/internal/sampler"
)

// Exit codes of Apple's simctl.
const (
	exitHelp    = 1   // no word, or one that it does not know
	exitUsage   = 117 // a known word with the wrong ones behind it
	exitDevice  = 148 // no such device
	exitState   = 149 // the device is booted already, or is not
	exitRefused = 69  // EX_UNAVAILABLE: a word of Apple's that is not done here
)

// Env is what the words need of this machine.
type Env struct {
	// Call runs one command of frostline on a device ("" for none) and is its exit code and its JSON answer.
	Call   func(ctx context.Context, device string, args ...string) (int, []byte)
	Now    func() time.Time
	Stdout io.Writer
	Stderr io.Writer
	Cwd    string
}

// words are those that are answered, with the help that Apple's prints for a wrong use.
func words() map[string]string {
	return map[string]string{
		"list":       "Usage: simctl list [-j | --json] [-v] [devices|devicetypes|runtimes|pairs] [<search term>|available]\n",
		"boot":       "Usage: simctl boot <device>\n",
		"bootstatus": "Usage: simctl bootstatus <device> [-bcd]\n",
		"install":    "Usage: simctl install <device> <path>\n",
		"launch":     "Usage: simctl launch [--terminate-running-process] <device> <app bundle identifier> [<argv 1> <argv 2> ... <argv n>]\n",
		"io":         "Usage: simctl io <device> screenshot [--type=<type>] [--display=<display>] [--mask=<policy>] <file>\n",
		"shutdown":   "Usage: simctl shutdown <device> | all\n",
		"runtime":    "Usage: simctl runtime <operation> <arguments>\n",
	}
}

// others are Apple's further words, and what does the same here.
func others() map[string]string {
	return map[string]string{
		"addmedia": "frostline device media", "appinfo": "frostline app list", "clone": "frostline fork", "create": "", "delete": "", "diagnose": "frostline report",
		"erase": "frostline state clear --all", "get_app_container": "", "getenv": "", "icloud_sync": "", "install_app_data": "frostline state restore", "keychain": "",
		"listapps": "frostline app list", "location": "frostline device location", "logverbose": "frostline logs", "notify_post": "", "openurl": "frostline device open-url",
		"pair": "", "pair_activate": "", "pbcopy": "frostline device clipboard", "pbpaste": "frostline device clipboard", "pbsync": "", "privacy": "frostline device privacy",
		"push": "frostline device push", "rename": "", "spawn": "frostline device spawn", "status_bar": "frostline up --status-bar-time",
		"terminate": "frostline down", "ui": "frostline device appearance", "uninstall": "frostline app remove", "unpair": "", "upgrade": "",
	}
}

// startWait is the most that bootstatus waits for a phone that another command starts.
const startWait = 5 * time.Minute

type simctl struct {
	*Env
}

// Run is the exit code of `simctl ARGS`.
func Run(ctx context.Context, args []string, env *Env) int {
	s := &simctl{env}
	if len(args) == 0 || strings.HasPrefix(args[0], "-") || args[0] == "help" {
		return s.help("")
	}
	do := map[string]func(context.Context, []string) int{"list": s.list, "boot": s.boot, "bootstatus": s.bootstatus, "install": s.install, "launch": s.launch, "io": s.io, "shutdown": s.shutdown, "runtime": s.runtime}[args[0]]
	if do != nil {
		return do(ctx, args[1:])
	}
	here, known := others()[args[0]]
	if !known {
		return s.help("Unrecognized subcommand: " + args[0] + "\n")
	}
	said := "simctl " + args[0] + " is not done here"
	if here != "" {
		said += ": use " + here
	}
	return s.fail(exitRefused, said)
}

func (s *simctl) help(why string) int {
	_, _ = io.WriteString(s.Stderr, why)
	_, _ = io.WriteString(s.Stdout, "usage: simctl [--set <path>] [--profiles <path>] <subcommand> ...\n       simctl help [subcommand]\nCommand line utility to control the Simulator\n\nSubcommands that Frostline answers:\n")
	all := words()
	for _, word := range slices.Sorted(mapKeys(all)) {
		_, _ = fmt.Fprintf(s.Stdout, "\t%-12s%s", word, strings.TrimPrefix(all[word], "Usage: simctl "))
	}
	return exitHelp
}

func (s *simctl) fail(code int, text string) int {
	_, _ = fmt.Fprintln(s.Stderr, text)
	return code
}

func (s *simctl) usage(word, why string) int {
	return s.fail(exitUsage, why+"\n"+strings.TrimSuffix(words()[word], "\n"))
}

// simError is Apple's text for a state error (code 405) of its simulator service.
func (s *simctl) simError(text string) int {
	const code = 405
	return s.fail(code&0xff, fmt.Sprintf("An error was encountered processing the command (domain=com.apple.CoreSimulator.SimError, code=%d):\n%s", code, text))
}

// failed passes on why a command of frostline did not do it.
func (s *simctl) failed(word string, code int, answer []byte) int {
	var said struct {
		Message string `json:"message"`
		Error   string `json:"error"`
	}
	_ = json.Unmarshal(answer, &said)
	if said.Message == "" {
		said.Message = said.Error
	}
	if said.Message == "" {
		said.Message = fmt.Sprintf("frostline ended with status %d and gave no reason; frostline status may say more", code)
	}
	return s.fail(max(code, 1), "simctl "+word+": "+strings.TrimSpace(said.Message))
}

// find is the device that NAME says, or the exit code after Apple's text. "booted" and the name of a phone type mean the phones that these words start;
// one of other work has to be named by its UDID.
func (s *simctl) find(ctx context.Context, name, what string) (*device, int) {
	all, code := s.devices(ctx)
	if all == nil {
		return nil, code
	}
	if name == "booted" {
		for i := range all {
			if all[i].state == booted && all[i].ours {
				return &all[i], 0
			}
		}
		return nil, s.fail(exitDevice, "No devices are booted.")
	}
	var named []*device
	for i := range all {
		if strings.EqualFold(all[i].udid, name) {
			return &all[i], 0
		}
		if name != "" && all[i].kind.Name == name && all[i].ours {
			named = append(named, &all[i])
		}
	}
	if len(named) == 0 {
		return nil, s.fail(exitDevice, "Invalid "+what+": "+name)
	}
	// Several iOS have a phone of this name: the one that is booted, else the one of the iOS that Frostline takes by itself.
	for _, d := range named {
		if d.state == booted {
			return d, 0
		}
	}
	return named[0], 0
}

func (s *simctl) boot(ctx context.Context, args []string) int {
	if len(args) != 1 {
		return s.usage("boot", "Missing or wrong arguments")
	}
	d, code := s.find(ctx, args[0], "device or device pair")
	if d == nil {
		return code
	}
	if d.state != shutdown {
		return s.simError("Unable to boot device in current state: " + d.state)
	}
	return s.up(ctx, d, "settings", "boot")
}

// up brings the phone of D up with APP, for the word of Apple's that asked for it.
func (s *simctl) up(ctx context.Context, d *device, app, word string) int {
	words := []string{"up", app, "--dev", "--minutes", "1440", "--device-type", d.kind.ID}
	if d.runtime.chosen {
		words = append(words, "--runtime", d.runtime.version)
	}
	if code, answer := s.Call(ctx, d.name, words...); code != 0 {
		return s.failed(word, code, answer)
	}
	return 0
}

func (s *simctl) bootstatus(ctx context.Context, args []string) int {
	if len(args) == 0 {
		return s.fail(exitDevice, "Missing device")
	}
	boots := false
	for _, a := range args[1:] {
		if !strings.HasPrefix(a, "-") || strings.Trim(a, "-bcd") != "" {
			return s.usage("bootstatus", "Unknown option: "+a)
		}
		boots = boots || strings.Contains(a, "b")
	}
	began := s.Now()
	d, code := s.find(ctx, args[0], "device")
	if d == nil {
		return code
	}
	if d.state == shutdown && !boots {
		return s.simError("Unable to wait for boot in current state: " + d.state)
	}
	_, _ = fmt.Fprintf(s.Stdout, "Monitoring boot status for %s (%s).\n", d.kind.Name, d.udid)
	if d.state == booted {
		_, _ = fmt.Fprintln(s.Stdout, "Device already booted, nothing to do.")
		return 0
	}
	s.step(0, "NO", began, "Booting")
	if d.state == shutdown {
		if code = s.up(ctx, d, "settings", "boot"); code != 0 {
			return code
		}
	} else if code = s.starting(ctx, d); code != 0 {
		return code
	}
	s.step(4294967295, "YES", began, "Finished")
	return 0
}

func (s *simctl) step(number uint32, ended string, began time.Time, text string) {
	now := s.Now()
	seconds := int(now.Sub(began).Seconds())
	_, _ = fmt.Fprintf(s.Stdout, "[%s] Status=%d, isTerminal=%s, Elapsed=%02d:%02d.\n\t%s\n\n", now.UTC().Format("2006-01-02 15:04:05 +0000"), number, ended, seconds/60, seconds%60, text)
}

// starting waits for a phone that somebody else brings up at this moment.
func (s *simctl) starting(ctx context.Context, d *device) int {
	ctx, stop := context.WithTimeout(ctx, startWait)
	defer stop()
	ended, code := false, 0
	err := sampler.Until(ctx, sampler.Retry, 500*time.Millisecond, func(ctx context.Context) (bool, error) {
		var all []device
		if all, code = s.devices(ctx); all == nil {
			return true, nil
		}
		at := slices.IndexFunc(all, func(one device) bool { return one.udid == d.udid })
		ended = at < 0 || all[at].state == shutdown
		return ended || all[at].state == booted, nil
	})
	switch {
	case err != nil:
		return s.fail(1, "simctl bootstatus: the device is not up yet: "+err.Error())
	case ended:
		return s.fail(1, "simctl bootstatus: the device ended while it started")
	}
	return code
}

func (s *simctl) shutdown(ctx context.Context, args []string) int {
	if len(args) != 1 {
		return s.usage("shutdown", "Missing or wrong arguments")
	}
	if args[0] == "all" {
		all, code := s.devices(ctx)
		if all == nil {
			return code
		}
		for i := range all {
			if all[i].state != shutdown && all[i].ours { // a phone that frostline up started belongs to other work
				if code, answer := s.Call(ctx, all[i].name, "down"); code != 0 {
					return s.failed("shutdown", code, answer)
				}
			}
		}
		return 0
	}
	d, code := s.find(ctx, args[0], "device")
	if d == nil {
		return code
	}
	if d.state == shutdown {
		return s.simError("Unable to shutdown device in current state: " + d.state)
	}
	if code, answer := s.Call(ctx, d.name, "down"); code != 0 {
		return s.failed("shutdown", code, answer)
	}
	return 0
}

// running is the device NAME when it is booted, else the exit code after Apple's text for WORD.
func (s *simctl) running(ctx context.Context, name string) (*device, int) {
	d, code := s.find(ctx, name, "device")
	if d != nil && d.state != booted {
		return nil, s.simError("Unable to lookup in current state: " + d.state)
	}
	return d, code
}

func (s *simctl) install(ctx context.Context, args []string) int {
	if len(args) != 2 {
		return s.usage("install", "Missing or wrong arguments")
	}
	d, code := s.running(ctx, args[0])
	if d == nil {
		return code
	}
	path := s.absolute(args[1])
	if _, err := os.Stat(path); err != nil {
		return s.fail(2, "An error was encountered processing the command (domain=NSPOSIXErrorDomain, code=2):\nThe operation couldn’t be completed. No such file or directory\nNo such file or directory")
	}
	if code, answer := s.Call(ctx, "", "app", "add", path, "--no-warm"); code != 0 {
		return s.failed("install", code, answer)
	}
	return 0
}

func (s *simctl) absolute(path string) string {
	if filepath.IsAbs(path) {
		return filepath.Clean(path)
	}
	return filepath.Join(s.Cwd, path)
}

func mapKeys[V any](m map[string]V) func(func(string) bool) {
	return func(yield func(string) bool) {
		for k := range m {
			if !yield(k) {
				return
			}
		}
	}
}
