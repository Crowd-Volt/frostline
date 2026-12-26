package inputverbs

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"frostline/domain/observe"
	"frostline/ports"
	tapservice "frostline/service/tap"
)

// An input can end the app it was sent to: a button that quits, a crash. The input landed, so its call answers as it always did; what
// is new is that it says so, at once, and that nothing is asked of an app that is gone.

// endOf is how the device's app ended, nil while it runs or when nobody can tell. For the supervisor's account it waits at most wait.
func endOf(ctx context.Context, device *tapservice.Call, wait time.Duration) *ports.AppEnd {
	if device.App == nil {
		return nil
	}
	end, ended := device.App.End(ctx, wait)
	if !ended {
		return nil
	}
	return &end
}

// appEnded is the account of an input whose app ended: what was seen of its effect stands, the rest nobody can say any more. device is
// what the call named, for the way on.
func (w *Watched) appEnded(end *ports.AppEnd, device string) {
	settled := false
	words := observe.ReadAppEnd(end.Record)
	w.Settled, w.Animating = &settled, nil
	w.SettleNote, w.Said = words.Text("the app ended"), words.Next.Said(device)
	w.AppExit = end.Record
	if len(w.AppExit) == 0 {
		w.AppExit, _ = json.Marshal(struct { // the process is gone and its supervisor has not said how yet
			PID int64 `json:"pid"`
		}{end.PID})
	}
	if w.Effect == nil {
		w.Effect = &tapEffect{}
	}
	if !is(w.Effect.TreeChanged) { // a change that was read stands: without it --strict would say that the input had no effect
		w.Effect.TreeChanged = nil
	}
	w.Effect.Navigated, w.Effect.NavigatedBy = nil, nil
	w.Effect.ScreenMayBeStale, w.Effect.Check, w.Effect.Unjudged = false, "", ""
	w.Effect.Note = words.Text("the app ended")
}

// endLines is what a person reads under an input that ended the app.
func (w *Watched) endLines() string {
	if w == nil || len(w.AppExit) == 0 {
		return ""
	}
	return "  " + observe.ReadAppEnd(w.AppExit).Text("The app ended") + "\n" + strings.Join(w.Lines(), "\n") + "\n"
}
