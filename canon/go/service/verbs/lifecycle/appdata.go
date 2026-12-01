package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"strings"
	"time"

	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// answer is the runtime's document for a doctor call as the verb's own: the document, or the runtime's refusal as the CLI made it.
func (r *Reads) answer(ctx context.Context, c *service.Request, started time.Time, q *ports.DoctorQuery) (map[string]any, *service.Reply, error) {
	if r.State == nil {
		reply, err := r.stepFailure(c, "doctor", started, errors.New("no runtime state"))
		return map[string]any{}, &reply, err
	}
	doc, err := r.State.Doctor(ctx, r.asker(c), q)
	if err != nil {
		reply, ferr := r.stepFailure(c, "doctor", started, err)
		return map[string]any{}, &reply, ferr
	}
	res, err := stepAnswerOf(doc)
	if err != nil {
		reply, ferr := r.stepFailure(c, "doctor", started, err)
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
