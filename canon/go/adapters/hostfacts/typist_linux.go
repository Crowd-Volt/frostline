package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/ax"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
)

// typist is ports.Typist on one device's pinned observation session: the observer's mailbox, which the Python `type` reads
// and writes too.
type typist struct {
	session *ObservationSession
	scope   *DeviceScope
	mailbox *ax.Mailbox
	close   func()
}

// OpenTypist returns the opener of `type`'s view of a device.
func OpenTypist(state string, uid uint32, book ScopeBook) ports.TypistOpener {
	return func(ctx context.Context, device model.DeviceID) (ports.Typist, error) {
		session, err := OpenObservation(ctx, state, uid, device, book)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		mailbox, closeMailbox, err := session.openMailbox(ctx)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		return &typist{session: session, scope: &DeviceScope{Book: book}, mailbox: mailbox, close: closeMailbox}, nil
	}
}

func (t *typist) Close() { t.close() }

// stalled keeps where an unanswered command stopped.
func stalled(err error) error {
	var stall *ax.StallError
	if !errors.As(err, &stall) {
		return ClassifyRead(err)
	}
	out := &ports.ReadError{Cause: err, Kind: ports.ReadStalled, State: stall.State, WaitedMS: float64(stall.WaitedMS)}
	if stall.QueuedMS != nil {
		out.QueuedMS, out.HasQueued = float64(*stall.QueuedMS), true
	}
	return out
}

func (t *typist) Ask(ctx context.Context, verb, argument string, wait time.Duration, forget bool) (json.RawMessage, error) {
	reply, err := t.mailbox.Exchange(ctx, verb, argument, wait, forget)
	if err != nil {
		return nil, stalled(err)
	}
	// A paced fill reads many times a second: the host's record is rechecked, and each input is fenced by the journal.
	if err := t.session.checkHost(ctx); err != nil {
		return nil, ClassifyRead(err)
	}
	return reply, nil
}

func (t *typist) Tree(ctx context.Context, argument string, pid int, forget bool) (ports.TypingTree, error) {
	if pid > 0 {
		return t.hosted(ctx, argument, pid)
	}
	reply, err := t.Ask(ctx, "tree", argument, ax.TextTimeout, forget)
	if err != nil {
		return ports.TypingTree{}, err
	}
	checked, err := guest.ValidateTree(reply)
	if err != nil {
		return ports.TypingTree{}, ClassifyRead(fmt.Errorf("validate the observer's tree: %w", err))
	}
	resident, ok := checked.Value()
	if !ok {
		return ports.TypingTree{}, ClassifyRead(guest.ErrInvalidTree)
	}
	full, _ := t.mailbox.Complete(ctx, &resident, argument)
	if err := ctx.Err(); err != nil {
		return ports.TypingTree{}, ClassifyRead(fmt.Errorf("read the tree: %w", err))
	}
	var extra struct {
		Caps []string `json:"caps"`
	}
	_ = json.Unmarshal(reply, &extra) // an observer that lists none can do none of them
	return ports.TypingTree{Nodes: full.Nodes(), Caps: extra.Caps, Truncated: full.Cut() != nil}, nil
}

// hosted reads one hosted process's own tree: a hosted web field's check re-reads that process alone. Its nodes are marked as
// the full read marks them, so their field names are the same.
func (t *typist) hosted(ctx context.Context, argument string, pid int) (ports.TypingTree, error) {
	processes, err := t.mailbox.HostedProcesses(ctx)
	if err != nil {
		return ports.TypingTree{}, ClassifyRead(err)
	}
	name := ""
	for _, p := range processes {
		if p.PID == pid {
			name = p.Process
		}
	}
	if name == "" {
		return ports.TypingTree{}, ClassifyRead(errors.New("the hosted process is gone"))
	}
	reply, err := t.mailbox.HostedCommand(ctx, pid, "tree", argument, t.mailbox.HostedWait())
	if err != nil {
		return ports.TypingTree{}, ClassifyRead(err)
	}
	tree, err := guest.ValidateHosted(reply, pid, name)
	if err != nil || len(tree.Nodes) == 0 {
		return ports.TypingTree{}, ClassifyRead(errors.New("the hosted process showed no tree"))
	}
	nodes := slices.Clone(tree.Nodes)
	for i := range nodes {
		index := int(nodes[i].ID)
		nodes[i].Synthetic, nodes[i].PID, nodes[i].HostedIndex = "hosted", int32(pid), &index //nolint:gosec // a process id
	}
	return ports.TypingTree{Nodes: nodes, Truncated: tree.Cut != nil}, nil
}

func (t *typist) ForgetPlan(ctx context.Context, plan model.PlanID) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second) // a cancelled call still removes its secret
	defer cancel()
	var names []string
	if plan > 0 {
		base := "frostline-input-plan-" + strconv.FormatInt(int64(plan), 10)
		names = []string{base + ".bin", base + ".taken"}
	} else {
		for _, suffix := range []string{".bin", ".taken"} {
			found, err := t.mailbox.Dir.ListMatching(ctx, "frostline-input-plan-", suffix, 4096)
			if err == nil {
				names = append(names, found...)
			}
		}
	}
	for _, name := range names {
		_ = t.mailbox.Dir.Remove(ctx, name)
	}
}

func (t *typist) MainThreadWait(ctx context.Context) (time.Duration, bool) {
	snapshot, err := t.mailbox.Dir.ReadFile(ctx, "client-pid.txt", maxClientPIDBytes)
	if err != nil {
		return 0, false
	}
	text, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return 0, false
	}
	pid, err := strconv.ParseInt(strings.TrimSpace(string(text)), 10, 64)
	if err != nil || pid <= 1 {
		return 0, false
	}
	here := processOf(&t.session.session, pid) // a device-written file only names a candidate
	if here == 0 {
		return 0, false
	}
	name := strconv.FormatInt(here, 10)
	stat, err := os.ReadFile("/proc/" + name + "/task/" + name + "/schedstat") //nolint:gosec // a checked process id
	if err != nil {
		return 0, false
	}
	fields := strings.Fields(string(stat))
	if len(fields) < 2 {
		return 0, false
	}
	waited, err := strconv.ParseInt(fields[1], 10, 64)
	return time.Duration(waited), err == nil
}

// DevicesUp is len(frostline_core.live_sessions()) without the internal ones.
func (t *typist) DevicesUp(ctx context.Context) (int, error) { return t.scope.devicesUp(ctx) }

func (d *DeviceScope) devicesUp(ctx context.Context) (int, error) {
	records, err := d.Book.Sessions(ctx)
	if err != nil {
		return 0, fmt.Errorf("read sessions: %w", err)
	}
	up := 0
	for _, raw := range records {
		var record struct {
			Internal json.RawMessage `json:"internal"`
		}
		session, err := status.ParseSession(raw)
		if err != nil || json.Unmarshal(raw, &record) != nil {
			continue // a record that cannot be read is not counted: the count only picks the typing pace
		}
		if !pyTrue(record.Internal) && session.State != "ended" && session.State != "failed" && d.supervised(session) {
			up++
		}
	}
	return up, nil
}
