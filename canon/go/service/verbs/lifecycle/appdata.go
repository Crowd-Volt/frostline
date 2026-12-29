package lifecycleverbs

import (
	"context"
	"errors"
	"fmt"
	"path/filepath"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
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
func (r *Reads) refuseUsage(c *service.Request, cmd string, started time.Time, message string, next nextstep.Step) service.Reply {
	return r.refuseLaunch(c, cmd, started, cliFail("usage", message, map[string]any{"next": next}))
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

// stateLines is the human words of a state answer: what the apps keep and the caller's snapshots (list), an erase (clear), or one
// snapshot saved, restored or removed.
func stateLines(m status.Marks, o map[string]any) []string {
	if _, ok := o["cleared"]; ok {
		return clearedLines(m, o)
	}
	name, bundle := strField(o, "snapshot"), strField(o, "bundle_id")
	switch strField(o, "action") {
	case "rm":
		return []string{fmt.Sprintf("%s Removed snapshot %s", m.OK, strField(o, "removed"))}
	case "save":
		return []string{fmt.Sprintf("%s Saved snapshot %s of %s", m.OK, name, bundle)}
	case "restore":
		return []string{fmt.Sprintf("%s Restored snapshot %s into %s on device %s", m.OK, name, bundle, deviceAndIOS(o))}
	}
	return listLines(o)
}

// deviceAndIOS is the device of a row, with the iOS that wrote its data when it is not the default one.
func deviceAndIOS(row map[string]any) string {
	if version := strField(row, "runtime"); version != "" {
		return strField(row, "device") + " (iOS " + version + ")"
	}
	return strField(row, "device")
}

// clearedLines is frostline_human.r_data's erase half.
func clearedLines(m status.Marks, o map[string]any) []string {
	var lines []string
	cleared, _ := o["cleared"].([]any)
	for _, row := range cleared {
		r, _ := row.(map[string]any)
		if r["cleared"] != nil && r["cleared"] != false {
			lines = append(lines, fmt.Sprintf("%s Erased %s on device %s", m.OK, strField(r, "bundle_id"), deviceAndIOS(r)))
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

// listLines is `state list`: the apps' kept data, then the snapshots, then what to do next.
func listLines(o map[string]any) []string {
	var lines []string
	rows, _ := o["data"].([]any)
	if len(rows) == 0 {
		lines = append(lines, "No saved app data yet. An app keeps its data from one `frostline up` to the next.")
	} else {
		width := 0
		for _, row := range rows {
			r, _ := row.(map[string]any)
			width = max(width, len([]rune(strField(r, "bundle_id"))))
		}
		for _, row := range rows {
			r, _ := row.(map[string]any)
			lines = append(lines, fmt.Sprintf("%-10s %-*s  %7.1f MB  %s", deviceAndIOS(r), width, strField(r, "bundle_id"), num(r, "bytes")/1e6, strField(r, "saved_at")))
		}
		lines = append(lines, "Erase one: frostline state clear NAME   (or: frostline up NAME --clear-state)")
	}
	snaps, _ := o["snapshots"].([]any)
	if len(snaps) == 0 {
		return append(append(lines, "No snapshots yet."), saidNext(o).Lines()...)
	}
	lines = append(lines, "Snapshots:")
	for _, row := range snaps {
		r, _ := row.(map[string]any)
		lines = append(lines, fmt.Sprintf("%-24s %-32s %7.1f MB  %s", strField(r, "name"), strField(r, "bundle_id"), num(r, "bytes")/1e6, strField(r, "saved_at")))
	}
	return append(lines, saidNext(o).Lines()...)
}
