package inputverbs

import (
	"context"
	"encoding/json"
	"slices"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// told records what the judge was told about the input.
type told struct{ done *service.InputDone }

func (r *told) Check(_ context.Context, done *service.InputDone) service.Expected {
	r.done = done
	return service.Expected{Met: json.RawMessage(`{"met":["the screen changes"]}`)}
}

// RN-CORPUS-1207 (Joplin FAB): --expect-change judges every read the settle made of the display's activity record, so the judge
// is told them, in order, with how long before the reply each was read.
func TestTheJudgeIsToldWhatTheSettleRead(t *testing.T) {
	t.Parallel()
	menu := model.Rect{X: 40, Y: 500, Width: 340, Height: 300}
	seen := []tapservice.Seen{{Activity: model.Activity{Count: 3, Damage: &menu}, At: 1_000_000_000},
		{Activity: model.Activity{Count: 4}, At: 1_200_000_000}}
	watched := &Watched{Effect: &tapEffect{ScreenChanged: true}, activity: activitySamples(seen, 1_500_000_000)}
	want := []service.ActivitySample{{Read: observe.ActivityRead{Count: 3, Box: observe.Box{40, 500, 340, 300}}, Ago: 500 * time.Millisecond},
		{Read: observe.ActivityRead{Count: 4}, Ago: 300 * time.Millisecond}}
	judge := &told{}
	request := Request{Call: &service.Request{}, Start: time.Now(), check: &pending{expecting: judge, scale: 1}}
	if out := (&Verbs{}).conclude(t.Context(), request, &Reply{Body: &footer{}, Watched: watched}); out != nil || judge.done == nil {
		t.Fatalf("outcome %+v, told %+v", out, judge.done)
	}
	if !slices.Equal(judge.done.Activity, want) {
		t.Fatalf("told %+v, want %+v", judge.done.Activity, want)
	}
}
