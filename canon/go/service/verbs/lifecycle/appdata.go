package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// verbStep runs one of the verb's own words as the caller through `_host-step` (the engine that clones, erases and explains stays
// in the device runtime). The core has already checked the call: the words are the validated, canonical argv. force is the
// call's --force, which an admin uses on another member's device.
func (r *Reads) verbStep(ctx context.Context, c *service.Request, phase string, force bool) (map[string]json.RawMessage, error) {
	if r.Steps == nil {
		return nil, fmt.Errorf("no host steps")
	}
	words, err := json.Marshal(append([]string{}, c.Args.Argv()...))
	if err != nil {
		return nil, fmt.Errorf("the %s words: %w", phase, err)
	}
	t := target(c, string(c.Device))
	t.Force, t.RunOwnerOnly = force, c.RunOwnerOnly
	return r.Steps.Step(ctx, t, phase, "--arg", string(words))
}

// answer is a step's answer as the verb's own: the answer, or the step's refusal as the CLI made it.
func (r *Reads) answer(ctx context.Context, c *service.Request, cmd, phase string, started time.Time, force bool) (map[string]any, *service.Reply, error) {
	obj, err := r.verbStep(ctx, c, phase, force)
	if err != nil {
		reply, ferr := r.stepFailure(c, cmd, started, err)
		return map[string]any{}, &reply, ferr
	}
	res, err := stepAnswerOf(obj)
	if err != nil {
		reply, ferr := r.stepFailure(c, cmd, started, err)
		return map[string]any{}, &reply, ferr
	}
	return res, nil, nil
}

// refuseUsage answers a call whose words the verb cannot take.
func (r *Reads) refuseUsage(c *service.Request, cmd string, started time.Time, message, next string) service.Reply {
	fields := map[string]json.RawMessage{}
	if next != "" {
		fields["next"], _ = json.Marshal(next) //nolint:errchkjson // a string
	}
	return r.refuseLaunch(c, cmd, started, failWithRaw("usage", message, fields))
}

// pathish is frostline_core._pathish without the look at the caller's folder: an APP argument that names a path, not an added
// app's name, OWNER/NAME or a bundle id. The core never takes a caller's path for an app: it reads only the registry.
func pathish(x string) bool {
	return x != "" && x != "-" && (filepath.IsAbs(x) || strings.HasPrefix(x, "./") || strings.HasPrefix(x, "../") || strings.HasPrefix(x, "~") ||
		strings.ContainsRune(x, 0) || len(x) > 255)
}

// Data serves `frostline data` (frostline_commands/lifecycle.data): the apps' saved data, listed or erased for the caller's own
// device. A member lists their own; an erase of an app that is running on that device is refused.
type Data struct{ Reads }

// Native is data, ready to register: erasing what is erased again says so and leaves it so.
func (h *Data) Native() service.Native {
	return service.Native{Name: "data", Handle: h.Handle, Repeat: service.Converges, Gate: service.GrantRequired, OwnDevice: true}
}

// Handle answers one data call.
func (h *Data) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DataArgs](c.Args)
	if !ok {
		return h.refuseUsage(c, "data", started, "data takes list or clear", "frostline data --help"), nil
	}
	switch deref0(args.Action) {
	case "list":
	case "clear":
		switch {
		case isSet(args.All) && deref0(args.Target) != "":
			return h.refuseUsage(c, "data", started, "name the app or give --all, not both", "frostline data clear --help"), nil
		case !isSet(args.All) && deref0(args.Target) == "":
			return h.refuseUsage(c, "data", started, "name the app (its name or bundle id), or --all", "frostline data list"), nil
		case pathish(deref0(args.Target)):
			return h.refuseUsage(c, "data", started, "name the app (its name or bundle id): a path is not taken here", "frostline apps"), nil
		}
	default:
		return h.refuseUsage(c, "data", started, "data takes list or clear", "frostline data --help"), nil
	}
	res, refused, err := h.answer(ctx, c, "data", "data", started, isSet(args.Force))
	if refused != nil || err != nil {
		return replyOr(refused), err
	}
	return h.reply(c, "data", started, res, func(m status.Marks) []string { return dataLines(m, res) })
}

// replyOr is the reply of a refusal that was made, else the empty one (the error is the answer then).
func replyOr(r *service.Reply) service.Reply {
	if r == nil {
		return service.Reply{}
	}
	return *r
}

// refuseRead answers a call a device gate refuses, in the shape the step's own refusal has.
func (r *Reads) refuseRead(c *service.Request, cmd string, started time.Time, d *authz.Denial) service.Reply {
	f := service.DenialFailure(d)
	if f.Next == "" && !d.NotStarted {
		f.Next = "frostline devices"
	}
	return r.refuseLaunch(c, cmd, started, f)
}

// dataLines is frostline_human.r_data.
func dataLines(m status.Marks, o map[string]any) []string {
	if cleared, ok := o["cleared"].([]any); ok {
		var lines []string
		for _, row := range cleared {
			r, _ := row.(map[string]any)
			if r["cleared"] != nil && r["cleared"] != false {
				lines = append(lines, fmt.Sprintf("%s Erased %s on device %s", m.OK, strField(r, "bundle_id"), strField(r, "device")))
			}
		}
		if len(lines) == 0 {
			note := strField(o, "note")
			if note == "" {
				note = "Nothing to erase"
			}
			lines = []string{note}
		}
		return lines
	}
	rows, _ := o["data"].([]any)
	if len(rows) == 0 {
		return []string{"No saved app data yet. An app keeps its data from one `frostline up` to the next."}
	}
	width := 0
	for _, row := range rows {
		r, _ := row.(map[string]any)
		width = max(width, len([]rune(strField(r, "bundle_id"))))
	}
	var lines []string
	for _, row := range rows {
		r, _ := row.(map[string]any)
		lines = append(lines, fmt.Sprintf("%-10s %-*s  %7.1f MB  %s", strField(r, "device"), width, strField(r, "bundle_id"), num(r, "bytes")/1e6, strField(r, "saved_at")))
	}
	return append(lines, "Erase one: frostline data clear NAME   (or: frostline up NAME --clear-state)")
}

// snapshotName is frostline_core._snapshot_path's rule: a snapshot is a folder of the caller's own, and its name never reaches a
// path with a separator, a dot or a leading hyphen in it.
var snapshotName = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,63}$`) //nolint:gochecknoglobals // a compiled constant

// Snapshot serves `frostline snapshot` (frostline_core.cmd_snapshot and cmd_app_data_snapshot): save, restore, list and remove
// the caller's named app-data snapshots, or, with no action, write a thread snapshot of the running session.
type Snapshot struct{ Reads }

// Native is snapshot, ready to register. It is a late read for authz (the thread snapshot reads the session), so the handler
// gates every form itself (Snapshot.gate); the step checks again, as before.
func (h *Snapshot) Native() service.Native {
	return service.Native{Name: "snapshot", Handle: h.Handle, Repeat: service.ReadOnly, Gate: service.LateRead, Read: service.ReadHanded, OnLiveDevice: true}
}

// Handle answers one snapshot call.
func (h *Snapshot) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	action, name, app, force := "", "", "", false
	switch args := service.TypedArguments(c.Args).(type) {
	case *schema.SnapshotArgs:
		if args != nil {
			action, force = deref0(args.Action), isSet(args.Force)
		}
	case *schema.SnapshotListArgs:
		if args != nil {
			action, force = deref0(args.Action), isSet(args.Force)
		}
	case *schema.SnapshotSaveArgs:
		if args != nil {
			action, name, app, force = deref0(args.Action), deref0(args.SnapshotName), deref0(args.SnapshotApp), isSet(args.Force)
		}
	case *schema.SnapshotRestoreArgs:
		if args != nil {
			action, name, force = deref0(args.Action), deref0(args.SnapshotName), isSet(args.Force)
		}
	case *schema.SnapshotRmArgs:
		if args != nil {
			action, name, force = deref0(args.Action), deref0(args.SnapshotName), isSet(args.Force)
		}
	default: // a form this verb does not know is never judged as another one
		return h.refuseUsage(c, "snapshot", started, "snapshot takes save, restore, list or rm", "frostline snapshot --help"), nil
	}
	switch action {
	case "", "list":
		if deref0(snapshotOut(c)) != "" {
			return h.refuseUsage(c, "snapshot", started, "the thread snapshot is kept in the run folder: --out is not taken here", "frostline artifacts list"), nil
		}
	case "save", "restore", "rm":
		if !snapshotName.MatchString(name) {
			return h.refuseUsage(c, "snapshot", started, "snapshot names use 1 to 64 ASCII letters, digits or hyphens and start with a letter or digit", "frostline snapshot list"), nil
		}
		if action == "save" && (app == "" || pathish(app)) {
			return h.refuseUsage(c, "snapshot", started, "give an added app name or a valid bundle ID", "frostline apps"), nil
		}
	default:
		return h.refuseUsage(c, "snapshot", started, "snapshot takes save, restore, list or rm", "frostline snapshot --help"), nil
	}
	if err := h.gate(ctx, c, action, force); err != nil {
		var denial *authz.Denial
		if errors.As(err, &denial) {
			return h.refuseRead(c, "snapshot", started, denial), nil
		}
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session record could not be read; nothing was done")
	}
	res, refused, err := h.answer(ctx, c, "snapshot", "snapshot", started, force)
	if refused != nil || err != nil {
		return replyOr(refused), err
	}
	return h.reply(c, "snapshot", started, res, func(m status.Marks) []string { return snapshotLines(m, res) })
}

// snapshotLines is the human words of a snapshot answer: the caller's snapshots, one saved, one restored or removed, or the thread
// snapshot of the running session.
func snapshotLines(m status.Marks, o map[string]any) []string {
	name, bundle := strField(o, "snapshot"), strField(o, "bundle_id")
	switch strField(o, "action") {
	case "list":
		rows, _ := o["snapshots"].([]any)
		if len(rows) == 0 {
			return []string{"No snapshots yet.", "  Next  " + strField(o, "next")}
		}
		var lines []string
		for _, row := range rows {
			r, _ := row.(map[string]any)
			lines = append(lines, fmt.Sprintf("%-24s %-32s %7.1f MB  %s", strField(r, "name"), strField(r, "bundle_id"), num(r, "bytes")/1e6, strField(r, "saved_at")))
		}
		return append(lines, "  Next  "+strField(o, "next"))
	case "rm":
		return []string{fmt.Sprintf("%s Removed snapshot %s", m.OK, strField(o, "removed"))}
	case "save":
		return []string{fmt.Sprintf("%s Saved snapshot %s of %s", m.OK, name, bundle)}
	case "restore":
		return []string{fmt.Sprintf("%s Restored snapshot %s into %s on device %s", m.OK, name, bundle, strField(o, "device"))}
	}
	return []string{fmt.Sprintf("%s Snapshot of the running session in %s", m.OK, strField(o, "snapshot"))}
}

// snapshotOut is the --out of a snapshot call, whichever form it was decoded as.
func snapshotOut(c *service.Request) *string {
	switch args := service.TypedArguments(c.Args).(type) {
	case *schema.SnapshotArgs:
		if args != nil {
			return args.Out
		}
	case *schema.SnapshotListArgs:
		if args != nil {
			return args.Out
		}
	case *schema.SnapshotSaveArgs:
		if args != nil {
			return args.Out
		}
	case *schema.SnapshotRestoreArgs:
		if args != nil {
			return args.Out
		}
	case *schema.SnapshotRmArgs:
		if args != nil {
			return args.Out
		}
	}
	return nil
}
