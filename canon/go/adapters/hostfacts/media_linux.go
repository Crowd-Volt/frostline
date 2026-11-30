package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// media is a device's observation session as the capture verbs use it.
type media struct {
	session *ObservationSession
}

// OpenMedia opens the capture side of a device: the same pinned session the observers use, for the app's text commands and the
// frames folder.
func OpenMedia(state string, uid uint32, owners StateBook) ports.MediaOpener {
	return func(ctx context.Context, device model.DeviceID) (ports.Media, error) {
		session, err := OpenObservation(ctx, state, uid, device, owners)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		return media{session: session}, nil
	}
}

func (m media) Owner() model.Owner { return m.session.Owner() }

func (m media) TimeScale() int64 { return max(1, int64(m.session.TimeScale())) }

func (m media) Close() {}

func (m media) Command(ctx context.Context, verb, argument string, wait time.Duration) (json.RawMessage, error) {
	mailbox, closeMailbox, err := m.session.openMailbox(ctx)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	defer closeMailbox()
	reply, err := mailbox.Command(ctx, verb, argument, wait)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	return reply, nil
}

func (m media) Nodes(ctx context.Context) ([]ports.MediaNode, error) {
	screen, err := observer(m).Read(ctx, false)
	if err != nil {
		return nil, err
	}
	out := make([]ports.MediaNode, 0, len(screen.Nodes))
	for i := range screen.Nodes {
		n := &screen.Nodes[i]
		out = append(out, ports.MediaNode{Label: n.Label, Text: n.Text, ID: n.Identifier, Frame: n.Frame})
	}
	return out, nil
}

func (m media) Remove(ctx context.Context, name string) error {
	dir, err := OpenFrames(ctx, m.session.state, m.session.uid, &m.session.session)
	if err != nil {
		return fmt.Errorf("pin the frames folder: %w", err)
	}
	defer func() { _ = dir.Close() }()
	if err := dir.Unlink(ctx, name); err != nil {
		return fmt.Errorf("remove %s: %w", name, err)
	}
	return nil
}
