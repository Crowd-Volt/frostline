//go:build linux

package run

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/codemode/artifacts"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
	"frostline/codemode/takes"
	"frostline/domain/lazyre"
)

// malformedCall is a frame the prelude never sends: the guest is not using the API, so the run ends (MalformedCall).
type malformedCall struct{ message string }

func (e *malformedCall) Error() string { return e.message }

func malformed(message string) error { return &malformedCall{message: message} }

// typedArgsError is a typed d.* call with arguments it does not take: it names them and prints the declaration.
type typedArgsError struct {
	op        string
	accepted  string
	message   string
	why       string // what a script writes in the place of an option of the command line
	arguments []string
}

func (e *typedArgsError) Error() string { return e.message }

func typedArgs(op, problem string, arguments ...string) *typedArgsError {
	accepted, _ := runverbs.CallDeclaration(op)
	message := "d." + op + " " + problem
	if accepted != "" {
		message += ". Accepted: " + accepted
	}
	return &typedArgsError{op: op, accepted: accepted, message: message, arguments: arguments}
}

func (e *typedArgsError) record() map[string]any {
	out := map[string]any{}
	if len(e.arguments) > 0 {
		out["argument"] = strings.Join(e.arguments, ", ")
	}
	if e.accepted != "" {
		out["accepted"] = e.accepted
	}
	if e.why != "" {
		out["why"] = e.why
	}
	return out
}

// maxReason is how many characters of a refusal's reason the script reads: the prelude shows no more, and a command in it stays whole.
const maxReason = 400

// valueError is Python's ValueError: a refused argument, its text shown to the script.
type valueError struct{ message string }

func (e *valueError) Error() string { return e.message }

func refuse(format string, args ...any) error {
	return &valueError{message: fmt.Sprintf(format, args...)}
}

// directCall is a typed method adapted to a hand-translated device handler (Broker._typed_direct).
type directCall struct {
	args   map[string]any
	expect map[string]any
	op     string
	repeat int
}

var errorWord = lazyre.New(`^[a-z][a-z0-9-]{0,39}$`)

// handle answers one guest envelope (Broker._handle). Every envelope is charged; an invalid one and a failure that leaves the
// device unverified end the run; any other typed failure is the script's to catch.
func (b *Broker) handle(ctx context.Context, raw any, c *call) map[string]any {
	req, isObject := raw.(map[string]any)
	if isObject && req["op"] == "uncaught" {
		return b.uncaughtReport(req)
	}
	if isObject && req["op"] == "clock" {
		b.paceClock(ctx)
		args, _ := req["args"].(map[string]any)
		if _, hasArgs := req["args"]; len(req) != 2 || !hasArgs || args == nil || len(args) != 0 {
			return map[string]any{"ok": false, "error": "usage", "message": "clock takes no arguments"}
		}
		return merged(map[string]any{"ok": true}, b.budget())
	}
	b.mu.Lock()
	if b.closed {
		b.mu.Unlock()
		return map[string]any{"ok": false, "error": "run-stopped", "message": "the run is over"}
	}
	closingTake := b.activeTake != nil && isRecordStop(req)
	if b.firstFailure != nil && !closingTake {
		b.afterFailure++
		if b.afterFailure > maxAfterFailure {
			b.hangup = true
		}
		stopped := b.stopped()
		b.mu.Unlock()
		return stopped
	}
	if stop := b.memberStops[b.deviceOf(c)]; stop != nil && !closingTake {
		b.mu.Unlock()
		return map[string]any{"ok": false, "error": "run-stopped", "stopped": true, "cause": stop["error"],
			"message": fmt.Sprintf("this device stopped at call %s (%s): a failure that leaves a member unverified stops it; the other devices go on",
				pyStr(stop["id"]), pyStr(stop["error"]))}
	}
	if b.calls >= b.opts.MaxCalls {
		b.limitHit = true
		message := fmt.Sprintf("exceeded %d inner calls in one run; split the script into runs", b.opts.MaxCalls)
		limit := map[string]any{"ok": false, "error": "call-limit", "message": message,
			"limit": map[string]any{"name": "run-calls", "scope": "run", "value": b.opts.MaxCalls, "used": b.calls}}
		seq := b.calls + 1
		b.mu.Unlock()
		verb := "None"
		if isObject {
			verb = pyStr(req["op"])
		}
		b.record(c, seq, map[string]any{"call": map[string]any{"verb": clipRunes(verb, 40), "target": "", "ms": 0, "settled": nil, "ok": false},
			"error": "call-limit", "message": message}, true)
		return limit
	}
	b.calls++
	seq := b.calls
	b.mu.Unlock()
	t0 := time.Now()
	var op any
	if isObject {
		op = req["op"]
	}
	s := &step{c: c, seq: seq, t0: t0, op: op, repeat: 1}
	reply, err := b.dispatch(ctx, raw, s)
	if err != nil {
		return b.refused(s, err)
	}
	if reply != nil {
		return reply
	}
	return b.device(ctx, s)
}

// step is one charged call between its dispatch and its reply.
type step struct {
	t0         time.Time
	op         any
	c          *call
	open       func(context.Context) any // makes the call instead of the front: d.up({project})
	args       map[string]any
	expect     map[string]any
	optionFlag map[string]any
	typedPath  string
	target     string
	kind       string
	argv       []string
	seq        int
	repeat     int
}

func isRecordStop(req map[string]any) bool {
	if req == nil || len(req) != 2 || req["op"] != "record" {
		return false
	}
	args, ok := req["args"].(map[string]any)
	return ok && len(args) == 1 && args["action"] == "stop"
}

// dispatch routes one envelope: a reply when the call is answered here, nil to go on to a device call through s.argv.
func (b *Broker) dispatch(ctx context.Context, raw any, s *step) (map[string]any, error) {
	req, ok := raw.(map[string]any)
	if !ok {
		return nil, malformed("expected an operation and typed arguments")
	}
	for key := range req {
		if key != "op" && key != "args" {
			return nil, malformed("expected an operation and typed arguments")
		}
	}
	var args any = map[string]any{}
	if value, has := req["args"]; has {
		args = value
	}
	if s.c.outside != nil {
		return nil, s.c.outside
	}
	if !b.opts.Deadline.IsZero() && !s.t0.Before(b.opts.Deadline) {
		late := "the run reached its " + timeoutAdviceS(b.opts.Timeout) + " before this call"
		b.record(s.c, s.seq, map[string]any{"call": map[string]any{"verb": clipRunes(pyStr(s.op), 40), "target": "", "ms": 0, "settled": nil, "ok": false},
			"error": "timeout", "message": late}, true)
		return map[string]any{"ok": false, "error": "timeout", "message": late}, nil
	}
	switch s.op {
	case "search":
		found, err := b.search(ctx, args)
		if err != nil {
			return nil, err
		}
		return merged(map[string]any{"ok": true}, found), nil
	case "group":
		return b.groupEnvelope(ctx, args, s)
	case "each":
		return b.eachCall(ctx, args)
	case "review":
		return b.reviewCall(ctx, args)
	case "device":
		reply, err := b.typedEnvelope(ctx, args, s)
		if reply != nil || err != nil || s.open != nil {
			return reply, err
		}
		args = s.args
	}
	switch s.op {
	case "artifacts":
		return b.artifactCall(args)
	case "record":
		return b.recordCall(ctx, s, args)
	}
	return nil, b.translateStep(s, args)
}

// typedEnvelope checks d.PATH(OPTIONS) against the catalog and answers it, or leaves a direct device call in s.
func (b *Broker) typedEnvelope(ctx context.Context, raw any, s *step) (map[string]any, error) {
	envelope, ok := raw.(map[string]any)
	if !ok || len(envelope) != 2 || !hasKeys(envelope, "path", "options") {
		return nil, malformed("expected a typed device method and its options")
	}
	path, isText := envelope["path"].(string)
	spec, found := runverbs.Method(path)
	if !isText || !found || path == "record" || path == "on" || path == "when" {
		return nil, malformed("operation is not allowed by the run broker")
	}
	s.typedPath = path
	options := envelope["options"]
	args, _ := options.(map[string]any)
	if path == "gesture" && args != nil {
		if _, planText := args["plan"].(string); planText {
			return nil, typedArgs(path, "refused plan: pass the object itself, not JSON.stringify(...); a staged file is planFile")
		}
	}
	if path == "wait" && args != nil {
		if _, has := args["for"]; has {
			if refused := b.waitFor(s, args); refused != nil {
				return refused, nil
			}
		}
	}
	shape, _ := spec.Get("args")
	if shape == nil {
		return nil, malformed("operation is not allowed by the run broker")
	}
	if _, toward := args["toward"]; toward && path == "swipe" {
		shape = runverbs.TowardShape()
	}
	_, project := args["project"]
	if project = project && path == "up"; project {
		shape = runverbs.ProjectShape()
	}
	if bad, mismatched := runverbs.Mismatch(options, shape); mismatched {
		key := "options"
		if bad != "" {
			key = runverbs.ShownKey(bad)
		}
		problem, instead := "refused "+key, ""
		if cliOnly, ok := spec.Object("cli_only_flags"); ok {
			if why := cliOnly.Text("--" + runverbs.FlagName(firstOf(bad, "-"))); why != "" {
				instead = "CLI only: " + why
				problem += " (" + instead + ")"
			}
		}
		refused := typedArgs(path, problem, key)
		refused.why = instead
		return nil, refused
	}
	if project {
		return b.openProject(s, args), nil
	}
	if path == "wait" {
		_, hasMS := args["ms"]
		_, hasStill := args["still"]
		if hasMS && !hasStill {
			return b.appPause(ctx, s, args)
		}
	}
	var direct *directCall
	_, hasDirect := spec.Get("direct")
	if _, hasCustom := spec.Get("custom"); hasDirect || hasCustom {
		var err error
		if direct, err = typedDirect(spec, args); err != nil {
			return nil, err
		}
	}
	if direct == nil {
		return b.typedCall(ctx, s, path, spec, args)
	}
	s.op, s.repeat, s.expect = direct.op, direct.repeat, direct.expect
	s.args, s.optionFlag = directOptions(spec, direct.op, direct.args)
	flags := s.optionFlag
	if direct.op == "net_probe" {
		if _, has := flags["contains"]; has && !b.containsRoom() {
			return b.reject(s.c, direct.op, s.seq, s.t0, fmt.Sprintf("a run may make at most %d net probe calls with contains; start another run", maxContainsProbes),
				"budget", boolp(false), false, nil), nil
		}
	}
	return nil, nil //nolint:nilnil // no reply yet: the direct device call left in s is made next
}

func hasKeys(m map[string]any, keys ...string) bool {
	for _, k := range keys {
		if _, has := m[k]; !has {
			return false
		}
	}
	return true
}

func (b *Broker) containsRoom() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.probes++
	return b.probes <= maxContainsProbes
}

// translateStep fills s with the device call's argv (Broker._translate plus the catalog options, settle, count and expect).
func (b *Broker) translateStep(s *step, raw any) error {
	op, isText := s.op.(string)
	argv, target, kind, err := b.translate(s, op, isText, raw)
	if err != nil {
		return err
	}
	args, _ := raw.(map[string]any)
	s.args = args
	if len(s.optionFlag) > 0 { // the catalog's options past the hand translation, checked as the op's route checks them
		route, known := runverbs.RouteNamed(strings.ReplaceAll(op, "_", "-"))
		if !known || route == nil {
			return malformed("operation is not allowed by the run broker")
		}
		root, rootErr := runverbs.ArtifactRoot(b.opts.Token, b.opts.State)
		if rootErr != nil {
			return rootErr
		}
		opts, tail, flagErr := flagArgv(op, route, s.optionFlag, b.area(root), b.opts.Token)
		if flagErr != nil {
			return flagErr
		}
		n := min(len(route.CLI), len(argv))
		argv = slices.Concat(argv[:n], opts, argv[n:], tail)
	}
	if (op == "tap" || op == "type" || op == "swipe" || op == "key") && runjson.Truthy(args["settle"]) {
		argv = slices.Concat([]string{argv[0], "--settle"}, argv[1:])
	}
	if s.repeat == 2 && op == "tap" && (has(args, "ref") || has(args, "x")) {
		argv, s.repeat = append(argv, "--count", "2"), 1
	}
	action, err := withExpect(argv, s.expect)
	if err != nil {
		return err
	}
	if b.opts.Token != nil {
		if why, refused := runverbs.PinnedRefusal(b.opts.Token, action); refused {
			return &runpolicy.Refused{Status: 403, Kind: "scope", Message: why}
		}
	}
	if b.scoped && b.opts.Token != nil {
		if err := runpolicy.AuthorizeCodeCall(b.opts.Token, devicePtr(b.deviceOf(s.c)), action); err != nil {
			return err
		}
	}
	s.argv, s.target, s.kind = argv, target, kind
	return nil
}

func has(m map[string]any, key string) bool {
	if m == nil {
		return false
	}
	_, ok := m[key]
	return ok
}

// flagArgv is the options of a step's flags and the tail a wait condition adds after them (frostline_run_verbs._flag_argv).
func flagArgv(name string, route *runverbs.Route, flags runjson.Object, area runverbs.Area, rec runjson.Object) (opts, tail []string, err error) {
	for _, key := range sortedKeys(flags) {
		flag := "--" + key
		kind, known := route.Flags[flag]
		if !known {
			if kind, known = route.AdminFlags[flag]; !known {
				return nil, nil, runverbs.NewVerbArgsError(name, "flags."+runverbs.ShownKey(key), "is not an option of this verb", nil)
			}
			if rec != nil && !runpolicy.IsAdmin(rec) {
				return nil, nil, &runpolicy.Refused{Status: 403, Kind: "scope", Message: name + " needs admin permission for this option"}
			}
		}
		more, cond, err := runverbs.AppendFlag(flag, kind, flags[key], area, opts)
		if err != nil {
			var refused *runverbs.ValueError
			if errors.As(err, &refused) {
				return nil, nil, runverbs.NewVerbArgsError(name, "flags."+runverbs.ShownKey(key), "was refused ("+refused.Message+"); it takes "+runverbs.OptionType(kind), nil)
			}
			return nil, nil, err
		}
		opts = more
		if cond != nil {
			tail = cond
		}
	}
	return opts, tail, nil
}

// refused answers a call that failed before it ran (the except clauses of Broker._handle).
func (b *Broker) refused(s *step, err error) map[string]any {
	var bad *malformedCall
	var artifact *artifacts.Error
	var region *takes.RegionError
	var refusal *runpolicy.Refused
	var verbArgs *runverbs.VerbArgsError
	var typed *typedArgsError
	switch {
	case errors.As(err, &bad):
		return b.reject(s.c, s.op, s.seq, s.t0, clipRunes(bad.message, 200), "", boolp(true), false, nil)
	case errors.As(err, &artifact):
		return b.reject(s.c, s.op, s.seq, s.t0, artifact.Error(), artifact.Code, boolp(false), false, nil)
	case errors.As(err, &region):
		return b.reject(s.c, s.op, s.seq, s.t0, region.Error(), region.Code, boolp(false), false, nil)
	case errors.As(err, &refusal):
		code := refusal.Kind
		if code == "device" {
			code = "scope"
		}
		safe := "operation refused (" + code + ")"
		if refusal.Kind == "scope" {
			safe = refusal.Message
		}
		var extra map[string]any
		if !refusal.Step.IsZero() && code == "scope" {
			extra = way(map[string]any{}, refusal.Step)
		}
		return b.reject(s.c, s.op, s.seq, s.t0, safe, code, boolp(false), false, extra)
	case errors.As(err, &verbArgs):
		accepted, _ := runverbs.CallDeclaration(s.typedPath)
		message := "operation refused its options"
		var extra map[string]any
		if accepted != "" {
			message = "d." + s.typedPath + " refused its options. Accepted: " + accepted
			extra = map[string]any{"accepted": accepted}
		}
		return b.reject(s.c, s.typedOrOp(), s.seq, s.t0, message, "", boolp(false), false, extra)
	case errors.As(err, &typed):
		if s.typedPath != "" && typed.op != s.typedPath {
			typed = typedArgs(s.typedPath, "refused its options")
		}
		terminal := s.typedPath == "" && s.op != "record"
		return b.reject(s.c, s.typedOrOp(), s.seq, s.t0, typed.message, "usage", &terminal, false, typed.record())
	}
	message := err.Error()
	isValue := isValueError(err)
	op, _ := s.op.(string)
	if s.typedPath != "" || op == "artifacts" || op == "screenshot" || op == "record" || op == "search" || op == "each" || op == "review" {
		accepted, _ := runverbs.CallDeclaration(firstOf(s.typedPath, op))
		why := "the arguments were refused"
		if isValue && message != "" {
			why = clipRunes(message, maxReason)
		}
		var extra map[string]any
		if accepted != "" {
			why += ". Accepted: " + accepted
			extra = map[string]any{"accepted": accepted}
		}
		return b.reject(s.c, s.op, s.seq, s.t0, why, "", boolp(false), false, extra)
	}
	accepted, _ := runverbs.CallDeclaration(s.op)
	why := clipRunes(message, maxReason)
	if why == "" {
		why = "invalid request"
	}
	var extra map[string]any
	if accepted != "" {
		why += ". Accepted: " + accepted
		extra = map[string]any{"accepted": accepted}
	}
	return b.reject(s.c, s.op, s.seq, s.t0, why, "", boolp(true), false, extra)
}

// isValueError reports Python's ValueError, a refused value whose text the script may read: any failure but the file system's
// (Python's OSError, whose text names host paths).
func isValueError(err error) bool {
	var path *fs.PathError
	var link *os.LinkError
	var sys *os.SyscallError
	var errno syscall.Errno
	return !errors.As(err, &path) && !errors.As(err, &link) && !errors.As(err, &sys) && !errors.As(err, &errno)
}

// typedOrOp is what a refused call is traced under: its typed path, else its op (Python's `typed_path or op`).
func (s *step) typedOrOp() any {
	if s.typedPath != "" {
		return s.typedPath
	}
	return s.op
}

func merged(a, b map[string]any) map[string]any {
	out := maps.Clone(a)
	maps.Copy(out, b)
	return out
}
