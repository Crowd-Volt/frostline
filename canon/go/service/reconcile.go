package service

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
)

// SessionRecords is the part of the state store Reconcile uses: the session documents and the compare-and-set merge.
type SessionRecords interface {
	SessionRows(ctx context.Context) (docs map[string]json.RawMessage, revs map[string]int64, err error)
	MergeSession(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage) (bool, int64, error)
}

// SessionRecord is the part of a stored session document the liveness rule reads.
type SessionRecord struct {
	ID            string          `json:"id"`
	State         string          `json:"state"`
	BootID        string          `json:"boot_id"`
	SupervisorT   json.RawMessage `json:"supervisor_t"`
	TUp           json.RawMessage `json:"t_up"`
	SupervisorPID int             `json:"supervisor_pid"`
}

// Verdict is Reconcile's judgement of one non-terminal session record.
type Verdict int

// The verdicts: a record that is alive, or the reason a record is not.
const (
	Alive Verdict = iota
	PreviousBoot
	SupervisorGone
)

// why is the text frostline_core.read_session gave an orphaned record.
func (v Verdict) why() string {
	if v == PreviousBoot {
		return "previous boot"
	}
	return "supervisor exited before cleanup"
}

// Judge is the liveness rule of a session record that is not ended or failed (frostline_core.read_session and
// supervisor_alive, L4-0160/L4-0250): another boot, a supervisor that is gone (pid, command line, a 3 s grace for one just
// started), or a record with no supervisor older than 600 s. Procfs is the /proc root.
type Judge struct {
	Now    time.Time
	Procfs string
	BootID string
}

// SupervisorGraceS is how long a just-started supervisor counts as alive whatever its command line says.
const SupervisorGraceS = 3.0

// abandonedS is how long a record with no supervisor stays "launching".
const abandonedS = 600.0

func number(raw json.RawMessage) (float64, bool) {
	var f float64
	if json.Unmarshal(raw, &f) != nil {
		return 0, false
	}
	return f, true
}

// Judge reports Alive or why the record is not.
func (j Judge) Judge(r *SessionRecord) Verdict {
	if r.BootID != "" && j.BootID != "" && r.BootID != j.BootID {
		return PreviousBoot
	}
	now := float64(j.Now.UnixNano()) / 1e9
	if r.SupervisorPID <= 0 {
		if t, ok := number(r.TUp); !ok || now-t >= abandonedS {
			return SupervisorGone
		}
		return Alive
	}
	if j.supervisorCmdline(r) {
		return Alive
	}
	if t, ok := number(r.SupervisorT); ok && now-t >= 0 && now-t < SupervisorGraceS && j.running(r.SupervisorPID) {
		return Alive
	}
	return SupervisorGone
}

// supervisorCmdline is frostline_core.supervisor_alive's command-line rule: frostline.py, _supervise and the session id.
func (j Judge) supervisorCmdline(r *SessionRecord) bool {
	b, err := os.ReadFile(j.Procfs + "/" + strconv.Itoa(r.SupervisorPID) + "/cmdline")
	if err != nil || len(b) == 0 {
		return false
	}
	var script, supervise, id bool
	for _, arg := range bytes.Split(bytes.TrimSuffix(b, []byte{0}), []byte{0}) {
		script = script || strings.HasSuffix(string(arg), "frostline.py")
		supervise = supervise || string(arg) == "_supervise"
		id = id || string(arg) == r.ID
	}
	return script && supervise && id
}

// running is true when the process exists and is not a zombie.
func (j Judge) running(pid int) bool {
	b, err := os.ReadFile(j.Procfs + "/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return false
	}
	rest := b[bytes.LastIndexByte(b, ')')+1:]
	rest = bytes.TrimLeft(rest, " ")
	return len(rest) > 0 && rest[0] != 'Z' && rest[0] != 'X'
}

// Reconcile rebuilds the device picture from the store once at start (design 2.3): every session record that is not ended or
// failed is judged; a record whose supervisor is gone is moved through the lifecycle table (domain/lifecycle: Fault on the
// snapshot built from the document, fenced by its generation and app epoch) and written once, under a compare-and-set on
// the document's id, state, fence, boot and supervisor pid, so a supervisor that is merely slow is never overwritten. The result is the failed and
// orphaned record read_session used to synthesise on every read. A live supervisor is left alone: devices keep running while
// the core restarts. A record whose state the table has no phase for is left as it is. live is how many sessions have a live
// supervisor; orphaned how many records it ended. An error means the pass did not finish within limit or the store could not
// be read (the service is then Degraded). owners may be nil (a single-user box).
func Reconcile(ctx context.Context, book SessionRecords, owners OwnerLookup, judge Judge, limit time.Duration) (live, orphaned int, err error) {
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	all, revs, err := book.SessionRows(ctx)
	if err != nil {
		return 0, 0, fmt.Errorf("reconcile: %w", err)
	}
	for key, raw := range all {
		if ctx.Err() != nil {
			return live, orphaned, errors.New("reconcile: deadline passed")
		}
		var r SessionRecord
		if json.Unmarshal(raw, &r) != nil || r.State == "ended" || r.State == "failed" {
			continue
		}
		v := judge.Judge(&r)
		if v == Alive {
			live++
			continue
		}
		var fields map[string]json.RawMessage
		if json.Unmarshal(raw, &fields) != nil {
			continue
		}
		facts := lifecycle.LegacyFacts{Device: model.DeviceID(key), State: r.State, HasSupervisor: r.SupervisorPID > 0,
			Revision: model.Revision(revs[key])}
		if owners != nil {
			if o, found, oerr := owners.DeviceOwner(ctx, key); oerr == nil && found {
				facts.Owner = model.Owner(o)
			}
		}
		var fence lifecycle.Fence
		if json.Unmarshal(fields["fence"], &fence) == nil {
			facts.Generation, facts.AppEpoch = fence.Generation, fence.AppEpoch
		}
		var scale struct {
			N json.RawMessage `json:"n"`
		}
		if json.Unmarshal(fields["time_scale"], &scale) == nil {
			if n, ok := number(scale.N); ok && n >= 1 && n <= 1000 {
				facts.TimeScale = model.TimeScale(n)
			}
		}
		snap, ok, serr := lifecycle.SnapshotOf(&facts)
		if serr != nil || !ok {
			continue // a state the table has no phase for stays as it is
		}
		next, terr := lifecycle.Orphan(&snap)
		if terr != nil {
			continue // the table refuses the Fault: not a phase that can be orphaned
		}
		doc := map[string]any{"id": r.ID, "state": lifecycle.LegacyState(next.Phase), "previous_state": r.State, "orphaned": true,
			"why": v.why(), "fence": lifecycle.Fence{Generation: next.Session.Generation, AppEpoch: next.AppEpoch}}
		body, _ := json.Marshal(doc)
		expect := map[string]json.RawMessage{"state": mustJSON(r.State)}
		for _, k := range []string{"supervisor_pid", "boot_id"} { // what was judged; a record without it must still lack it
			if expect[k] = fields[k]; expect[k] == nil {
				expect[k] = json.RawMessage("null")
			}
		}
		if f, has := fields["fence"]; has {
			expect["fence"] = f // the fence the document already carries must still hold
		}
		wrote, _, merr := book.MergeSession(ctx, key, body,
			[]string{"state", "previous_state", "orphaned", "why", "fence"}, expect)
		if merr != nil {
			return live, orphaned, fmt.Errorf("reconcile: %w", merr)
		}
		if wrote {
			orphaned++
		}
	}
	return live, orphaned, nil
}

// OwnerLookup is the ownership store's device question (hostfacts.OwnerBook's half).
type OwnerLookup interface {
	DeviceOwner(ctx context.Context, device string) (owner string, found bool, err error)
}

func mustJSON(v any) json.RawMessage {
	b, _ := json.Marshal(v)
	return b
}

// HostBootID is this boot's id (/proc/sys/kernel/random/boot_id), or "" when unreadable.
func HostBootID() string {
	b, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}
