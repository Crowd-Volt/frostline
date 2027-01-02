//go:build linux

package run

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"
	"unicode"

	"frostline/codemode"
	"frostline/codemode/artifacts"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
	"frostline/domain/lazyre"
	"frostline/internal/sampler"
)

var wordRE = lazyre.New(`^[a-z][a-z0-9-]{0,39}$`)

// genericCall runs one catalog verb by its route contract (Broker._generic_call).
func (b *Broker) genericCall(ctx context.Context, s *step, raw map[string]any) (map[string]any, error) {
	for key := range raw {
		if key != "name" && key != "args" {
			return nil, refuse("expected a verb name and options")
		}
	}
	name, _ := raw["name"].(string)
	rec := b.opts.Token
	device := b.deviceOf(s.c)
	if _, err := runverbs.CheckedRoute(raw["name"], rec, devicePtr(device)); err != nil {
		return nil, err
	}
	given := argOr(raw, "args", map[string]any{})
	options, err := runverbs.Normalized(raw["name"], given, rec == nil || runpolicy.IsAdmin(rec))
	if err != nil {
		return nil, err
	}
	root, err := runverbs.ArtifactRoot(rec, b.opts.State)
	if err != nil {
		return nil, err
	}
	route, argv, err := runverbs.Translate(name, options, b.area(root), rec, devicePtr(device))
	if err != nil {
		return nil, err
	}
	if route == nil { // Translate answers a route with every command line
		return nil, malformed("operation is not allowed by the run broker")
	}
	if rec != nil {
		if why, refused := runverbs.PinnedRefusal(rec, argv); refused {
			return nil, &runpolicy.Refused{Status: 403, Kind: "scope", Message: why}
		}
	}
	flags, _ := options["flags"].(map[string]any)
	if flags == nil {
		flags = map[string]any{}
	}
	screen := route.Screen
	wantImage := b.opts.CaptureImages && screen && runjson.Truthy(argOr(options, "image", false))
	var zoom any
	if screen {
		zoom = flags["zoom"]
	}
	if runjson.Truthy(zoom) && wantImage {
		return nil, refuse("choose one of image and zoom")
	}
	sidecar := rec != nil && runjson.Truthy(rec["name"]) && runjson.Truthy(rec["hash"])
	writes := runjson.Truthy(route.Raw["writes"])
	if !writes {
		writeFlags, _ := route.Raw["writes_flags"].([]any)
		for _, f := range writeFlags {
			if flagName, ok := f.(string); ok && len(flagName) > 2 && runjson.Truthy(flags[flagName[2:]]) {
				writes = true
			}
		}
	}
	var targets []string
	if writes {
		if targets, err = runverbs.GenericOutputs(route, options, b.area(root)); err != nil {
			return nil, err
		}
	}
	var amount int64
	if writes {
		amount = 64 << 20
	}
	switch name {
	case "report":
		mb := 200.0
		if f, ok := runjson.Number(flags["max-mb"]); ok {
			mb = f
		}
		amount = int64(math.Ceil(mb * (1 << 20)))
	case "record":
		mb := 512.0
		if f, ok := runjson.Number(flags["max-mb"]); ok && runjson.Truthy(flags["max-mb"]) {
			mb = f
		} else {
			argv = slices.DeleteFunc(argv, func(word string) bool { return strings.HasPrefix(word, "--max-mb=") })
			argv = append(argv, "--max-mb=512")
		}
		amount = int64(math.Ceil(mb * (1 << 20)))
	case "state-save", "state-restore":
		mib := int64(2048)
		if n, ok := runjson.Int(flags["limit-mib"]); ok && n != 0 {
			mib = n
		}
		amount = mib << 20
	}
	if (name == "report" || name == "doctor") && writes && !has(flags, "out") {
		var dest string
		if dest, err = runverbs.ArtifactPath(b.area(root), fmt.Sprintf("out/%s-%d", b.opts.RunID, s.seq), true); err != nil {
			return nil, err
		}
		if made := os.MkdirAll(filepath.Dir(dest), 0o700); made != nil {
			return nil, made
		}
		argv = append(argv, "--out="+dest)
		targets = append(targets, dest)
	}
	var input []byte
	if stdin, _ := route.Raw["stdin"].(string); stdin == "json" {
		if input, err = runverbs.ReadPlan(argv[len(argv)-1]); err != nil {
			return nil, err
		}
		argv[len(argv)-1] = "-"
	}
	limit, hasLimit := 0, false
	if sidecar {
		if b.scoped && name == "app-add" {
			if refused := runpolicy.AddAllowed(rec, argv); refused != nil {
				return nil, refused
			}
		}
		if argv, _, _, err = runpolicy.OwnRuns(ctx, rec, devicePtr(device), argv, policyRuns{b}); err != nil {
			return nil, err
		}
		if len(argv) > 0 {
			if argv, limit, hasLimit, err = runpolicy.ListLimit(rec, argv); err != nil {
				return nil, err
			}
		}
	}
	if screen {
		if wantImage && b.imageRoom() {
			argv = append(argv, "--inline-png")
		}
		if b.opts.CaptureImages {
			argv = append(argv, "--remember-frame")
		}
	}
	if name == "record" && runjson.Truthy(flags["status"]) {
		targets = nil
	}
	publishLimit := min(artifacts.MaxArtifact, amount+(32<<20))
	reserve := amount
	if len(targets) > 0 {
		reserve += publishLimit
	}
	release := func() error { return nil }
	if sidecar && writes {
		var sourceBytes int64
		if len(argv) > 0 {
			sourceBytes = runpolicy.SourceBytes(argv)
		}
		if release, err = runpolicy.Room(rec, reserve+sourceBytes, true); err != nil {
			return nil, err
		}
	}
	reply, handles, early, err := b.genericRun(ctx, s, &genericPlan{name: name, argv: argv, input: input, targets: targets, flags: flags,
		screen: screen, wantImage: wantImage, zoom: zoom, root: root, publishLimit: publishLimit, limit: limit, hasLimit: hasLimit})
	if released := release(); err == nil {
		err = released
	}
	if err != nil {
		return nil, err
	}
	if reply == nil { // the call was answered early (a rejection) and made no reply of its own
		return early, nil
	}
	kept := map[string]any{}
	if len(handles) > 0 {
		kept["artifact"], kept["artifacts"] = handles[0], handles
	}
	b.expectImage(reply)
	if !runjson.Truthy(reply["ok"]) {
		kind, _ := reply["error"].(string)
		if !wordRE.MatchString(kind) {
			kind = "device-error"
		}
		if message, isText := reply["message"].(string); isText {
			reply["message"] = callerSpelling(message, b.area(root))
		}
		details := pick(reply, append(wayKeys(), "image_reason", "image_attached", "image_error")...)
		if kind == "expectation" {
			for k, v := range runverbs.Project(pick(reply, "first_unmet", "screen")) {
				details[k] = v
			}
			copyKeys(details, reply, "closest", "still_app_ms")
		}
		rejected := b.reject(s.c, name, s.seq, s.t0, failureMessage(name, kind, reply), kind, nil, has(reply, "cmd"), details)
		return merged(rejected, kept), nil
	}
	entry := map[string]any{"verb": name, "target": "", "ms": msSince(s.t0), "settled": nil, "ok": true}
	if len(argv) > 0 && slices.Contains(runpolicy.ExpectActions(), argv[0]) {
		b.noteAction(reply)
	}
	b.mu.Lock()
	b.trace = append(b.trace, entry)
	b.mu.Unlock()
	if b.opts.Journal {
		b.journal(merged(entry, map[string]any{"kind": "run_call", "run_id": b.opts.RunID, "seq": s.seq, "device": nullable(device)}))
	}
	if name == "report" {
		delete(reply, "summary")
	}
	if left, isInt := runjson.Int(reply["left"]); name == "net-clear" && isInt && left == 0 {
		b.noteFake(b.deviceOf(s.c), false)
	}
	if name == "net-replay" && runjson.Truthy(reply["ok"]) {
		b.noteFake(b.deviceOf(s.c), true)
	}
	return merged(runverbs.ProjectVerb(name, reply), kept), nil
}

// genericRun makes the verb's call and publishes what it wrote: (reply, handles, an early answer, an error to refuse with).
func (b *Broker) genericRun(ctx context.Context, s *step, p *genericPlan) (map[string]any, []any, map[string]any, error) {
	name, argv, targets, flags, root := p.name, p.argv, p.targets, p.flags, p.root
	before := map[string]string{}
	for _, target := range targets {
		if err := os.MkdirAll(filepath.Dir(target), 0o700); err != nil {
			return nil, nil, nil, err
		}
		before[target] = writtenStamp(target)
	}
	var raw any
	if !b.scoped && (name == "run-show" || name == "run-list") {
		var err error
		raw, err = runpolicy.AgentRuns(ctx, argv, devicePtr(b.deviceOf(s.c)), func(ctx context.Context, words []string) (any, error) {
			return b.runCLI(ctx, s.c, words, CallOptions{}), nil
		})
		if err != nil {
			return nil, nil, nil, err
		}
	} else {
		raw = b.runCLI(ctx, s.c, argv, CallOptions{Input: p.input})
	}
	reply, isObject := raw.(map[string]any)
	if name == "expect" && isObject {
		expectTimeout(reply, flags["timeout"])
	}
	if !isObject {
		return nil, nil, b.reject(s.c, name, s.seq, s.t0, "the verb returned no result object", "protocol-error", nil, false, nil), nil
	}
	if runjson.Size(reply) > MaxCallReplyBytes {
		return nil, nil, b.reject(s.c, name, s.seq, s.t0, "verb reply exceeds its budget", "budget", nil, false, nil), nil
	}
	if p.screen && runjson.Truthy(reply["ok"]) {
		b.lookReply(reply, map[string]any{"image": p.wantImage, "zoom": p.zoom})
	}
	if checks, isList := reply["checks"].([]any); name == "doctor" && !runjson.Truthy(reply["ok"]) && isList && checks != nil && !has(reply, "capabilities") {
		delete(reply, "error")
		delete(reply, "message")
		reply["ok"] = true
	}
	if b.scoped && (name == "device-list" || name == "run-list") {
		scoped := merged(b.opts.Token, map[string]any{"devices": []any{b.deviceOf(s.c)}})
		want := 0
		if p.hasLimit {
			want = p.limit
		}
		bounded := runpolicy.FilterOutput(ctx, scoped, argv, devicePtr(b.deviceOf(s.c)), runjson.Encode(reply), want, policyRuns{b})
		lines := strings.Split(strings.TrimSpace(string(bounded)), "\n")
		if decoded, ok := runjson.DecodeObject([]byte(lines[len(lines)-1])); ok {
			reply = decoded
		}
	}
	if b.scoped && b.opts.Token != nil && runjson.Truthy(b.opts.Token["name"]) && runjson.Truthy(b.opts.Token["hash"]) && name == "app-add" {
		if err := runpolicy.NoteApp(b.opts.Token, argv, runjson.Truthy(reply["ok"])); err != nil {
			return nil, nil, nil, err
		}
	}
	var handles []any
	if runjson.Truthy(reply["ok"]) || name == "record" && (reply["error"] == "still" || reply["error"] == "expectation" || reply["error"] == "step-failed") {
		kind := map[string]string{"record": "recording", "doctor": "report"}[name]
		if kind == "" {
			kind = name
		}
		if !slices.Contains(artifacts.Kinds(), kind) {
			kind = "output"
		}
		for _, source := range targets {
			_, statErr := os.Lstat(source)
			if name == "screenshot" || name == "record" || name == "report" || statErr == nil && writtenStamp(source) != before[source] {
				handle, err := artifacts.Publish(root, source, kind, b.opts.RunID, b.opts.Session, p.publishLimit)
				if err != nil {
					return nil, nil, nil, err
				}
				handles = append(handles, handle)
			}
		}
	}
	return reply, handles, nil, nil
}

// genericPlan is one generic verb call, checked and translated.
type genericPlan struct {
	zoom         any
	flags        map[string]any
	name         string
	root         string
	argv         []string
	input        []byte
	targets      []string
	publishLimit int64
	limit        int
	screen       bool
	wantImage    bool
	hasLimit     bool
}

// callerSpelling names the caller's files as the caller does: out/ and files/, never the host path (J6).
func callerSpelling(text string, area runverbs.Area) string {
	if area.Root == "" {
		return text
	}
	workspace, err := runverbs.Workspace(area)
	if err == nil {
		text = strings.ReplaceAll(text, workspace, "out")
	}
	return strings.ReplaceAll(text, area.Root, "files")
}

// failureRunes bounds the words of a failed verb that a script reads: an expectation's carry the screen's labels.
const failureRunes = 1200

// failureMessage is the verb's own words for a failure (cut at failureRunes, printable), else NAME failed (ERROR). The spaces of a label
// that are not the plain one, as in the status bar's "9:41 PM", are no reason to lose them.
func failureMessage(name, kind string, reply map[string]any) string {
	said, _ := reply["message"].(string)
	plain := strings.Map(func(r rune) rune {
		if unicode.Is(unicode.Zs, r) {
			return ' '
		}
		return r
	}, said)
	if plain != "" && printable(plain) {
		return clipRunes(plain, failureRunes)
	}
	return fmt.Sprintf("%s failed (%s)", name, kind)
}

// writtenStamp is what a write changes at path: its own stat and, for a folder, each entry's.
func writtenStamp(path string) string {
	info, err := os.Lstat(path)
	if err != nil {
		return ""
	}
	stamp := fmt.Sprintf("%d:%d:%d", inode(info), info.ModTime().UnixNano(), info.Size())
	if info.IsDir() {
		entries, err := os.ReadDir(path)
		if err != nil {
			return ""
		}
		for _, entry := range entries {
			if child, err := entry.Info(); err == nil {
				stamp += fmt.Sprintf("|%s:%d:%d", entry.Name(), child.ModTime().UnixNano(), child.Size())
			}
		}
	}
	return stamp
}

// typedCall dispatches a catalogued method with a route or a custom handler (Broker._typed_call).
func (b *Broker) typedCall(ctx context.Context, s *step, path string, spec *runverbs.Ordered, args map[string]any) (map[string]any, error) {
	if route := spec.Text("route"); route != "" {
		if _, err := runverbs.CheckedRoute(route, b.opts.Token, devicePtr(b.deviceOf(s.c))); err != nil {
			return nil, err // the scope first: a refusal is not a bad argument
		}
		if path == "test.flow" {
			if err := b.flowInArea(args); err != nil {
				return nil, err
			}
		}
		options := runverbs.RouteArgs(runverbs.SpecOf(spec), args)
		flags, _ := options["flags"].(map[string]any)
		if flags == nil {
			flags = map[string]any{}
			options["flags"] = flags
		}
		if path == "state.push" && !runpolicy.IsAppName(runjson.Text(args["app"])) {
			return nil, refuse("push needs an added app name or bundle ID")
		}
		if path == "test.flow" {
			if b.piped() {
				root, err := runverbs.ArtifactRoot(b.opts.Token, b.opts.State)
				if err != nil {
					return nil, err
				}
				source, err := runverbs.ArtifactPath(b.area(root), runjson.Text(args["file"]), false)
				if err != nil {
					return nil, err
				}
				plan, err := runverbs.ReadPlan(source)
				if err != nil {
					return nil, err
				}
				if why, refused := runpolicy.PipedFlowRefusal(string(plan)); refused {
					return nil, refuse("%s", why)
				}
			}
			if !has(flags, "output") {
				flags["output"] = fmt.Sprintf("out/%s-%d", b.opts.RunID, s.seq)
			}
		}
		if path == "fork" {
			if !has(flags, "ends") {
				flags["ends"] = "run"
			}
			if flags["ends"] == "run" {
				flags["for-run"] = b.opts.RunID
			}
		}
		return b.genericCall(ctx, s, map[string]any{"name": route, "args": options})
	}
	switch custom := spec.Text("custom"); custom {
	case "artifacts":
		action := "list"
		if has(args, "id") {
			action = "read"
		}
		return b.artifactCall(merged(args, map[string]any{"action": action}))
	case "machine":
		tool := spec.Text("tool")
		return b.reject(s.c, path, s.seq, s.t0, fmt.Sprintf(`d.%s runs on your machine, not in a script: call the MCP tool %s (search(%q) shows its options)`, path, tool, tool),
			"unsupported", boolp(false), false, nil), nil
	case "net_unavailable":
		if b.opts.Token != nil {
			if err := runpolicy.AuthorizeCodeCall(b.opts.Token, devicePtr(b.deviceOf(s.c)), []string{"net"}); err != nil {
				return nil, err
			}
		}
		return b.reject(s.c, path, s.seq, s.t0, "This kit has no device network tape lifecycle", "unsupported", boolp(false), false, nil), nil
	case "expect":
		return b.genericCall(ctx, s, map[string]any{"name": "expect", "args": map[string]any{"flags": runverbs.ConditionFlags(args, "")}})
	case "net_fake":
		options, err := runverbs.NetFakeArgs(args)
		if err != nil {
			return nil, err
		}
		reply, err := b.genericCall(ctx, s, map[string]any{"name": "net-fake", "args": options})
		if err == nil && runjson.Truthy(reply["ok"]) {
			b.noteFake(b.deviceOf(s.c), true)
		}
		return reply, err
	case "gesture":
		route, options, err := runverbs.GestureArgs(args)
		if err != nil {
			return nil, err
		}
		return b.genericCall(ctx, s, map[string]any{"name": route, "args": options})
	}
	return nil, refuse("operation has no broker route")
}

// appPause is d.wait({ms}): ms app milliseconds, refused at once when it would end after the run's deadline (Broker._pause).
func (b *Broker) appPause(ctx context.Context, s *step, args map[string]any) (map[string]any, error) {
	ms, err := num(args["ms"], "ms", 0, MaxTimeoutS*1000)
	if err != nil {
		return nil, err
	}
	b.mu.Lock()
	scale := float64(max(1, b.timeScale))
	b.mu.Unlock()
	host := time.Duration(ms / 1000 * scale * float64(time.Second))
	if !b.opts.Deadline.IsZero() && time.Now().Add(host).After(b.opts.Deadline) {
		left := math.Max(0, float64(time.Until(b.opts.Deadline))/1e6/scale)
		return b.reject(s.c, s.typedPath, s.seq, s.t0, fmt.Sprintf("d.wait({ms: %s}) would end after the run's %s; about %.0f app ms remain",
			runjson.G(ms), timeoutAdviceS(b.opts.Timeout), left), "timeout", boolp(false), false, nil), nil
	}
	_ = sampler.Pause(ctx, host) // a run that ends meanwhile answers no later call
	entry := map[string]any{"verb": s.typedPath, "target": runjson.G(ms) + "ms", "ms": msSince(s.t0), "settled": nil, "ok": true}
	b.mu.Lock()
	b.trace = append(b.trace, entry)
	b.mu.Unlock()
	if b.opts.Journal {
		b.journal(merged(entry, map[string]any{"kind": "run_call", "run_id": b.opts.RunID, "seq": s.seq, "device": nullable(b.deviceOf(s.c))}))
	}
	return map[string]any{"ok": true, "waited_ms": runjson.Float(ms)}, nil
}

// waitFor checks d.wait({for}) and sets its timeout to what the run and one call have left (Broker._wait_for).
func (b *Broker) waitFor(s *step, args map[string]any) map[string]any {
	if _, err := waitForWords(args["for"]); err != nil {
		return b.reject(s.c, "wait", s.seq, s.t0, err.Error(), "unsupported", boolp(false), false, nil)
	}
	room := float64(MaxCallS)
	if !b.opts.Deadline.IsZero() {
		room = math.Min(room, time.Until(b.opts.Deadline).Seconds())
	}
	left := math.Max(0, room-waitForSpareS)
	if !has(args, "timeout") {
		args["timeout"] = runjson.Float(math.Floor(math.Min(waitForS, left)*10) / 10)
	}
	if given, isNum := runjson.Number(args["timeout"]); isNum && given > left {
		return b.reject(s.c, "wait", s.seq, s.t0, fmt.Sprintf("d.wait({for}) with timeout %s s would outlast the run's %s or a call's %d s; at most %.0f s",
			runjson.G(given), timeoutAdviceS(b.opts.Timeout), MaxCallS, left), "timeout", boolp(false), false, nil)
	}
	return nil
}

// artifactCall lists or reads the caller's retained files (Broker._artifact_call).
func (b *Broker) artifactCall(raw any) (map[string]any, error) {
	args, ok := raw.(map[string]any)
	if !ok {
		return nil, malformed("expected artifact options")
	}
	root, err := runverbs.ArtifactRoot(b.opts.Token, b.opts.State)
	if err != nil {
		return nil, err
	}
	only := func(keys ...string) bool {
		for k := range args {
			if !slices.Contains(keys, k) {
				return false
			}
		}
		return true
	}
	switch args["action"] {
	case "list":
		if only("action", "cursor", "limit") {
			return artifacts.List(root, args, b.opts.Session)
		}
	case "read":
		if only("action", "id", "range") {
			interval, isObject := argOr(args, "range", map[string]any{}).(map[string]any)
			if isObject && onlyKeys(interval, "offset", "length") {
				request := runjson.Object{"id": args["id"]}
				for key, value := range interval {
					request[key] = value
				}
				return artifacts.Read(root, request, b.opts.Session)
			}
		}
	default:
		return nil, malformed("artifacts takes the action list or read")
	}
	return nil, refuse("expected artifacts.list options or artifacts.read ID and range")
}

func onlyKeys(m map[string]any, keys ...string) bool {
	for k := range m {
		if !slices.Contains(keys, k) {
			return false
		}
	}
	return true
}

// search answers search() in a script with the MCP search tool's ranking (codemode.AnswerSearch, the front's _search); a page
// whose signatures take a DeviceName declares the run's device names, listed only then (catalog_search).
func (b *Broker) search(ctx context.Context, args any) (map[string]any, error) {
	devices := func() *[]string {
		if names := b.deviceNames(ctx); names != nil {
			return &names
		}
		return nil // DeviceName stays any string, as the first page declared it
	}
	var out bytes.Buffer
	if err := codemode.AnswerSearch(&out, b.opts.Kit, string(runjson.Encode(args)), devices); err != nil {
		return nil, refuse("search is unavailable: the frostline front did not answer")
	}
	reply, ok := runjson.DecodeObject(out.Bytes())
	if !ok {
		return nil, refuse("search is unavailable: the frostline front did not answer")
	}
	if why, refused := reply["error"]; refused {
		return nil, refuse("%s", pyStr(why))
	}
	return reply, nil
}

// deviceNames is the one list d.on, d.all and search() hold names to: a scoped token's pin, else the caller's live devices
// (device_names); nil holds a name to nothing.
func (b *Broker) deviceNames(ctx context.Context) []string {
	if b.opts.Token != nil && !runpolicy.IsAdmin(b.opts.Token) {
		pinned, _ := b.opts.Token["devices"].([]any)
		var names []string
		for _, name := range pinned {
			if text, ok := name.(string); ok {
				names = append(names, text)
			}
		}
		return names
	}
	listed, ok := b.opts.Caller.Call(ctx, []string{"--json", "device", "list"}, CallOptions{}).(map[string]any)
	if !ok || !runjson.Truthy(listed["ok"]) {
		return nil
	}
	rows, isList := listed["devices"].([]any)
	if !isList {
		return nil // a reply without its rows holds a name to nothing, as a malformed row does
	}
	names := []string{}
	for _, row := range rows {
		r, isRow := row.(map[string]any)
		if !isRow {
			return nil
		}
		if name, isText := r["device"].(string); isText && !runjson.Truthy(r["internal"]) {
			names = append(names, name)
		}
	}
	return names
}

// flowInArea checks d.test.flow's file before the call: a script reads files only from its own folder (the caller area,
// $STATE/code-mode-files for the account's own runs), so the file is a .yaml path in that folder, or an absolute path inside
// it (taken as the same relative path). A refusal names the folder, so the caller knows where to put the flow (#3332).
func (b *Broker) flowInArea(args map[string]any) error {
	root, err := runverbs.ArtifactRoot(b.opts.Token, b.opts.State)
	if err != nil {
		return err
	}
	file := runjson.Text(args["file"])
	if inside, ok := strings.CutPrefix(file, root+string(filepath.Separator)); ok && filepath.IsAbs(file) {
		file = inside
		args["file"] = inside
	}
	switch {
	case !strings.HasSuffix(file, ".yaml") && !strings.HasSuffix(file, ".yml"):
		return refuse("flow takes a Maestro .yaml or .yml file, not %s", file)
	case filepath.IsAbs(file):
		return refuse("%s is outside the folder a script reads: copy the flow there, or run frostline test flow PATH. The folder: %s", file, root)
	}
	source, err := runverbs.ArtifactPath(b.area(root), file, false)
	if err != nil {
		return err
	}
	if _, statErr := os.Stat(source); errors.Is(statErr, os.ErrNotExist) {
		return refuse("no flow %s in the folder a script reads: copy it there, or run frostline test flow PATH. The folder: %s", file, root)
	}
	return nil
}
