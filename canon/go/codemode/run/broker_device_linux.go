//go:build linux

package run

import (
	"context"
	"encoding/base64"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/codemode/pictures"
	"frostline/codemode/runjson"
	"frostline/codemode/runverbs"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

var (
	logCursorRE  = regexp.MustCompile(`^(?:[0-9]{1,20}:){2}[0-9]{1,20}$`)
	scalarRE     = regexp.MustCompile(`^[A-Za-z0-9._/-]{1,128}$`)
	runningAppRE = regexp.MustCompile(`^[\w .()@+&-]{1,128}$`)
	appNameRE    = regexp.MustCompile(`^[\w .()@+&-]{1,64}(/[\w .()@+&-]{1,64})?$`)
	schemeNameRE = regexp.MustCompile(`^[a-z][a-z0-9+.-]{0,31}$`)
)

// deviceReplyFields are the scalar fields each session op's reply keeps (DEVICE_REPLY_FIELDS).
func deviceReplyFields(op string) ([]string, bool) {
	fields, ok := map[string][]string{
		"up":                {"state", "session", "device", "ready_by", "ui", "already"},
		"down":              {"state", "session", "stopped", "cleanup_verified"},
		"relaunch":          {"generation", "relaunch_s", "home_by", "restarted", "replaced", "why", "app_ended", "session"},
		"device_rotate":     {"device", "interface", "interface_before", "followed"},
		"device_appearance": {"appearance", "applied_scenes", "settled"},
		"inspect":           {"session", "state", "device", "ready_by", "remaining_s", "app_alive", "supervisor_alive", "profile", "standby"},
	}[op]
	return fields, ok
}

// privateFailureOp says whether an op's failure is reworded by the broker (PRIVATE_FAILURE_OPS).
func privateFailureOp(op string) bool {
	_, session := deviceReplyFields(op)
	return session || op == "device_list" || op == "device_open_url" || op == "net_probe"
}

// device runs a translated call on the device and shapes its reply (the end of Broker._handle).
func (b *Broker) device(ctx context.Context, s *step) map[string]any {
	op, _ := s.op.(string)
	args := s.args
	if args == nil {
		args = map[string]any{}
	}
	argv := s.argv
	var maxSeconds float64
	if op == "net_probe" {
		maxSeconds, _ = runjson.Number(args["timeout"])
	}
	if op == "wait" && has(args, "for") {
		timeout, _ := runjson.Number(args["timeout"])
		maxSeconds = timeout + waitForSpareS
	}
	if s.kind == "look" {
		if b.opts.CaptureImages || runjson.Truthy(args["diff"]) {
			argv = append(argv, "--remember-frame")
		}
		if runjson.Truthy(args["image"]) && b.opts.CaptureImages && (b.imageRoom() || b.keepsPictures()) { // past both the look answers without its picture
			argv = append(argv, "--inline-png")
		}
		if args["scale"] != nil && (b.opts.CaptureImages || !runjson.Truthy(args["image"])) {
			argv = append(argv, "--scale="+pyStr(args["scale"]))
		}
	}
	if op == "down" {
		b.beforeDown(ctx, b.deviceOf(s.c))
	}
	var raw any
	for index := range s.repeat {
		words := argv
		if index == s.repeat-1 {
			var err error
			if words, err = withExpect(argv, s.expect); err != nil {
				return b.refused(s, err)
			}
		}
		if s.open != nil {
			raw = s.open(ctx)
		} else {
			raw = b.runCLI(ctx, s.c, words, CallOptions{MaxSeconds: maxSeconds})
		}
		reply, ok := raw.(map[string]any)
		if !ok || !runjson.Truthy(reply["ok"]) || runjson.Size(reply) > MaxCallReplyBytes {
			break
		}
	}
	res, isObject := raw.(map[string]any)
	if len(s.expect) > 0 && isObject {
		expectTimeout(res["expect"], s.expect["expect-timeout"])
	}
	fromVerb := isObject && has(res, "cmd") && runjson.Size(res) <= MaxCallReplyBytes
	verbOK := fromVerb && runjson.Truthy(res["ok"])
	dtMS := msSince(s.t0)
	limit := min(MaxCallReplyBytes, maxReply)
	if s.kind == "look" {
		limit = MaxCallReplyBytes
	}
	switch {
	case !isObject:
		res = map[string]any{"ok": false, "error": "protocol-error", "message": "inner call returned no result object"}
	case runjson.Size(res) > limit:
		res = map[string]any{"ok": false, "error": "budget", "message": fmt.Sprintf("inner call reply exceeds %d bytes", limit)}
	}
	if runjson.Truthy(res["ok"]) && op == "autopsy" {
		if !runjson.IsTrue(res["redacted"]) {
			res = map[string]any{"ok": false, "error": "protocol-error", "message": "autopsy reply is missing its redaction marker"}
		} else if runjson.Size(res) > autopsyBytes {
			res = map[string]any{"ok": false, "error": "budget", "message": "autopsy reply exceeds its byte limit"}
		}
	}
	if runjson.Truthy(res["ok"]) && s.kind == "logs" {
		tail, isInt := runjson.Int(args["tail"])
		if !isInt {
			tail = runLogLines
		}
		res = b.logsReply(s.c, res, s.target, int(tail))
		if s.target == "js" {
			b.withConsole(ctx, s.c, args, res, int(tail))
		}
	}
	if runjson.Truthy(res["ok"]) && s.kind == "device" {
		if rows, isList := res["devices"].([]any); b.scoped && op == "device_list" && isList {
			var mine []any
			for _, row := range rows {
				if r, ok := row.(map[string]any); ok && r["device"] == b.deviceOf(s.c) {
					mine = append(mine, row)
				}
			}
			res["devices"] = mine
		}
		res = deviceReply(op, res)
	}
	if verbOK && !runjson.Truthy(res["ok"]) {
		fromVerb = false
	}
	if !runjson.Truthy(res["ok"]) && privateFailureOp(op) && s.open == nil {
		res = privateFailure(op, args, res, b.scoped)
	}
	if res["error"] == "no-session" && !b.scoped {
		b.notUp(ctx, s.c, res)
	}
	b.expectImage(res)
	b.filmImage(res)
	if s.kind == "look" && runjson.Truthy(res["ok"]) && !b.opts.CaptureImages && (runjson.Truthy(args["image"]) || args["zoom"] != nil) {
		res["image_attached"], res["image_reason"] = false, noImageChannel
	}
	if s.kind == "look" && runjson.Truthy(res["ok"]) {
		b.lookReply(res, args)
	}
	if s.kind == "action" {
		b.noteAction(res)
	}
	ok := runjson.Truthy(res["ok"])
	settled := res["settled"]
	if s.kind == "action" && runjson.IsFalse(settled) && !has(res, "effect") {
		settled = nil
	}
	entry := map[string]any{"verb": op, "target": s.target, "ms": dtMS, "settled": settled, "ok": ok}
	b.mu.Lock()
	b.trace = append(b.trace, entry)
	b.mu.Unlock()
	if b.opts.Journal {
		row := map[string]any{"kind": "run_call", "run_id": b.opts.RunID, "seq": s.seq, "device": nullable(b.deviceOf(s.c)),
			"verb": op, "target": s.target, "ms": dtMS, "settled": settled, "ok": ok}
		if !ok && runjson.Truthy(res["error"]) {
			row["error"] = res["error"]
		}
		b.journal(row)
	}
	delete(res, "png_b64")
	if s.kind == "look" && !runjson.Truthy(args["image"]) {
		delete(res, "path")
	}
	if s.kind == "rows" && ok {
		b.rowsDiff(res, runjson.Truthy(args["diff"]))
	}
	if !ok {
		failure := map[string]any{"call": entry, "error": res["error"], "message": res["message"]}
		copyKeys(failure, res, append(wayKeys(), "image_reason", "image_attached", "image_error")...)
		if res["error"] == "expectation" {
			for k, v := range runverbs.Project(pick(res, "first_unmet", "screen")) {
				failure[k] = v
			}
			copyKeys(failure, res, "closest", "still_app_ms")
		}
		if op == "down" && has(res, "teardown") {
			failure["teardown"], failure["remaining_resources"] = res["teardown"], res["remaining_resources"]
		}
		res["failure_id"] = s.seq
		ending := EndsRun(op, res, fromVerb)
		b.record(s.c, s.seq, failure, ending)
		b.mu.Lock()
		first := b.firstFailure
		b.mu.Unlock()
		if ending && sameMap(first, failure) {
			b.diagnose(ctx, s.c, op, res)
		}
	}
	return res
}

// notUp adds to a call's "no current device session" which device it drove and which of the caller's are up: an agent that started its
// device under another name would otherwise read that nothing runs, and start a second one. A call that named none says that.
func (b *Broker) notUp(ctx context.Context, c *call, res map[string]any) {
	device := b.deviceOf(c)
	message, _ := res["message"].(string)
	if message == "" || device != "" && strings.Contains(message, device) {
		return
	}
	drives := "this call names no device"
	if device != "" {
		drives = "this call drives " + device + ", which is not up"
	}
	up := slices.DeleteFunc(b.deviceNames(ctx), func(name string) bool { return name == "" || name == device })
	message = strings.TrimSuffix(message, ".") + ": " + drives
	if len(up) > 0 {
		message += fmt.Sprintf(". Your devices that are up: %s; d.on(%q) drives it from this script", strings.Join(up[:min(len(up), 8)], ", "), up[0])
	} else {
		message += ". d.up({app: NAME}) starts it, d.up({project: DIR}) opens an Expo project in it; a phone that somebody started under another name is driven by that name: device of execute, --device of frostline run"
	}
	res["message"] = message
}

func sameMap(a, b map[string]any) bool {
	if a == nil || b == nil {
		return false
	}
	return fmt.Sprintf("%p", a) == fmt.Sprintf("%p", b)
}

// noteFake remembers that the run faked an answer on device, for fakesUnmet; a d.net.clear() of them all says itself what was not met.
func (b *Broker) noteFake(device string, faked bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !faked {
		delete(b.faked, device)
		return
	}
	if b.faked == nil {
		b.faked = map[string]bool{}
	}
	b.faked[device] = true
}

// fakesUnmet asks each device the run faked an answer on which fakes no call has met: a script that made one for an address its app never
// asks would else end well. A device that does not answer in time says nothing; one that the script takes down is asked before.
func (b *Broker) fakesUnmet(ctx context.Context) []any {
	b.mu.Lock()
	devices, lines := slices.Sorted(maps.Keys(b.faked)), slices.Clone(b.unmetBefore)
	b.mu.Unlock()
	for _, device := range devices {
		lines = append(lines, b.unmetOn(ctx, device)...)
	}
	said := make([]any, len(lines))
	for i, line := range lines {
		said[i] = line
	}
	return said
}

func (b *Broker) unmetOn(ctx context.Context, device string) []string {
	short, stop := context.WithTimeout(context.WithoutCancel(ctx), unmetWait)
	defer stop()
	reply, _ := b.runCLI(short, &call{device: device}, []string{"net", "calls", "--last=1"}, CallOptions{}).(map[string]any)
	unmet, _ := reply["unmet"].([]any)
	if !runjson.Truthy(reply["ok"]) {
		return nil
	}
	lines := make([]string, len(unmet))
	for i, line := range unmet {
		lines[i] = pyStr(line)
	}
	return lines
}

// beforeDown asks for the unmet fakes of a device that is about to go down with them.
func (b *Broker) beforeDown(ctx context.Context, device string) {
	b.mu.Lock()
	faked := b.faked[device]
	b.mu.Unlock()
	if !faked {
		return
	}
	lines := b.unmetOn(ctx, device)
	b.mu.Lock()
	defer b.mu.Unlock()
	delete(b.faked, device)
	b.unmetBefore = append(b.unmetBefore, lines...)
}

const unmetWait = 3 * time.Second

func (b *Broker) noteAction(res map[string]any) {
	effect, _ := res["effect"].(map[string]any)
	b.mu.Lock()
	defer b.mu.Unlock()
	if effect != nil && runjson.IsFalse(effect["screen_changed"]) {
		b.afterAction = pictures.AfterUnchanged
	} else {
		b.afterAction = pictures.NoAction
		if runjson.Truthy(res["ok"]) {
			b.afterAction = pictures.AfterAction
		}
	}
}

// rowsDiff drops a rows reply's labels and, with diff, says what was added and removed since the last rows.
func (b *Broker) rowsDiff(res map[string]any, diff bool) {
	delete(res, "labels")
	rows, _ := res["rows"].([]any)
	key := func(row any) string {
		r, _ := row.(map[string]any)
		label := r["label"]
		if !runjson.Truthy(label) {
			label = r["desc"]
		}
		return string(runjson.Encode([]any{r["role"], label}))
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if diff && b.lastRows != nil {
		previous, current := map[string]bool{}, map[string]bool{}
		for _, row := range b.lastRows {
			previous[key(row)] = true
		}
		for _, row := range rows {
			current[key(row)] = true
		}
		added, removed := []any{}, []any{}
		for _, row := range rows {
			if !previous[key(row)] {
				added = append(added, row)
			}
		}
		for _, row := range b.lastRows {
			if !current[key(row)] {
				removed = append(removed, row)
			}
		}
		res["diff"] = map[string]any{"added": added, "removed": removed}
	}
	if rows == nil {
		rows = []any{}
	}
	b.lastRows = rows
}

// probeNotReachable is the one refusal a script reads for an origin it may not probe: whether the address is the box's own, an
// origin the administrator listed, or neither, must not be told apart, or a script maps the box's addresses and its allow-list
// with guessed URLs.
const probeNotReachable = "Probes reach only an origin observed on this device, or one the box administrator listed."

// probeReasons are the net probe refusals a script may read, by the verb's exact message (anything else keeps the broker's words).
var probeReasons = map[string]string{ //nolint:gochecknoglobals // a constant table
	"Probes require an origin observed on this device.":                      probeNotReachable,
	"A probe never reaches this box's own tailnet address.":                  probeNotReachable,
	"The box administrator must authorize probes to this restricted origin.": probeNotReachable,
	"Cloud metadata and special-use addresses are blocked.":                  "Cloud metadata and special-use addresses are blocked.",
	"The probe needs an HTTP(S) URL without credentials or spaces.":          "The probe needs an HTTP(S) URL without credentials or spaces.",
	"--contains needs a GET and 1 to 256 UTF-8 bytes.":                       "--contains needs a GET and 1 to 256 UTF-8 bytes.",
	"A probe is already running in this app.":                                "A probe is already running in this app.",
	"The device could not use this probe request.":                           "The device could not use this probe request.",
	"Device request or response check failed.":                               "Device request or response check failed.",
}

// probeHints are the ways on a script may read after a kept probe reason (the collapsed refusals keep none: each one's step differs).
var probeHints = map[string]bool{"check the URL, --method and --contains": true} //nolint:gochecknoglobals // a constant set

// startFailedRunes bounds the words of a failed start that a script reads.
const startFailedRunes = 1200

// machinePathRE is the folder part of a path into the kit's own store, as the loader prints it.
var machinePathRE = regexp.MustCompile(`(?:/Volumes/SystemRoot)?/var/lib/frostline/(?:[^/\s'":,]+/)*`)

// privateFailure rewords a session op's failure in the broker's words (the PRIVATE_FAILURE_OPS branch of Broker._handle).
// A busy up keeps the verb's own message and next step when they name no path or URL; a net probe keeps only a reason of probeReasons
// (#3333, SEC-3339). A start that failed says why to the account's own run (not delegated) as it does to its shell: the loader's line, the
// device that stays up and the next step, without this machine's folders.
func privateFailure(op string, args, res map[string]any, delegated bool) map[string]any {
	raw := res
	kind, _ := res["error"].(string)
	if !errorWord.MatchString(kind) {
		kind = "device-error"
	}
	running, _ := res["running_app"].(string)
	apps, appsListed := res["apps"].([]any)
	var schemes []any
	schemesListed := false
	if op == "device_open_url" {
		schemes, schemesListed = res["url_schemes"].([]any)
	}
	out := map[string]any{"ok": false, "error": kind, "message": fmt.Sprintf("%s failed (%s)", op, kind)}
	if kind == "launch-failed" && !delegated { // why the app did not start is the one thing the script needs of it
		read := func(value any) (string, bool) {
			text, ok := value.(string)
			return clipRunes(machinePathRE.ReplaceAllString(text, ""), startFailedRunes), ok && text != "" && printable(text)
		}
		if message, ok := read(res["message"]); ok {
			out["message"] = message
		}
		keepWay(out, res, read)
	}
	if op == "down" {
		for k, v := range teardownReply(res) {
			out[k] = v
		}
	}
	if kind == "permission" && res["refused_by"] == "custody" {
		out["refused_by"] = "custody"
		read := shortText(nil)
		if message, ok := read(res["message"]); ok {
			out["message"] = message
		}
		keepWay(out, res, read)
	}
	switch {
	case op == "up" && kind == "busy" && runningAppRE.MatchString(running):
		out["running_app"], out["message"] = running, running+" is already running on this device."
	case op == "net_probe":
		if msg, ok := raw["message"].(string); ok && probeReasons[msg] != "" {
			out["message"] = probeReasons[msg]
			if hint, ok := raw["hint"].(string); ok && probeReasons[msg] == msg && probeHints[hint] {
				out["hint"] = hint
			}
		}
	case op == "up" && kind == "busy":
		read := shortText(func(text string) bool { return !strings.Contains(text, "/") })
		if message, ok := read(withoutFolders(raw)); ok {
			out["message"] = message
		}
		keepWay(out, raw, read)
	}
	if op == "up" && kind == "not-found" && appsListed {
		name := clipRunes(pyStr(args["app"]), 64)
		var known []string
		for i, x := range apps {
			if i == 20 {
				break
			}
			if s, ok := x.(string); ok && appNameRE.MatchString(s) {
				known = append(known, s)
			}
		}
		list := strings.Join(known, ", ")
		if list == "" {
			list = "none"
		}
		out["message"] = fmt.Sprintf("no app called %s is added. Added: %s", pyRepr(name), list)
		way(out, nextstep.Help("app add").Hint("app add takes the path of the .app that a build made, and --name "+name+" files it under this name"))
	}
	if kind == "usage" && schemesListed {
		known := []any{}
		var names []string
		for i, x := range schemes {
			if i == 20 {
				break
			}
			if s, ok := x.(string); ok && schemeNameRE.MatchString(s) {
				known = append(known, s)
				names = append(names, s)
			}
		}
		scheme, _, _ := strings.Cut(pyStr(argOr(args, "url", "")), ":")
		scheme = strings.ToLower(clipRunes(scheme, 32))
		list := strings.Join(names, ", ")
		if list == "" {
			list = "none"
		}
		out = map[string]any{"ok": false, "error": "scheme-not-registered", "url_schemes": known,
			"message": fmt.Sprintf("URL scheme '%s' is not registered by the app on this device. Registered schemes: %s", scheme, list)}
	}
	return out
}

// withoutFolders is a busy answer's message without the folders that it names: "started 19:21 from a shell in /home/me/shop" says which
// device holds the machine, by whom and until when, and a script reads no path of the machine. The folders stand in holders too, so exactly
// those words go, and a message with another path in it stays unsaid as before.
func withoutFolders(res map[string]any) any {
	message, isText := res["message"].(string)
	if !isText {
		return res["message"]
	}
	holders, _ := res["holders"].([]any)
	var folders []string
	for _, raw := range holders {
		holder, _ := raw.(map[string]any)
		by, _ := holder["started_by"].(map[string]any)
		for _, key := range []string{"project", "folder"} {
			if folder, _ := by[key].(string); strings.Contains(folder, "/") {
				folders = append(folders, " in "+observe.TerminalText(folder))
			}
		}
	}
	slices.SortFunc(folders, func(a, b string) int { return len(b) - len(a) }) // /home/me/shop before /home/me, which begins the same
	for _, folder := range folders {
		message = strings.ReplaceAll(message, folder, "")
	}
	return message
}

func argOr(m map[string]any, key string, fallback any) any {
	if v, ok := m[key]; ok {
		return v
	}
	return fallback
}

func copyKeys(dst, src map[string]any, keys ...string) {
	for _, k := range keys {
		if v, ok := src[k]; ok {
			dst[k] = v
		}
	}
}

func pick(src map[string]any, keys ...string) map[string]any {
	out := map[string]any{}
	copyKeys(out, src, keys...)
	return out
}

// projectScalars keeps a row's fields that are null, a bool, a number or a short plain word (project_scalars).
func projectScalars(row map[string]any, keys []string) map[string]any {
	out := map[string]any{}
	for _, k := range keys {
		v, ok := row[k]
		if !ok {
			continue
		}
		switch x := v.(type) {
		case nil, bool:
			out[k] = v
		case string:
			if scalarRE.MatchString(x) {
				out[k] = v
			}
		default:
			if _, isNum := runjson.Number(v); isNum {
				out[k] = v
			}
		}
	}
	return out
}

// teardownReply is a down's teardown verdict and what it left (teardown_reply).
func teardownReply(reply map[string]any) map[string]any {
	verdict, _ := reply["teardown"].(string)
	switch verdict {
	case "complete", "already-stopped", "partial", "unverified":
	default:
		return map[string]any{}
	}
	remaining := []any{}
	resources, _ := reply["remaining_resources"].([]any)
	for _, item := range resources {
		resource, _ := item.(map[string]any)
		kind, _ := resource["kind"].(string)
		switch kind {
		case "runtime-processes", "private-mounts", "supervisor", "exec", "device":
		default:
			continue
		}
		row := map[string]any{"kind": kind}
		if _, isInt := runjson.Int(resource["pid"]); isInt {
			row["pid"] = resource["pid"]
		}
		if _, isInt := runjson.Int(resource["count"]); isInt {
			row["count"] = resource["count"]
		}
		if device, present := resource["device"]; present {
			if _, isText := device.(string); device == nil || isText {
				row["device"] = device
			}
		}
		remaining = append(remaining, row)
	}
	return map[string]any{"teardown": verdict, "remaining_resources": remaining}
}

// deviceReply is a session op's reply as the script reads it (device_reply).
func deviceReply(op string, reply map[string]any) map[string]any {
	if fields, ok := deviceReplyFields(op); ok {
		out := merged(map[string]any{"ok": true}, projectScalars(reply, fields))
		if gl, isObject := reply["webgl"].(map[string]any); (op == "up" || op == "relaunch" || op == "inspect") && isObject {
			out["webgl"] = projectScalars(gl, []string{"on", "next_up", "by"})
			if note, isText := reply["webgl_note"].(string); isText {
				out["webgl_note"] = clipRunes(note, 800)
			}
		}
		if build, isObject := reply["build"].(map[string]any); op == "up" && isObject {
			out["build"] = projectScalars(build, []string{"runs", "filed", "same"})
		}
		if older, isText := reply["newer_build"].(string); op == "up" && isText {
			out["newer_build"] = clipRunes(older, 800)
		}
		if fakes, isText := reply["fakes"].(string); op == "up" && isText {
			out["fakes"] = clipRunes(fakes, 800)
		}
		if at, isObject := reply["reached"].(map[string]any); op == "up" && isObject {
			reached := projectScalars(at, []string{"run", "step", "via", "ms", "copy", "paused"})
			for _, key := range []string{"state", "other_build", "own_copy", "newer_build"} {
				if said, isText := at[key].(string); isText {
					reached[key] = clipRunes(said, 800)
				}
			}
			out["reached"] = reached
		}
		if op == "down" {
			for k, v := range teardownReply(reply) {
				out[k] = v
			}
			if resources, isObject := reply["shutdown_resources"].(map[string]any); isObject {
				for k, v := range projectScalars(resources, []string{"cleanup_verified", "runtime_stopped"}) {
					out[k] = v
				}
			}
		}
		return out
	}
	rows, isList := reply["devices"].([]any)
	if !isList {
		return map[string]any{"ok": false, "error": "protocol-error", "message": "invalid " + op + " reply"}
	}
	projected := []any{}
	for _, row := range rows[:min(64, len(rows))] {
		if r, ok := row.(map[string]any); ok {
			projected = append(projected, projectScalars(r, []string{"device", "state", "app", "profile", "role", "ends", "standby"}))
		}
	}
	return map[string]any{"ok": true, "devices": projected, "truncated": len(rows) > 64}
}

// logsReply bounds a logs read to the run's line and byte budgets and keeps its cursor (Broker._logs_reply).
// refusedPortsTold is how many refused ports one read of a log names.
const refusedPortsTold = 8

func (b *Broker) logsReply(c *call, reply map[string]any, source string, tail int) map[string]any {
	cursor, isText := reply["cursor"].(string)
	lines, isList := reply["lines"].([]any)
	_, truncatedBool := reply["truncated"].(bool)
	if !isText || !logCursorRE.MatchString(cursor) || !isList || !truncatedBool {
		return map[string]any{"ok": false, "error": "protocol-error", "message": "invalid bounded logs reply"}
	}
	truncated := runjson.IsTrue(reply["truncated"]) || len(lines) > tail
	out := map[string]any{"ok": true, "source": source, "truncated": truncated, "lines": []any{}}
	if refused, told := reply["localhost_refused"].([]any); told { // the core's own words: which ports of the machine the app was refused
		out["localhost_refused"] = refused[:min(len(refused), refusedPortsTold)]
	}
	if off, told := reply["logger"].(string); told { // the app's Logger lines are missing because of how it was started
		out["logger"] = off
	}
	available := runLogBytes - runjson.Size(out)
	newest := []any{}
	for i := len(lines) - 1; i >= max(0, len(lines)-tail); i-- {
		line := lines[i]
		if source == "js" {
			row, ok := line.(map[string]any)
			if _, message := row["message"].(string); !ok || !message {
				return map[string]any{"ok": false, "error": "protocol-error", "message": "invalid JS log row"}
			}
			kept := map[string]any{}
			for _, key := range []string{"kind", "level", "message"} {
				if v, isText := row[key].(string); isText {
					kept[key] = v
				}
			}
			line = kept
		} else if _, isText := line.(string); !isText {
			return map[string]any{"ok": false, "error": "protocol-error", "message": "invalid native log row"}
		}
		available -= runjson.Size(line) + 1
		if available < 0 {
			out["truncated"] = true
			break
		}
		newest = append(newest, line)
	}
	kept := make([]any, 0, len(newest))
	for i := len(newest) - 1; i >= 0; i-- {
		kept = append(kept, newest[i])
	}
	out["lines"] = kept
	b.mu.Lock()
	b.logCursors[cursorKey(c, source)] = cursor
	b.mu.Unlock()
	return out
}

// imageRoom says whether the run may attach another picture (a take still open holds one).
func (b *Broker) imageRoom() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.imageRoomLocked()
}

func (b *Broker) imageRoomLocked() bool {
	held := 0
	if b.activeTake != nil {
		held = 1
	}
	return len(b.images)+held < maxRunImages
}

// captureImage attaches one base64 PNG, shrunk to fit cap, when the run has room (Broker._capture_image), and names its file in result
// (nil: nowhere).
func (b *Broker) captureImage(result map[string]any, encoded any, reason string, limit int) bool {
	text, isText := encoded.(string)
	if !isText || !b.imageRoom() {
		return false
	}
	png, err := base64.StdEncoding.Strict().DecodeString(text)
	if err != nil {
		return false
	}
	fitted, note := pictures.FitPNG(png, limit)
	if fitted == nil {
		return false
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.imageRoomLocked() {
		return false
	}
	b.images = append(b.images, pictures.ImageBlock(fitted))
	b.keepPicture(result, png)
	scaled, shrunk := note["scaled_to"].([]any)
	if reason != "" || shrunk {
		why := reason
		if why == "" && len(scaled) == 2 {
			why = fmt.Sprintf("shrunk to %sx%s", pyStr(scaled[0]), pyStr(scaled[1]))
		}
		b.reasons = append(b.reasons, map[string]any{"index": len(b.images), "reason": why})
	}
	return true
}

// lookReply decides a look's picture: the one asked for, or the one the screen's change earns (Broker._look_reply). A run that has
// attached its three answers the look all the same, names the picture's file, and says why it is not attached: what the script read before
// stays its own.
func (b *Broker) lookReply(result, args map[string]any) {
	current := pictures.TakePresented(result)
	explicit := runjson.Truthy(args["image"]) || args["zoom"] != nil || runjson.Truthy(args["diff"])
	room := b.imageRoom()
	inline := result["png_b64"]
	delete(result, "png_b64")
	b.mu.Lock()
	afterAction := b.afterAction
	last := b.lastPresent
	b.mu.Unlock()
	if previous, ok := result["previous_input"].(map[string]any); afterAction != pictures.NoAction && ok {
		if effect, _ := previous["effect"].(map[string]any); effect != nil && runjson.IsFalse(effect["screen_changed"]) {
			afterAction = pictures.AfterUnchanged
		}
	}
	png := pictures.Perceive(result, current, last, runjson.Truthy(args["diff"]), b.opts.CaptureImages && !explicit,
		room && b.opts.CaptureImages, afterAction)
	b.mu.Lock()
	b.lastPresent, b.afterAction = current, pictures.NoAction
	b.mu.Unlock()
	if b.opts.CaptureImages && !room && (explicit || runjson.Truthy(result["image_reason"])) {
		b.fileOnly(result, inline)
		delete(result, "path")
		return
	}
	if b.opts.CaptureImages && (runjson.Truthy(inline) || png != nil || runjson.Truthy(args["image"]) || args["zoom"] != nil) {
		encoded := inline
		if !runjson.Truthy(inline) {
			encoded = nil
			if png != nil {
				encoded = base64.StdEncoding.EncodeToString(png)
			}
		}
		limit := maxRunImageBytes
		if args["scale"] == "native" {
			limit = nativeImageBytes
		}
		reason, _ := result["image_reason"].(string)
		attached := b.captureImage(result, encoded, reason, limit)
		result["image_attached"] = attached
		if !attached {
			result["image_error"] = "unavailable"
		}
	}
	delete(result, "path")
}

// expectImage attaches the screen of an unmet expectation (Broker._expect_image). A caller that takes no picture gets its file.
func (b *Broker) expectImage(result map[string]any) {
	if result["error"] != "expectation" {
		return
	}
	if !b.opts.CaptureImages {
		b.expectFile(result)
		return
	}
	result["image_reason"] = "failed-expectation"
	if !b.imageRoom() {
		result["image_error"] = "budget"
		return
	}
	result["image_attached"] = b.captureImage(result, result["png_b64"], "failed-expectation", maxRunImageBytes)
}

// filmImage attaches the sheet of an input with {frames: N}, or names its file to a caller that takes no picture.
func (b *Broker) filmImage(result map[string]any) {
	film, _ := result["frames"].(map[string]any)
	if film == nil {
		return
	}
	encoded := film["png_b64"]
	delete(film, "png_b64")
	kept, _ := film["sheet"].(string)
	text, _ := encoded.(string)
	switch {
	case text == "" && kept == "": // the film has no picture, and its note says why
	case text == "":
		b.mu.Lock()
		defer b.mu.Unlock()
		if b.keepsPicturesLocked() {
			b.imagePaths = append(b.imagePaths, kept)
		}
	case b.opts.CaptureImages && b.imageRoom():
		film["image_attached"] = b.captureImage(film, text, "frames", maxRunImageBytes)
	default:
		b.fileOnly(film, text)
	}
}

// expectFile names the picture of an unmet expectation among the run's files: the one that the expectation kept, else one of its own.
func (b *Broker) expectFile(result map[string]any) {
	encoded, _ := result["png_b64"].(string)
	png, err := base64.StdEncoding.Strict().DecodeString(encoded)
	b.mu.Lock()
	defer b.mu.Unlock()
	if kept, _ := result["screenshot"].(string); kept != "" {
		if b.keepsPicturesLocked() {
			b.imagePaths = append(b.imagePaths, kept)
		}
		return
	}
	if err == nil && len(png) != 0 {
		b.keepPicture(nil, png)
	}
}

// expectTimeout says which timeout a met expectation had and, past half of it, that it was slow (Broker._expect_timeout).
func expectTimeout(met, given any) {
	result, ok := met.(map[string]any)
	if !ok || !has(result, "met") {
		return
	}
	used := expectTimeoutS
	if runjson.Truthy(given) {
		if f, err := strconv.ParseFloat(strings.TrimSuffix(pyStr(given), "s"), 64); err == nil {
			used = f
		}
	}
	result["timeout_s"] = runjson.Float(used)
	if !runjson.Truthy(given) {
		result["timeout_default"] = true
	}
	if waited, isNum := runjson.Number(result["waited_app_ms"]); isNum && waited != 0 && waited/1000 > used/2 {
		result["slow"] = map[string]any{"waited_s": runjson.Round1(waited / 1000), "timeout_s": runjson.Float(used)}
	}
}

// diagnose attaches the screen's rows to the failure that ended the run, charged like a call (Broker._diagnose).
func (b *Broker) diagnose(ctx context.Context, c *call, op string, res map[string]any) {
	b.mu.Lock()
	failure := b.firstFailure
	b.mu.Unlock()
	if failure == nil {
		return
	}
	rows, hasRows := res["rows"]
	if !b.scoped && (!hasRows || rows == nil) && !privateFailureOp(op) && op != "rows" && op != "logs" && op != "autopsy" {
		b.mu.Lock()
		b.calls++ // the limit counts it, the answer does not
		b.looks++
		over := b.calls > b.opts.MaxCalls
		b.mu.Unlock()
		late := !b.opts.Deadline.IsZero() && !time.Now().Before(b.opts.Deadline)
		if !over && !late {
			snap, ok := b.runCLI(ctx, c, []string{"look", "--only", "all"}, CallOptions{}).(map[string]any)
			if ok && runjson.Truthy(snap["ok"]) && runjson.Size(snap) <= MaxCallReplyBytes {
				rows = snap["rows"]
			}
		}
	}
	if rows != nil {
		res["rows"] = rows
	}
	b.mu.Lock()
	failure["rows"] = rows
	b.mu.Unlock()
}
