package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"math"

	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// A wait for the screen ends with the app: what it waits for cannot come any more, and an app that is gone answers no read, so the wait
// would only use up its time and then say something of a screen that nobody has seen. Its class and exit status stay those of a wait
// whose time ran out, which scripts know; the words, `why` and `app_exit` say what happened.

// endedApp is how the app ended that watched was made for (ports.AppLife.While), nil while it runs. When another launch has taken its
// place since, it is nil too, and watched is ctx again: the reads then say so themselves, as they always did.
func endedApp(ctx context.Context, watched *context.Context, obs ports.Observer) *ports.AppEnd {
	if !ports.AppIsGone(ctx, *watched) {
		return nil
	}
	end, ended := obs.App().End(ctx, ports.EndAccountWait)
	if !ended {
		*watched = ctx
		return nil
	}
	return &end
}

// withEnd puts what is known of an app's end into a failure, and the way on.
func withEnd(f *service.Failure, end *ports.AppEnd) *service.Failure {
	record := end.Record
	if len(record) == 0 {
		record = encode(struct { // the process is gone and its supervisor has not said how yet
			PID int64 `json:"pid"`
		}{end.PID})
	}
	return f.With("why", encode("app-exited")).With("app_exit", record).WithStep(observe.ReadAppEnd(end.Record).Next)
}

// endedText is "the app ended (exit status 0) after 1.2 s", or "the app has ended (exit status 0)" for one that was gone when the wait
// began, with what is known of the reason behind it.
func endedText(end *ports.AppEnd, waitedS float64) string {
	words := observe.ReadAppEnd(end.Record)
	if waitedS < 0.05 {
		return words.Text("the app has ended")
	}
	return "the app ended" + words.How + fmt.Sprintf(" after %.1f s", waitedS) + words.Why
}

// tenths is s to one place, as the waits say their seconds.
func tenths(s float64) float64 { return math.Round(s*10) / 10 }

// AppEnded says that the app of a device ended while its session stayed up, with the supervisor's account of it (nil: none yet). It
// is for the verbs that know a device by its session record, where such a session is ready like any other.
func (v *Verbs) AppEnded(ctx context.Context, device string) (record json.RawMessage, ended bool) {
	obs, err := v.Open(ctx, model.DeviceID(device))
	if err != nil {
		return nil, false
	}
	end, ended := obs.App().End(ctx, 0)
	return end.Record, ended
}
