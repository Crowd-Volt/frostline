package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// media is a device's observation session as the capture verbs use it.
type media struct {
	session *ObservationSession
	app     *AppLife
}

// OpenMedia opens the capture side of a device: the same pinned session the observers use, for the app's text commands and the
// frames folder.
func OpenMedia(state string, uid uint32, owners LiveBook) ports.MediaOpener {
	return func(ctx context.Context, device model.DeviceID) (ports.Media, error) {
		session, err := OpenObservation(ctx, state, uid, device, owners)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		return media{session: session, app: session.life(owners)}, nil
	}
}

func (m media) TimeScale() int64 { return max(1, int64(m.session.TimeScale())) }

func (m media) Close() {}

// Command asks the app's observer. It lives in the app: an app that has ended is not asked, and one that ends before it has answered is
// not waited for. One that is only slow has all of wait.
func (m media) Command(ctx context.Context, verb, argument string, wait time.Duration) (json.RawMessage, error) {
	if left, _ := m.app.left(ctx); left {
		return nil, ClassifyRead(errAppLeft)
	}
	mailbox, closeMailbox, err := m.session.openMailbox(ctx)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	defer closeMailbox()
	asked, stop := m.app.whileThisLaunch(ctx)
	defer stop()
	reply, err := mailbox.Command(asked, verb, argument, wait)
	if err != nil {
		if errors.Is(context.Cause(asked), errAppLeft) {
			err = errAppLeft
		}
		return nil, ClassifyRead(err)
	}
	return reply, nil
}
