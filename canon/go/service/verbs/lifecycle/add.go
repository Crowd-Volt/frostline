package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// WarmApp is what `add` leaves to the launch machinery once an app is filed: the first launch that does its one-time work
// and the LaunchServices prep. They are the Python CLI's (`_warm-app`) until `up` is Go. Warm is false for a build that was
// kept as it was, or when the caller asked for no warm-up.
type WarmApp struct {
	Path     string
	Name     string
	BundleID string
	Warm     bool
}

// Warmer runs WarmApp as the caller and answers the keys it adds to the reply ("warm", "ls_prep"): at most those two.
type Warmer func(ctx context.Context, c *service.Request, in WarmApp) (map[string]json.RawMessage, error)

// Budget holds room for one caller's staged input while it is unpacked (the archive budget's one-at-a-time, per-caller and
// per-box limits and the disk floor). Reserve refuses what does not fit and answers the hold's handle. Resize changes the hold
// of that handle to the room a larger input needs, in one step: if the larger one does not fit the hold stays as it was.
// Release ends the hold of that handle and no other, so a hold is never freed by a call that did not take it. It holds twice
// the size it is asked for: the input and its copy.
type Budget struct {
	Reserve func(ctx context.Context, account string, uid uint32, size int64) (hold uint64, err error)
	Resize  func(ctx context.Context, account string, hold uint64, size int64) error
	Release func(hold uint64)
}

// Add serves `frostline add` (frostline_commands.lifecycle.add): the caller's app, checked and copied into the registry. It
// has no session and no device. A second add of the same name replaces the first by one atomic exchange, so the registry
// shows the old app or the new one; the same build added twice is kept as it is.
type Add struct {
	Store  ports.AppInstaller
	Warm   Warmer
	Budget Budget
	Reads
}

const addNext = "frostline help add"

// Handle answers one add call.
func (h *Add) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.AddArgs](c.Args)
	if !ok || args.Source == nil || c.InputFile == nil {
		return service.Reply{}, failure(wire.CodeUsage, "add takes an app folder or archive to copy")
	}
	w := h.who(c)
	owner := ""
	if w.Team {
		owner = w.Account // frostline's CALLER on a team box
	}
	src := *args.Source
	force, shared := isSet(args.Force), isSet(args.Shared)
	keep := ""
	if args.Name != nil {
		keep = *args.Name
	} else if strings.HasSuffix(src, ".app") {
		keep = strings.TrimSuffix(filepath.Base(src), ".app")
	}
	if keep != "" {
		if problem := lifecycle.AppNameError(keep); problem != "" {
			return h.refuse(c, started, &ports.AppError{Class: "usage", What: problem, Next: addNext})
		}
	}
	requested, _, _ := strings.Cut(keep, "/")
	hasOwner := strings.Contains(keep, "/")
	if owner != "" && !w.Admin && (shared || (hasOwner && requested != owner)) {
		return h.refuse(c, started, &ports.AppError{Class: "permission", What: "member app uploads must use the caller's own registry namespace", Next: addNext})
	}
	namespace := ""
	switch {
	case hasOwner:
		namespace = requested
	case !shared:
		namespace = owner
	}
	if strings.Contains(namespace, ".") {
		return h.refuse(c, started, &ports.AppError{Class: "permission", What: "app registry namespace account names cannot contain dots",
			Next: "ask a box administrator for an account without dots"})
	}
	sig := ""
	if !force && args.SourceSig != nil {
		sig = *args.SourceSig
	}
	check := func(app lifecycle.InstalledApp) *lifecycle.AppRefusal {
		if owner == "" {
			return nil
		}
		return lifecycle.CheckAppOwner(app, owner, w.Admin, force, "add")
	}
	if keep != "" {
		keep = lifecycle.NamespacedApp(keep, owner, shared)
		existing, exists := h.Store.Existing(keep)
		if exists {
			if refused := check(existing); refused != nil {
				return h.refuse(c, started, &ports.AppError{Class: "permission", What: refused.Message, Next: refused.Next})
			}
		}
		if prefix, rest, qualified := strings.Cut(keep, "/"); owner != "" && qualified && prefix != owner && !exists && (!w.Admin || !force) {
			return h.refuse(c, started, &ports.AppError{Class: "permission",
				What: fmt.Sprintf("only %s (or an admin with --force) adds apps under %s/", prefix, prefix),
				Next: fmt.Sprintf("frostline add %s --name %s", src, rest)})
		}
		if kept := h.Store.Kept(keep, sig); kept != nil {
			h.Store.MarkAdded(keep)
			return h.kept(ctx, c, started, kept, w)
		}
	}
	hold, err := h.reserve(ctx, c)
	if err != nil {
		return h.refuse(c, started, &ports.AppError{Class: "stage", What: "could not stage app: invalid app input archive", Next: "retry through the frostline command"})
	}
	defer hold.release()
	staged, err := h.Store.Stage(ctx, ports.AppStage{Copy: func(dst io.Writer, limit int64) (int64, error) { return wire.Quarantine(dst, c.InputFile, limit) }, Grow: hold.grow, Root: filepath.Base(src), Shown: filepath.Base(src), Tree: c.InputKind == wire.FDInDir})
	if err != nil {
		return h.refused(c, started, err)
	}
	defer func() { _ = staged.Close() }()
	plan := &ports.AppPlan{Alias: args.Name, Owner: owner, Shared: shared, Sig: sig, ResourcesOnly: isSet(args.ResourcesOnly)}
	if owner != "" {
		plan.Check = check
		if shared {
			plan.AddedBy = owner
		}
	}
	added, err := h.Store.Install(staged, plan)
	if err != nil {
		return h.refused(c, started, err)
	}
	res := h.row(added, w)
	extra := h.warm(ctx, c, WarmApp{Path: added.Path, Name: added.Name, BundleID: deref0(added.Info.BundleID), Warm: !isSet(args.NoWarm)})
	for k, v := range extra {
		res[k] = v
	}
	res["ok"] = true
	return h.reply(c, "add", started, res, func(m status.Marks) []string { return addLines(m, res) })
}

// hold is one add's room in the archive budget: the input file's own size when it is taken, then everything an archive file
// expands to as it is unpacked (the review of #1783, B2). The budget gives one caller one hold at a time and the hold has a
// handle of its own: widening it is one step that keeps the narrower hold when the wider one does not fit (the add is then
// refused, never run on), and ending it frees this hold only (the second review, B3).
type hold struct {
	h        *Add
	ctx      context.Context
	account  string
	handle   uint64
	file     int64
	unpacked int64
}

func (h *Add) reserve(ctx context.Context, c *service.Request) (*hold, error) {
	st, err := c.InputFile.Stat()
	if err != nil {
		return nil, fmt.Errorf("stat the input: %w", err)
	}
	k := &hold{h: h, ctx: ctx, account: c.Principal.Account, file: st.Size()}
	handle, err := h.Budget.Reserve(ctx, k.account, c.Principal.UID, k.file)
	if err != nil {
		return nil, fmt.Errorf("reserve staging room: %w", err)
	}
	k.handle = handle
	return k, nil
}

func (k *hold) release() { k.h.Budget.Release(k.handle) }

// grow widens the hold by bytes of unpacked archive. The budget holds twice what it is asked for, so it is asked for half of
// the input and everything unpacked so far, and never for less than the input alone.
func (k *hold) grow(bytes int64) error {
	k.unpacked += bytes
	if err := k.h.Budget.Resize(k.ctx, k.account, k.handle, max(k.file, (k.file+k.unpacked+1)/2)); err != nil {
		if ctxErr := k.ctx.Err(); ctxErr != nil {
			return fmt.Errorf("make room to unpack the archive: %w", ctxErr)
		}
		return fmt.Errorf("%w: %w", ports.ErrNoRoom, err)
	}
	return nil
}

// row is the app as `add` answers it: frostline_human.app_info with the owner, byte count and launch settings of a copy
// the caller made.
func (h *Add) row(added *ports.AppAdded, w who) map[string]any {
	info := added.Info
	row := map[string]any{"name": added.Name, "path": added.Path, "bundle_id": info.BundleID, "version": info.Version, "display": info.Display,
		"platforms": info.Platforms, "executable": info.Executable, "bytes": added.Bytes}
	if added.Owner != "" {
		row["owner"] = added.Owner
	}
	if launch := h.launch(added.Path, w); launch != nil {
		row["launch"] = launch
	}
	return row
}

// launch is the recipe stored beside the app at path, as the caller may see it (the apps listing's rule).
func (h *Add) launch(path string, w who) json.RawMessage {
	apps, err := h.Apps(w.Account)
	if err != nil {
		return nil
	}
	for i := range apps {
		if apps[i].Path == path {
			return apps[i].Launch
		}
	}
	return nil
}

// kept answers an add of a build already filed and untouched: the registry's own row, no copy and no warm-up.
func (h *Add) kept(ctx context.Context, c *service.Request, started time.Time, info *lifecycle.AppInfo, w who) (service.Reply, error) {
	res := map[string]any{"name": info.Name, "path": info.Path, "bundle_id": info.BundleID, "version": info.Version, "display": info.Display,
		"platforms": info.Platforms, "executable": info.Executable, "ok": true, "unchanged": true}
	if launch := h.launch(info.Path, w); launch != nil {
		res["launch"] = launch
	}
	for k, v := range h.warm(ctx, c, WarmApp{Path: info.Path, Name: info.Name, BundleID: deref0(info.BundleID)}) {
		res[k] = v
	}
	return h.reply(c, "add", started, res, func(m status.Marks) []string { return addLines(m, res) })
}

// warm runs the launch part of an add. A warm-up that could not report is told as a failed warm-up, never as a failed add.
func (h *Add) warm(ctx context.Context, c *service.Request, in WarmApp) map[string]json.RawMessage {
	if h.Warm == nil {
		return nil
	}
	out, err := h.Warm(ctx, c, in)
	if err != nil {
		if !in.Warm {
			return nil
		}
		failed, _ := json.Marshal(map[string]any{"ok": false, "message": "the warm-up did not report: " + err.Error()})
		return map[string]json.RawMessage{"warm": failed}
	}
	return out
}

// refused answers an error of the install: a refusal of the caller's app, else a failure of the service.
func (h *Add) refused(c *service.Request, started time.Time, err error) (service.Reply, error) {
	var refusal *ports.AppError
	if errors.As(err, &refusal) {
		return h.refuse(c, started, refusal)
	}
	return service.Reply{}, failure(wire.CodeDeviceFailure, "the app could not be added")
}

// refuse is frostline_core's Fail for a refusal of the caller's app: the JSON object on stdout with its class, the human
// words on stderr, and the exit of its class (usage and permission 2, stage 125).
func (h *Add) refuse(c *service.Request, started time.Time, e *ports.AppError) (service.Reply, error) {
	exit, code := 2, wire.CodeUsage
	switch e.Class {
	case "permission":
		code = wire.CodeDenied
	case "stage":
		exit = 125
	}
	next := e.Next
	if next == "" {
		next = "frostline add --help"
	}
	obj := map[string]any{"ok": false, "cmd": "add", "error": e.Class, "message": e.What, "next": next,
		"ms": round1(float64(h.now().Sub(started).Microseconds()) / 1000)}
	if e.Why != "" {
		obj["why"] = e.Why
	}
	body, err := json.Marshal(obj)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "could not encode add")
	}
	out, text := c.Stdout, string(body)+"\n"
	if c.Output != wire.OutputJSON {
		marks := status.UnicodeMarks
		if h.Marks != nil {
			marks = h.Marks(c)
		}
		out, text = c.Stderr, strings.Join(failureLines(marks, e.What, e.Why, next), "\n")+"\n"
	}
	if out != nil {
		_, _ = fmt.Fprint(out, text)
	}
	return service.Reply{Code: exit, Started: true, Err: &wire.Error{Code: code, Message: e.What, Effect: wire.EffectNone, Data: body}}, nil
}

// failureLines is frostline_human.failure for an add: the sentence, why when the message does not say it, and the next step.
func failureLines(m status.Marks, message, why, next string) []string {
	text := strings.TrimSpace(message)
	if text == "" {
		text = "Something went wrong"
	}
	text = strings.ToUpper(text[:1]) + text[1:]
	if !strings.HasSuffix(text, ".") && !strings.HasSuffix(text, "?") && !strings.HasSuffix(text, "!") && !strings.HasSuffix(text, ")") {
		text += "."
	}
	lines := []string{m.Fail + " " + text}
	if why != "" && !strings.Contains(message, strings.TrimSuffix(why, ".")) {
		lines = append(lines, "  "+why)
	}
	return append(lines, "  Next:  "+next)
}

// addLines is frostline_human.r_add (no colour).
func addLines(m status.Marks, o map[string]any) []string {
	name, _ := o["name"].(string)
	display, _ := o["display"].(string)
	if display == "" {
		display = name
	}
	quoted := name
	if strings.Contains(name, " ") {
		b, _ := json.Marshal(name)
		quoted = string(b)
	}
	if unchanged, _ := o["unchanged"].(bool); unchanged {
		return []string{m.OK + " " + display + " is already added from this build; kept as it is  (frostline add --force copies it again)",
			"  Launch it:  frostline up " + quoted}
	}
	version, _ := o["version"].(*string)
	bundle, _ := o["bundle_id"].(*string)
	bytes, _ := o["bytes"].(int64)
	lines := []string{fmt.Sprintf("%s Added %s %s  (%s, %s)", m.OK, display, deref0(version), deref0(bundle), humanBytes(float64(bytes)))}
	var warm struct {
		FirstFrame *float64 `json:"first_frame_s"`
		Message    string   `json:"message"`
		Screenshot string   `json:"screenshot"`
		Seconds    float64  `json:"seconds"`
		OK         bool     `json:"ok"`
	}
	if raw, ok := o["warm"].(json.RawMessage); ok {
		_ = json.Unmarshal(raw, &warm)
	}
	switch {
	case warm.OK:
		took := warm.Seconds
		if warm.FirstFrame != nil && *warm.FirstFrame != 0 {
			took = *warm.FirstFrame
		}
		lines = append(lines, m.OK+" First launch done in "+status.HumanTime(took)+"; the next one is a normal cold start.")
		if warm.Screenshot != "" {
			lines = append(lines, "  First screen  "+warm.Screenshot)
		}
	case warm.Message != "":
		msg := warm.Message
		if len(msg) > 160 {
			msg = msg[:160]
		}
		nameJSON, _ := json.Marshal(name)
		lines = append(lines, m.Warn+" The warm-up launch did not reach a first screen: "+msg,
			"  Next:  frostline up "+string(nameJSON)+" --doctor   (then frostline doctor)")
	}
	return append(lines, "  Launch it:  frostline up "+quoted)
}

// humanBytes is frostline_ui.human_bytes.
func humanBytes(n float64) string {
	for _, unit := range []string{"B", "KB", "MB", "GB", "TB"} {
		if n < 1000 && n > -1000 || unit == "TB" {
			switch {
			case unit == "B" || unit == "KB":
				return fmt.Sprintf("%d %s", int64(n), unit)
			case n < 100:
				return fmt.Sprintf("%.1f %s", n, unit)
			}
			return fmt.Sprintf("%.0f %s", n, unit)
		}
		n /= 1000
	}
	return ""
}

func isSet(b *bool) bool { return b != nil && *b }

// typedArgs is a call's decoded arguments, as the verb's own type.
func typedArgs[T any, P interface {
	*T
	schema.Arguments
}](args service.Args) (P, bool) {
	typed, ok := service.TypedArguments(args).(P)
	return typed, ok && typed != nil
}

func deref0(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
