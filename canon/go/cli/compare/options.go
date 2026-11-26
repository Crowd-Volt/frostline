// Package compare is `frostline compare`: the same flow on two builds of an app, run as the caller through the ordinary verbs
// (`up --app`, `relaunch`, `flow --observe`), with a step diff on the caller's machine. The base runs twice (a1, a2) and the head
// once (b); what differs between a1 and a2 is noise and is left out of a against b. Nothing here touches the box: a pass is a call.
//
// Exit codes (as `flow`): 0 same, every change approved, or --report-only; 41 changed; 11 the flow failed; 40 infrastructure;
// 5 the --deadline passed; 2 usage; 130 interrupted (Ctrl-C), with the passes done so far kept.
package compare

import (
	"fmt"
	"strconv"
	"strings"
)

// Verdicts of a step and of a compare.
const (
	Same         = "same"
	Changed      = "changed"
	Approved     = "approved"
	RecipeFailed = "recipe-failed"
	InfraFailed  = "infra-failed"
)

// Exit is the exit code of each verdict.
var Exit = map[string]int{Same: 0, Approved: 0, Changed: 41, RecipeFailed: 11, InfraFailed: 40}

// Error is a failure of the command itself, as opposed to a verdict: it is reported on its own and carries its exit code.
type Error struct {
	Kind    string
	Message string
	Next    string
	Code    int
}

func (e *Error) Error() string { return e.Message }

func usage(format string, args ...any) *Error {
	return &Error{Kind: "usage", Message: fmt.Sprintf(format, args...), Code: 2, Next: "frostline help compare"}
}

// Options are the words after `compare`.
type Options struct {
	BaseApp, HeadApp string
	Flow, Out        string
	Approve          string
	HeadReady        string
	Pixels           string
	Deadline         float64 // wall seconds between passes; 0 is no limit
	ReportOnly       bool
}

// field is the option a value flag sets, or nil for a word that is not one.
func (o *Options) field(flag string) *string {
	switch flag {
	case "--base-app":
		return &o.BaseApp
	case "--head-app":
		return &o.HeadApp
	case "--flow":
		return &o.Flow
	case "--out":
		return &o.Out
	case "--approve":
		return &o.Approve
	case "--pixels":
		return &o.Pixels
	case "--head-ready":
		return &o.HeadReady
	}
	return nil
}

// Parse reads the options of `compare` from the words after it.
func Parse(rest []string) (*Options, *Error) {
	o := &Options{Pixels: "measured"}
	deadline := ""
	for k := 0; k < len(rest); k++ {
		name, value, hasValue := strings.Cut(rest[k], "=")
		if name == "--report-only" && !hasValue {
			o.ReportOnly = true
			continue
		}
		target := o.field(name)
		isDeadline := name == "--deadline" || name == "--timeout"
		if target == nil && !isDeadline {
			return nil, usage("compare has no option %s", rest[k])
		}
		if !hasValue {
			k++
			if k < len(rest) {
				value = rest[k]
			}
		}
		if value == "" {
			return nil, usage("%s needs a value", name)
		}
		switch {
		case isDeadline:
			deadline = value
		case target != nil:
			*target = value
		}
	}
	if deadline != "" {
		seconds, err := strconv.ParseFloat(deadline, 64)
		if err != nil || !(seconds > 0) {
			return nil, usage("--deadline takes a number of wall seconds")
		}
		o.Deadline = seconds
	}
	if (o.BaseApp == "") != (o.HeadApp == "") {
		return nil, usage("compare needs both --base-app PATH.app and --head-app PATH.app")
	}
	if o.BaseApp == "" || o.Flow == "" {
		return nil, usage("compare needs --base-app PATH.app, --head-app PATH.app and --flow FILE.yaml")
	}
	if o.Pixels != "measured" && o.Pixels != "off" {
		return nil, usage("--pixels takes measured or off (pinned comes with the pinned clock)")
	}
	yaml := strings.HasSuffix(o.Flow, ".yaml") || strings.HasSuffix(o.Flow, ".yml")
	if strings.ContainsRune(o.Flow, 0) || strings.HasPrefix(o.Flow, "-") || !yaml {
		return nil, usage("--flow takes a .yaml or .yml flow file")
	}
	return o, nil
}

// Help is `frostline compare --help`.
const Help = `usage: frostline compare --base-app PATH.app --head-app PATH.app --flow FILE.yaml [options]

Run one flow on two simulator builds of your app and report what changed, step by step: rows that were added, removed or moved,
and the parts of the picture that differ. The base runs twice and the head once; what differs between the two base runs is noise
and is left out. It runs as you and adds no privilege; over a context the builds go up and the pictures come back as for any call.

options:
  --base-app PATH.app   base simulator .app bundle
  --head-app PATH.app   head simulator .app bundle
  --flow FILE.yaml      Maestro flow file to run on both builds
  --out DIR             where the pictures and the result go (default frostline-compare-NAME-BASE-HEAD)
  --approve FILE        a JSON or YAML list of {step, region?, labels?} a reviewer accepted: those changes report approved and do not fail
  --report-only         always exit 0; the report and result say what changed
  --pixels measured|off measured: pictures compared with the noise between the two base runs left out; off: rows only
  --head-ready TEXT     the label the head shows when it is ready, before the flow starts on the head build
  --deadline S          stop between passes after S wall seconds with error "timeout" (exit 5); --timeout is the same option

exit codes: 0 same (or every change approved, or --report-only), 41 changed, 11 the flow failed, 40 infrastructure, 5 --deadline passed,
  2 usage, 130 interrupted with Ctrl-C (the passes done so far stay in --out)

limits: the builds are not copied: the three passes run whatever is at --base-app and --head-app then, so do not rebuild while it runs.
  A file only its owner can read (mode 0600) inside a bundle or the flow's tree is left out of what goes up.

examples:
  frostline compare --base-app build/Base.app --head-app build/Head.app --flow login.yaml
`
