// Package ax reads accessibility observations through the guest boundary.
package ax

import (
	"context"
	"io"
	"sync"

	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/domain/observe"
)

const (
	alertFile    = "frostline-system-alert.json"
	sheetFile    = "frostline-system-sheet.json"
	maxAlertRead = 64 << 10
	// hostedReaders is how many hosted processes are asked at once (the read costs the slowest one, not the sum).
	hostedReaders = 8
)

// Complete adds to the resident's tree what only the mailbox knows: the trees of the view-service processes that draw above
// the app, placed where the app hosts them and marked where the app covers them, and the system alert DisplayHost draws
// outside the app. It is the Python reader's get_tree after the resident read; hostedArg is the argument of the hosted
// `tree` command ("all" and the like, as the resident read was asked). A part that cannot be read never
// fails the tree, which says that it is missing; only a done context does, and the caller sees that on its own context.
func (m *Mailbox) Complete(ctx context.Context, resident *validated.Tree, hostedArg string) (validated.Tree, observe.Report) {
	parts := observe.Parts{
		Hosted: m.hostedTrees(ctx, hostedArg),
		Alert:  m.alert(ctx),
		Sheet:  m.sheet(ctx),
		Hosts: func() ([]observe.RemoteHost, error) {
			reply, err := m.Command(ctx, "remotehosts", "", m.HostedWait())
			if err != nil {
				return nil, err
			}
			return guest.ValidateRemoteHosts(reply)
		},
		Hit: func(points []observe.Point) (observe.HitAnswer, error) {
			reply, err := m.Command(ctx, "hitremote", observe.HitPointsArgument(points), m.HostedWait())
			if err != nil {
				return observe.HitAnswer{}, err
			}
			return guest.ValidateHit(reply)
		},
	}
	return resident.Complete(&parts)
}

// hostedTrees asks every live hosted process for its tree, all at once. One that gives none in time is a cut without nodes: what it
// shows may be on the screen.
func (m *Mailbox) hostedTrees(ctx context.Context, arg string) []observe.HostedTree {
	processes, err := m.HostedProcesses(ctx)
	if err != nil || len(processes) == 0 {
		return nil
	}
	answers := make([]observe.HostedTree, len(processes))
	var group sync.WaitGroup
	slots := make(chan struct{}, hostedReaders)
	for i := range processes {
		group.Add(1)
		slots <- struct{}{}
		go func() {
			defer func() { <-slots; group.Done() }()
			pid, process := processes[i].PID, processes[i].Process
			reply, readErr := m.HostedCommand(ctx, pid, "tree", arg, m.HostedWait())
			if readErr == nil {
				answers[i], readErr = guest.ValidateHosted(reply, pid, process)
			}
			if readErr != nil && (m.Alive == nil || m.Alive(pid)) { // one that ended meanwhile shows nothing any more
				answers[i].Cut = &observe.TreeCut{Slow: true, Parts: []string{observe.TerminalText(process)}, RetryS: 1}
			}
		}()
	}
	group.Wait()
	var out []observe.HostedTree
	for i := range answers {
		if len(answers[i].Nodes) != 0 || answers[i].Cut != nil {
			out = append(out, answers[i])
		}
	}
	return out
}

// sheet reads the sheet of iOS's own that is above the app, or nil.
func (m *Mailbox) sheet(ctx context.Context) *observe.SystemSheet {
	snapshot, err := m.Dir.ReadFile(ctx, sheetFile, maxAlertRead)
	if err != nil {
		return nil
	}
	raw, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return nil
	}
	return guest.ValidateSheet(raw)
}

// alert reads the visible system alert, or nil.
func (m *Mailbox) alert(ctx context.Context) *observe.AlertFile {
	snapshot, err := m.Dir.ReadFile(ctx, alertFile, maxAlertRead)
	if err != nil {
		return nil
	}
	raw, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return nil
	}
	alert, err := guest.ValidateAlert(raw)
	if err != nil {
		return nil
	}
	return alert
}
