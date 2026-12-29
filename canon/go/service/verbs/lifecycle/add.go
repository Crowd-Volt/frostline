package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// WarmApp is what `add` leaves to the launch machinery once an app is filed: the first launch that does its one-time work
// and the LaunchServices prep. They are the Python CLI's (`_warm-app`) until `up` is Go. Warm is false for a build that was
// kept as it was, or when the caller asked for no warm-up. OwnLocalhost is ports.WarmSpec's.
type WarmApp struct {
	Path         string
	Name         string
	BundleID     string
	Warm         bool
	OwnLocalhost bool
}

// Warmer runs WarmApp as the caller and answers the keys it adds to the reply ("warm", "ls_prep"): at most those two.
type Warmer func(ctx context.Context, c *service.Request, in WarmApp) (map[string]json.RawMessage, error)

// Budget holds room for one call's staged input while it is unpacked (the archive budget's per-caller and per-box limits and the
// disk floor: a caller's calls run side by side, each holding its own room, and one is refused only when the sum would pass
// them). Reserve refuses what does not fit and answers the hold's handle. Resize changes the hold of that handle to the room a
// larger input needs, in one step: if the larger one does not fit the hold stays as it was.
// Release ends the hold of that handle and no other, so a hold is never freed by a call that did not take it. It holds twice
// the size it is asked for: the input and its copy.
type Budget struct {
	// Reserve holds the room of size bytes of archives; entries is how many files, folders and links they make when that is known
	// (-1: not counted, so the worst the size allows).
	Reserve func(ctx context.Context, account string, uid uint32, size int64, entries int) (hold uint64, err error)
	Resize  func(ctx context.Context, account string, hold uint64, size int64) error
	// Fit changes the hold to the room archives of size bytes need once they are known to make entries files, folders and
	// links: bytes for the archives and what is written out of them, and one inode for each entry (a refusal leaves the hold).
	Fit     func(ctx context.Context, account string, hold uint64, size int64, entries int) error
	Release func(hold uint64)
}

// stageRoomRefusal is the refusal of an add whose room was not granted: what is using it and how to free it when the budget
// says so.
func stageRoomRefusal(err error) *ports.AppError {
	var full *ports.RoomError
	if errors.As(err, &full) {
		refused := refusedApp("stage", "could not stage app: no room: "+full.What, full.Step)
		refused.Why = full.Why
		return refused
	}
	return refusedApp("stage", "could not stage app: invalid app input archive", throughCommand())
}

// Add serves `frostline app add` (frostline_commands.lifecycle.add): the caller's app, checked and copied into the registry. It
// has no session and no device. A second add of the same name replaces the first by one atomic exchange, so the registry
// shows the old app or the new one; the same build added twice is kept as it is.
type Add struct {
	Store  ports.AppStore
	Warm   Warmer
	Budget Budget
	Reads
}

// Handle answers one add call.
func (h *Add) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.AppAddArgs](c.Args)
	if !ok || args.Source == nil || c.InputFile == nil {
		return service.Reply{}, failure(wire.CodeUsage, "add takes an app folder or archive to copy")
	}
	src := *args.Source
	force, shared := isSet(args.Force), isSet(args.Shared)
	if shared {
		if refusal := h.Store.SharedRefusal(); refusal != nil {
			return h.refuse(c, started, refusal)
		}
	}
	keep := ""
	if args.Name != nil {
		keep = *args.Name
	} else if strings.HasSuffix(src, ".app") {
		keep = strings.TrimSuffix(filepath.Base(src), ".app")
	}
	if keep != "" {
		if problem := lifecycle.AppNameError(keep); problem != "" {
			return h.refuse(c, started, refusedApp("usage", problem, nextstep.Help("app add")))
		}
	}
	requested, _, _ := strings.Cut(keep, "/")
	namespace := ""
	if strings.Contains(keep, "/") {
		namespace = requested
	}
	if strings.Contains(namespace, ".") {
		return h.refuse(c, started, refusedApp("permission", "app registry namespace account names cannot contain dots",
			nextstep.Words("ask a box administrator for an account without dots")))
	}
	keepCopies, keepProblem := keepArg(args.Keep)
	if keepProblem != "" {
		return h.refuse(c, started, refusedApp("usage", keepProblem, nextstep.Help("app add").Hint("for example --keep 2, or --keep all")))
	}
	sig := ""
	if !force && args.SourceSig != nil {
		sig = *args.SourceSig
	}
	check := isSet(args.Check)
	if keep != "" {
		keep = lifecycle.NamespacedApp(keep, "", shared)
		if kept := h.Store.Kept(keep, sig); kept != nil {
			if check {
				return h.checked(c, started, keep, src, true)
			}
			h.Store.MarkAdded(keep)
			return h.kept(ctx, c, started, kept, isSet(args.OwnLocalhost))
		}
	}
	hold, err := h.reserve(ctx, c, nil)
	if err != nil {
		return h.refuse(c, started, stageRoomRefusal(err))
	}
	defer hold.release()
	prog := h.progress(ctx, c, src)
	defer prog.done()
	prog.at(stepCopy)
	staged, err := h.Store.Stage(ctx, ports.AppStage{Copy: func(dst io.Writer, limit int64) (int64, error) { return wire.Quarantine(dst, c.InputFile, limit) },
		Grow: hold.grow, Admit: hold.admit, Root: filepath.Base(src), Shown: filepath.Base(src), Tree: c.InputKind == wire.FDInDir})
	if errors.Is(err, ports.ErrNoRoom) {
		return h.refuse(c, started, stageRoomRefusal(err))
	}
	if err != nil {
		return h.cliFail(c, started, err)
	}
	defer func() { _ = staged.Close() }()
	if check {
		prog.done()
		name := cmp.Or(keep, lifecycle.NamespacedApp(staged.Stem(), "", shared))
		return h.checked(c, started, name, src, h.Store.SameBuild(name, staged) != nil)
	}
	prog.at(stepFile)
	plan := &ports.AppPlan{Alias: args.Name, Shared: shared, Sig: sig, ResourcesOnly: isSet(args.ResourcesOnly), Source: src, Start: startsUp}
	added, err := h.Store.Install(staged, plan)
	if err != nil {
		return h.cliFail(c, started, err)
	}
	res := h.row(added)
	tellCleared(res, hold.cleared)
	older := h.retireCopies(ctx, added, keepCopies)
	older.into(res)
	bakedJS(res, added.Path)
	unused := h.expireUnused(ctx, added, keepCopies, c.Output != wire.OutputJSON)
	unused.into(res)
	warm := !isSet(args.NoWarm)
	if warm {
		prog.at(stepWarm)
	} else {
		prog.at(stepReady)
	}
	extra := h.warm(ctx, c, WarmApp{Path: added.Path, Name: added.Name, BundleID: deref0(added.Info.BundleID), Warm: warm, OwnLocalhost: isSet(args.OwnLocalhost)})
	for k, v := range extra {
		res[k] = v
	}
	res["ok"] = true
	doesNotStart(res)
	prog.done()
	return h.reply(c, "app add", started, res, func(m status.Marks) []string { return addLines(m, res) })
}

// progress is the add's progress on the caller's stderr (add_progress.go), its ticker started.
func (h *Add) progress(ctx context.Context, c *service.Request, src string) *addProgress {
	return newAddProgress(c.Stderr, c.TTY.Stderr && c.Output != wire.OutputJSON, strings.TrimSuffix(filepath.Base(src), ".app"), h.now).start(ctx)
}

// hold is one add's room in the archive budget: the input file's own size when it is taken, then everything an archive file
// expands to as it is unpacked (the review of #1783, B2). A caller's calls run side by side and each hold has a handle of its
// own: widening it is one step that keeps the narrower hold when the wider one does not fit (the add is then refused, never
// run on), and ending it frees this hold only (the second review, B3).
type hold struct {
	h        *Add
	c        *service.Request
	ctx      context.Context
	may      func() error // whether anything may go to make this room (reserve)
	cleared  string       // the old records that went to make this room
	account  string
	handle   uint64
	file     int64
	unpacked int64
	// entries is how many files, folders and links the staged app takes, and stageEntries more; -1 for an archive file, whose
	// entries are not known before it is unpacked, so the budget holds the most its size allows.
	entries int
}

// stageEntries is what staging takes besides the app's own files: the call's folder, the private copy of the input, the folder it
// is written out into, the app's own, and the file a conversion writes beside the one it replaces.
const stageEntries = 8

// reserve asks the budget for the room that c's build takes. may is asked before anything of the caller's goes to make that room (nil: nobody).
func (h *Add) reserve(ctx context.Context, c *service.Request, may func() error) (*hold, error) {
	st, err := c.InputFile.Stat()
	if err != nil {
		return nil, fmt.Errorf("stat the input: %w", err)
	}
	k := &hold{h: h, c: c, ctx: ctx, may: may, account: c.Principal.Account, file: st.Size(), entries: -1}
	if c.InputKind == wire.FDInDir {
		// A folder's entries are counted before one is written (admit). Until then it holds what staging itself takes: at the worst
		// its size allows (50,016 files from 800 KB up) an account could not start four devices at once from a small app's folder.
		k.entries = stageEntries
	}
	if err := k.take(func() (err error) {
		k.handle, err = h.Budget.Reserve(ctx, k.account, c.Principal.UID, k.file, k.entries)
		return err //nolint:wrapcheck // take's caller wraps it
	}); err != nil {
		return nil, fmt.Errorf("reserve staging room: %w", err)
	}
	return k, nil
}

// take asks the budget for room. On a disk that is too full the runtime clears old records once, as it does for a launch by name,
// and the budget is asked again. A refusal then says what went and what else can go, in the runtime's words. Where the runtime
// cannot say, for a room that is an admin's to make, and for a caller on another machine, whose gc does not reach this disk, the
// budget's own next step stands.
func (k *hold) take(ask func() error) error {
	for {
		err := ask()
		var full *ports.RoomError
		if k.h.State == nil || !errors.As(err, &full) || full.Want == 0 {
			return err
		}
		if k.may != nil && k.may() != nil {
			return err
		}
		out, asked := k.h.State.WayOut(k.ctx, k.h.asker(k.c), full.Free, full.Want)
		if asked != nil {
			return err
		}
		if out.Cleared != "" && k.cleared == "" {
			if k.cleared = out.Cleared; k.c.Stderr != nil {
				_, _ = fmt.Fprintf(k.c.Stderr, "frostline: the disk was too full, so this went first: %s\n", out.Cleared)
			}
			continue
		}
		said := *full
		if way := (nextstep.Said{Next: out.Next, Hint: out.Hint}).Step(); !full.Admin && k.c.Origin != wire.OriginServe && out.Why != "" && !way.IsZero() {
			said.Why, said.Step = out.Why, way
		}
		if k.cleared != "" {
			said.Why = strings.TrimSpace("Cleared already: " + k.cleared + ". " + said.Why)
		}
		return &said
	}
}

// tellCleared puts what went for a call's room into its answer; a person has read it when it went (take).
func tellCleared(answer map[string]any, cleared string) {
	if cleared != "" {
		answer["cleared"] = cleared
	}
}

func (k *hold) release() { k.h.Budget.Release(k.handle) }

// grow widens the hold by bytes of unpacked archive. The budget holds twice what it is asked for, so it is asked for half of
// the input and everything unpacked so far, and never for less than the input alone.
func (k *hold) grow(bytes int64) error {
	k.unpacked += bytes
	return k.widen()
}

// admit widens the hold to the entries a folder has, counted before any is written. A later grow keeps the count.
func (k *hold) admit(entries int) error {
	k.entries = entries + stageEntries
	return k.widen()
}

func (k *hold) widen() error {
	size := max(k.file, (k.file+k.unpacked+1)/2)
	if err := k.take(func() error {
		if k.entries < 0 {
			return k.h.Budget.Resize(k.ctx, k.account, k.handle, size)
		}
		return k.h.Budget.Fit(k.ctx, k.account, k.handle, size, k.entries)
	}); err != nil {
		if ctxErr := k.ctx.Err(); ctxErr != nil {
			return fmt.Errorf("make room to unpack the archive: %w", ctxErr)
		}
		return fmt.Errorf("%w: %w", ports.ErrNoRoom, err)
	}
	return nil
}

// row is the app as `add` answers it: frostline_human.app_info with the owner, byte count and launch settings of a copy
// the caller made.
func (h *Add) row(added *ports.AppAdded) map[string]any {
	info := added.Info
	row := map[string]any{"name": added.Name, "path": added.Path, "bundle_id": info.BundleID, "version": info.Version, "display": info.Display,
		"platforms": info.Platforms, "executable": info.Executable, "bytes": added.Bytes}
	if added.Owner != "" {
		row["owner"] = added.Owner
	}
	if added.Shared > 0 {
		row["shared_bytes"] = added.Shared
	}
	if launch := h.launch(added.Path); launch != nil {
		row["launch"] = launch
	}
	return row
}

// launch is the recipe stored beside the app at path, as the caller may see it (the apps listing's rule).
func (h *Add) launch(path string) json.RawMessage {
	apps, err := h.Apps()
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
func (h *Add) kept(ctx context.Context, c *service.Request, started time.Time, info *lifecycle.AppInfo, ownLocalhost bool) (service.Reply, error) {
	res := map[string]any{"name": info.Name, "path": info.Path, "bundle_id": info.BundleID, "version": info.Version, "display": info.Display,
		"platforms": info.Platforms, "executable": info.Executable, "ok": true, "unchanged": true}
	if launch := h.launch(info.Path); launch != nil {
		res["launch"] = launch
	}
	bakedJS(res, info.Path)
	prog := h.progress(ctx, c, info.Path)
	prog.at(stepReady)
	extra := h.warm(ctx, c, WarmApp{Path: info.Path, Name: info.Name, BundleID: deref0(info.BundleID), OwnLocalhost: ownLocalhost})
	prog.done()
	for k, v := range extra {
		res[k] = v
	}
	return h.reply(c, "app add", started, res, func(m status.Marks) []string { return addLines(m, res) })
}

// checked answers `add --check`: whether the build that the caller has is the one filed as name. Nothing is filed.
func (h *Add) checked(c *service.Request, started time.Time, name, src string, same bool) (service.Reply, error) {
	res := map[string]any{"ok": true, "name": name, "same": same, "message": name + " is added from this very build"}
	if !same {
		res["message"] = "another build is added as " + name
		if _, there := h.Store.Existing(name); !there {
			res["message"] = "no app named " + name + " is added"
		}
		words := []string{"app", "add", src}
		if filepath.Base(src) != name+".app" {
			words = append(words, "--name", name)
		}
		res["next"] = nextstep.Frostline(words...).Hint("it adds this build")
	}
	return h.reply(c, "app add", started, res, func(m status.Marks) []string {
		mark := m.OK
		if !same {
			mark = m.Warn
		}
		return append([]string{mark + " " + res["message"].(string)}, saidNext(res).Lines()...) //nolint:forcetypeassert // set above
	})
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

// warmUp is what the runtime's warm-up launch answered (frostline_commands.lifecycle._warm_launch).
type warmUp struct {
	Message string  `json:"message"`
	Error   string  `json:"error"`
	Run     string  `json:"run"`
	Waited  float64 `json:"waited_s"` // until the launch had answered; Seconds is with the picture taken and the phone stopped
	Seconds float64 `json:"seconds"`
	OK      bool    `json:"ok"`
}

func warmOf(o map[string]any) (warm warmUp) {
	if raw, ok := o["warm"].(json.RawMessage); ok {
		_ = json.Unmarshal(raw, &warm)
	}
	return warm
}

// doesNotStart marks the answer for an app that was added and whose first launch then failed: `starts` false and `why`, which the
// answer shows before the app's own facts (addHead). A warm-up that had no phone, or was skipped, says nothing of the app.
func doesNotStart(res map[string]any) {
	warm := warmOf(res)
	if warm.OK || warm.Error != "launch-failed" || warm.Message == "" {
		return
	}
	res["starts"], res["why"] = false, strings.TrimSuffix(warm.Message, ". The warm-up session has ended.")
	if warm.Run != "" {
		res["next"] = nextstep.Frostline("autopsy", "--run", filepath.Base(warm.Run))
	}
}

// addHead are the keys of an add's answer that a reader must not miss: they stand before the rest, which is in the order of the names.
var addHead = []string{"ok", "starts", "why", "next", "hint"} //nolint:gochecknoglobals // a fixed list

// refused answers an error of the install: a refusal of the caller's app, else a failure of the service.
func (h *Add) cliFail(c *service.Request, started time.Time, err error) (service.Reply, error) {
	var refusal *ports.AppError
	if errors.As(err, &refusal) {
		return h.refuse(c, started, refusal)
	}
	return service.Reply{}, failure(wire.CodeDeviceFailure, "the app could not be added")
}

// refuse answers a refusal of the caller's app (see refuseApp).
func (h *Add) refuse(c *service.Request, started time.Time, e *ports.AppError) (service.Reply, error) {
	return h.refuseApp(c, "app add", started, e, nil)
}

// addLines is frostline_human.r_add (no colour).
func addLines(m status.Marks, o map[string]any) []string {
	name, _ := o["name"].(string)
	display, _ := o["display"].(string)
	if display == "" {
		display = name
	}
	quoted := quoteName(name) // the name is the .app folder's or --name's, pasted into a shell
	if unchanged, _ := o["unchanged"].(bool); unchanged {
		return append([]string{m.OK + " " + display + " is already added from this build; kept as it is  (frostline app add --force copies it again)"},
			append(jsLoopLines(o), "  Launch it:  frostline up "+quoted)...)
	}
	version, _ := o["version"].(*string)
	bundle, _ := o["bundle_id"].(*string)
	bytes, _ := o["bytes"].(int64)
	size := status.HumanBytes(float64(bytes))
	if shared, _ := o["shared_bytes"].(int64); shared > 0 {
		size += ", " + status.HumanBytes(float64(shared)) + " of it shared with apps already here"
	}
	named := display
	if v := deref0(version); v != "" {
		named += " " + v
	}
	lines := []string{fmt.Sprintf("%s Added %s  (%s, %s)", m.OK, named, deref0(bundle), size)}
	warm := warmOf(o)
	switch {
	case o["starts"] == false:
		lines[0] = m.Warn + strings.TrimPrefix(lines[0], m.OK)
		lines = append(lines, "  It does not start: "+fmt.Sprint(o["why"]))
		lines = append(lines, saidNext(o).Lines()...)
		lines = append(append(lines, copiesLines(o)...), jsLoopLines(o)...)
		return slices.Concat(lines, expiredLines(o))
	case warm.OK:
		took := warm.Waited
		if took == 0 {
			took = warm.Seconds
		}
		lines = append(lines, m.OK+" First launch done in "+status.HumanTime(took)+"; the next one is a normal cold start.")
	case warm.Message != "":
		msg := warm.Message
		if len(msg) > 160 {
			msg = msg[:160]
		}
		lines = append(lines, m.Warn+" The warm-up launch did not reach a first screen: "+msg)
		lines = append(lines, nextstep.Frostline("up", name).Hint("when it draws nothing either, autopsy says why").Said("").Lines()...)
	}
	lines = append(lines, copiesLines(o)...)
	lines = append(lines, jsLoopLines(o)...)
	lines = append(lines, expiredLines(o)...)
	return append(lines, "  Launch it:  frostline up "+quoted)
}

// bakedJS marks the reply of an add whose app is a React Native or Expo build with its JS baked in and no dev client
// (lifecycle.BakedJS) with the JS edit loop's two steps: add a dev build once under its own name (so this build stays), then rn up.
func bakedJS(res map[string]any, path string) {
	if path == "" {
		return
	}
	bundle := lifecycle.BakedJS(os.DirFS(path))
	if bundle == "" {
		return
	}
	name, _ := res["name"].(string)
	dev := name + "-dev"
	res["js_loop"] = map[string]any{"baked_js": true, "bundle": bundle, "dev_build": "a Debug simulator build or an expo-dev-client build",
		"add": "frostline app add DEV_BUILD.app --name " + quoteName(dev), "next": nextstep.Frostline("rn", "up", dev)}
}

// quoteName is an app name as a command line takes it: quoted as shlex.quote does.
func quoteName(name string) string { return lifecycle.ShellQuote(name) }

// jsLoopLines is the one line that points a baked-JS build at rn up, from the reply's own steps.
func jsLoopLines(o map[string]any) []string {
	loop, ok := o["js_loop"].(map[string]any)
	if !ok {
		return nil
	}
	bundle, _ := loop["bundle"].(string)
	add, _ := loop["add"].(string)
	next, _ := loop["next"].(string)
	return []string{"  " + lifecycle.RNLoopHint(bundle, add, next)}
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
