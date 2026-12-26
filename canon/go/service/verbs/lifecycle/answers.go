package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/internal/events"
	"frostline/service"
)

// A phone is ready when its app stands and the server that answers look and tap serves. That server starts as the phone's supervisor
// settles, a moment after the app: whoever looked in between was told that nothing serves the phone.

// answersGrace is how long an `up` holds for that server.
const answersGrace = time.Duration(status.ControlGraceS * float64(time.Second))

const unansweredWhy = "nothing-answers"

// unansweredNext is the way out: a phone's supervisor starts that server once in its life, and `relaunch` keeps the supervisor.
func unansweredNext(device string) nextstep.Step {
	step := nextstep.StartAgain("(relaunch keeps the old supervisor)")
	if device != "" {
		step = nextstep.Frostline("--device", device, "status").Hint(step.Said("").Hint)
	}
	return step
}

// unanswered is what a person reads when the server did not come: the app may well stand, but no look and no tap would work.
func unanswered(s *status.Session) string {
	message := "the app is up, but the part of Frostline that answers look and tap on this device did not start"
	var why string
	if json.Unmarshal(s.ControlWhy, &why) == nil && why != "" {
		message += ": " + why
	}
	return message
}

// awaitAnswers holds an `up` whose app is ready until its phone answers look and tap, for grace at most; most often it does already.
// nil: it answers, or the record says nothing of such a server (an older kit's, a phone that has ended).
func (h *Up) awaitAnswers(ctx context.Context, grace time.Duration, key, session string) *service.Failure {
	if h.Sessions == nil || h.StatusHost == nil {
		return nil
	}
	bound, cancel := context.WithTimeout(ctx, grace)
	defer cancel()
	for {
		changed := h.Sessions.Changed(key) // taken before the read: a write between the read and the wait is not missed
		raw, found, err := h.Sessions.Get(ctx, key)
		if err != nil || !found {
			return nil //nolint:nilerr // the launch was answered already: a record that cannot be read now says nothing against it
		}
		s, err := status.ParseSession(raw)
		if err != nil || s.ID != session || s.State != "ready" {
			return nil //nolint:nilerr // as above
		}
		l := h.StatusHost.Liveness(s.PID, s.Ino)
		if !status.SupervisorAlive(s, l) || !s.Unanswered(l) || ctx.Err() != nil {
			return nil
		}
		if !*s.ControlDue || bound.Err() != nil {
			return cliFail("launch-failed", unanswered(s), map[string]any{"why": unansweredWhy, "session": session, "next": unansweredNext(strings.TrimPrefix(key, soloKey))})
		}
		exited, stop := events.ExitChan(s.PID)
		ended := false
		select {
		case <-l.Serving:
		case <-changed:
		case <-exited:
			ended = true
		case <-bound.Done():
		}
		if stop(); ended {
			return nil // the phone went down meanwhile: that is said by whoever looks at it next, not a start that failed
		}
	}
}

// answersSoon says that s is a phone whose app is ready while the server that answers look and tap is still on its way.
func (r *Reads) answersSoon(s *stored) bool {
	if due, _ := s.doc["control_due"].(bool); !due || !s.alive || r.StatusHost == nil || str(s.doc, "state") != lifecycle.StateReady {
		return false
	}
	raw, err := json.Marshal(s.doc)
	if err != nil {
		return false
	}
	parsed, err := status.ParseSession(raw)
	if err != nil {
		return false
	}
	return parsed.AnswersSoon(r.StatusHost.Liveness(parsed.PID, parsed.Ino), float64(r.now().UnixNano())/1e9)
}
