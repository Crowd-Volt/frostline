package lifecycleverbs

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// pushMaxBytes is the most one push takes, a file or a whole tar; pushMaxPlist is the most of an app's Info.plist it reads.
const (
	pushMaxBytes = 64 << 20
	pushMaxPlist = 1 << 20
)

// Push serves `frostline push-file` (frostline_core.cmd_push_file): a file, or a folder, the caller sends goes into an app's home
// as `xcrun simctl` does it: the saved data of the app on this device, which the next launch restores, and the running app's
// home at once when the app is up on the device. It needs the owner of the device; the same push twice leaves the same files.
type Push struct {
	Files  ports.AppFiles
	Budget PushBudget
	Reads
}

// PushBudget holds room for one push's staged input: its size, its folder depth, whether it is a tar. Release ends that hold.
type PushBudget struct {
	Reserve func(ctx context.Context, account string, uid uint32, size int64, depth int, tree bool) (uint64, error)
	Release func(hold uint64)
}

// Native is `push-file`, ready to register. It writes into an app's home, so it needs a device the caller owns; what that means
// for a device nobody has started, or one that runs a session from before accounts, depends on the device's live state, which
// the handler asks first (frostline_users.device_check), so it takes the late write gate.
func (h *Push) Native() service.Native {
	return service.Native{Name: "push-file", Handle: h.Handle, Repeat: service.Converges, Gate: service.LateWrite, OwnDevice: true}
}

const pushNext = "frostline help push-file"

func (h *Push) refuse(c *service.Request, started time.Time, class, what, next string) (service.Reply, error) {
	return h.refuseApp(c, "push-file", started, &ports.AppError{Class: class, What: what, Next: next}, nil)
}

// Handle answers one push-file call.
func (h *Push) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.PushFileArgs](c.Args)
	if !ok || args.App == nil || args.Source == nil {
		return service.Reply{}, failure(wire.CodeUsage, "push-file takes an app and something to push")
	}
	w := h.who(c)
	device, force := string(c.Device), c.Args.Force()
	if what, next, denied, err := h.deviceDenial(ctx, w, device, force, c.RunOwnerOnly); err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's records could not be read")
	} else if denied {
		return h.refuse(c, started, "permission", what, next)
	}
	to := "documents"
	if args.To != nil {
		to = *args.To
	}
	app, bundle, shown, refusal, err := h.target(c, w, *args.App)
	switch {
	case err != nil:
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the app registry could not be read")
	case refusal != nil:
		return h.refuseApp(c, "push-file", started, refusal, nil)
	}
	key := lifecycle.PushDataKey(w.Team, w.Account, device, authz.DefaultDevice(w.Account, h.Facts))
	if w.Team && force && w.Admin { // an admin's --force acts on the data of the device's owner
		if owners, ownersErr := h.Owners(ctx); ownersErr == nil && owners[device] != "" {
			key = lifecycle.PushDataKey(true, owners[device], device, authz.DefaultDevice(owners[device], h.Facts))
		}
	}
	store := h.Files.Store(key, bundle)
	if store == "" {
		return h.refuse(c, started, "usage", fmt.Sprintf("bundle id %s cannot name a data store", observe.PyRepr(bundle)), pushNext)
	}
	dest := deref0(args.Dest)
	in, hold, refusal := h.input(ctx, c, *args.Source, dest, to)
	if refusal != nil {
		return h.refuseApp(c, "push-file", started, refusal, nil)
	}
	defer h.Budget.Release(hold)
	staged, err := h.Files.Stage(ctx, in)
	if err != nil {
		var refused *ports.AppError
		if errors.As(err, &refused) {
			return h.refuseApp(c, "push-file", started, refused, nil)
		}
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the source could not be staged")
	}
	defer func() { _ = staged.Close() }()
	entries := staged.Entries()
	names := make([]string, len(entries))
	for i, e := range entries {
		names[i] = e.Name
	}
	rels, err := lifecycle.PushDestination(names, dest, to)
	if err != nil {
		return h.refuse(c, started, "usage", err.Error(), pushNext)
	}
	targets := make([]ports.PushTarget, len(entries))
	for i, e := range entries {
		targets[i] = ports.PushTarget{Entry: e.Name, Rel: rels[i], Dir: e.Dir}
	}
	homes := ports.PushHomes{Store: store}
	live, err := h.live(ctx, device, store)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the session records could not be read")
	}
	homes.Live = live
	wrote, err := staged.Publish(ctx, homes, targets)
	if err != nil {
		var refused *ports.AppError
		if errors.As(err, &refused) {
			return h.refuseApp(c, "push-file", started, refused, nil)
		}
		if ctx.Err() != nil {
			return service.Reply{}, failure(wire.CodeDeviceFailure, "the push was cancelled")
		}
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the push could not be published")
	}
	rows := make([]map[string]any, len(targets))
	for i, t := range targets {
		rows[i] = map[string]any{"name": t.Entry, "path": t.Rel, "files": wrote[i].Files, "bytes": wrote[i].Bytes, "saved": wrote[i].Saved}
		if wrote[i].Running {
			rows[i]["running"] = true
		}
	}
	res := map[string]any{"ok": true, "app": filepath.Base(app), "bundle_id": bundle, "device": key, "to": to, "pushed": rows,
		"running": live != "", "next": nil}
	if live == "" {
		res["next"] = fmt.Sprintf("frostline up %s (it finds the files in its home)", lifecycle.ShellQuote(strings.TrimSuffix(filepath.Base(shown), ".app")))
	}
	return h.reply(c, "push-file", started, res, func(m status.Marks) []string { return pushLines(m, res, rows) })
}

// target is the app the caller names and its bundle id: the Info.plist the front sent for an app given by path, else the
// registry's own answer for the name (the caller's apps, then the shared ones). shown is the name the answer uses.
func (h *Push) target(c *service.Request, w who, name string) (app, bundle, shown string, refusal *ports.AppError, err error) {
	owner := ""
	if w.Team {
		owner = w.Account
	}
	if c.InputApp != nil {
		var plist bytes.Buffer
		if _, qErr := wire.Quarantine(&plist, c.InputApp, pushMaxPlist); qErr != nil {
			return "", "", "", &ports.AppError{Class: "usage", What: "cannot read the bundle id of " + name, Next: pushNext}, nil
		}
		info, parsed := observe.ParseAppInfo(plist.Bytes())
		if !parsed || info.BundleID == nil || *info.BundleID == "" {
			return "", "", "", &ports.AppError{Class: "usage", What: "cannot read the bundle id of " + name, Next: pushNext}, nil
		}
		return name, *info.BundleID, name, nil, nil
	}
	listed, err := h.Apps(owner)
	if err != nil {
		return "", "", "", nil, fmt.Errorf("list the apps: %w", err)
	}
	if filepath.IsAbs(name) { // an app of the registry named by its folder: the caller's own or a shared one, never another's
		for i := range listed {
			if listed[i].Path == name {
				return pickBundle(&listed[i], name)
			}
		}
		return "", "", "", &ports.AppError{Class: "permission", What: "that path is in the installed-app folder but does not name an app of yours or a shared one",
			Next: "frostline apps   (your apps and the shared ones, by name)"}, nil
	}
	hit, found := lifecycle.ResolveApp(listed, name, owner, true)
	if !found {
		return "", "", "", &ports.AppError{Class: "usage", What: "no added app " + observe.PyRepr(name), Next: "frostline apps"}, nil
	}
	return pickBundle(&hit, hit.Path)
}

func pickBundle(app *lifecycle.App, shown string) (string, string, string, *ports.AppError, error) {
	if app.BundleID == nil || *app.BundleID == "" {
		return "", "", "", &ports.AppError{Class: "usage", What: "cannot read the bundle id of " + app.Path, Next: pushNext}, nil
	}
	return app.Path, *app.BundleID, shown, nil, nil
}

// input is what the caller sent, ready to stage, with its room in the archive budget: a file, a tar of the folder it named, or
// (source "-") a tar of several things the front read from the caller's standard input.
func (h *Push) input(ctx context.Context, c *service.Request, source, dest, to string) (ports.PushInput, uint64, *ports.AppError) {
	stage := &ports.AppError{Class: "stage", What: "could not stage push-file: invalid input", Next: "retry through the frostline command"}
	if c.InputFile == nil {
		return ports.PushInput{}, 0, stage
	}
	st, err := c.InputFile.Stat()
	if err != nil {
		return ports.PushInput{}, 0, stage
	}
	in := ports.PushInput{Tree: c.InputKind == wire.FDInDir, Copy: func(dst io.Writer, limit int64) (int64, error) { return wire.Quarantine(dst, c.InputFile, limit) }}
	if source != "-" {
		in.Name = filepath.Base(source)
	} else if !in.Tree { // the front sends stdin as a tar of its items, never as a file
		return ports.PushInput{}, 0, stage
	}
	depth := len(strings.FieldsFunc(dest, func(r rune) bool { return r == '/' }))
	switch to {
	case "home":
	case "files":
		depth += 4
	default:
		depth++ // Documents
	}
	if dest == "" || strings.HasSuffix(dest, "/") {
		depth++ // the caller's basename is appended
	}
	if st.Size() > pushMaxBytes {
		return ports.PushInput{}, 0, &ports.AppError{Class: "usage", What: "push-file takes at most 64 MiB at a time", Next: pushNext}
	}
	hold, err := h.Budget.Reserve(ctx, c.Principal.Account, c.Principal.UID, st.Size(), min(depth, 37), in.Tree)
	if err != nil {
		var full *ports.RoomError
		if errors.As(err, &full) { // a push is the call saved app data counts against: it says what holds the room and how to free it
			stage = &ports.AppError{Class: "stage", What: "could not stage push-file: no room: " + full.What, Next: full.Next}
		}
		return ports.PushInput{}, 0, stage
	}
	return in, hold, nil
}

// live is the running session's prefix when a live session of this device runs this app's saved data, else "".
func (h *Push) live(ctx context.Context, device, store string) (string, error) {
	key := device
	if key == "" {
		key = soloKey
	}
	sessions, err := h.load(ctx)
	if err != nil {
		return "", err
	}
	for _, s := range sessions {
		if s.key != key || terminal(str(s.doc, "state")) || !s.alive {
			continue
		}
		data, _ := s.doc["app_data"].(map[string]any)
		if str(data, "store") == store && str(s.doc, "prefix") != "" {
			return str(s.doc, "prefix"), nil
		}
	}
	return "", nil
}

// deviceDenial is frostline_users.device_check for what authz leaves to the live state: a device nobody owns that a session runs
// (started before accounts) belongs to the admins.
func (h *Push) deviceDenial(ctx context.Context, w who, device string, force, runOwnerOnly bool) (what, next string, denied bool, err error) {
	if !w.Team || w.Account == "" {
		return "", "", false, nil
	}
	if runOwnerOnly { // a Code Mode run reaches only a device its member owns, whatever --force says (run_owner_refusal)
		return h.runDenial(ctx, w, device)
	}
	if w.Admin && force {
		return "", "", false, nil
	}
	owners, err := h.Owners(ctx)
	if err != nil {
		return "", "", false, fmt.Errorf("device owners: %w", err)
	}
	if owners[device] != "" || device == "" {
		return "", "", false, nil // owned: authz decided it
	}
	key := device
	sessions, err := h.load(ctx)
	if err != nil {
		return "", "", false, err
	}
	for _, s := range sessions {
		if s.key != key || terminal(str(s.doc, "state")) || !s.alive {
			continue
		}
		what = fmt.Sprintf("device %s (started before multi-user mode, so it belongs to the admins) is not yours: push-file needs its owner", device)
		if w.Admin {
			return what + " (or --force)", "frostline push-file --force   (you are an admin: act on it anyway)", true, nil
		}
		return what + " or an admin with --force", fmt.Sprintf("frostline push-file   (on your own device, %s; frostline devices shows who owns what)",
			authz.DefaultDevice(w.Account, h.Facts)), true, nil
	}
	return "", "", false, nil
}

// runDenial is frostline_core.run_owner_refusal for push-file: the owner is the live session's own (its run's owner), else the one
// registered for the device; a device nobody owns and nothing runs on is free to the member (authz decided they may start it).
func (h *Push) runDenial(ctx context.Context, w who, device string) (what, next string, denied bool, err error) {
	const denial = "a code-mode run reaches only a device its member owns"
	if device == "" || device == "auto" {
		return denial, "frostline devices", true, nil
	}
	book, err := h.owners(ctx, w)
	if err != nil {
		return "", "", false, fmt.Errorf("device owners: %w", err)
	}
	sessions, err := h.load(ctx)
	if err != nil {
		return "", "", false, err
	}
	for _, s := range sessions {
		if s.key == device && !terminal(str(s.doc, "state")) && s.alive {
			if book.of(s) == w.Account {
				return "", "", false, nil
			}
			return denial, "frostline devices", true, nil
		}
	}
	if owner := book.device[device]; owner == w.Account || owner == "" {
		return "", "", false, nil
	}
	return denial, "frostline devices", true, nil
}

// pushLines is frostline_human.r_push (no colour).
func pushLines(m status.Marks, o map[string]any, rows []map[string]any) []string {
	suffix := ""
	if running, _ := o["running"].(bool); running {
		suffix = " (running: it sees them now)"
	}
	plural := "s"
	if len(rows) == 1 {
		plural = ""
	}
	lines := []string{fmt.Sprintf("%s Pushed %d item%s into %v on device %v%s", m.OK, len(rows), plural, o["app"], o["device"], suffix)}
	for _, r := range rows {
		lines = append(lines, fmt.Sprintf("  %v", r["path"]))
	}
	if next, _ := o["next"].(string); next != "" {
		lines = append(lines, "  Next        "+next)
	}
	return lines
}
