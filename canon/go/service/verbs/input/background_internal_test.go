package inputverbs

import (
	"context"
	"errors"
	"testing"

	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
	tapservice "frostline/service/tap"
)

type sceneScreen struct {
	ports.Observer
	hold ports.SceneHold
}

func (s *sceneScreen) Scene(context.Context) ports.SceneHold { return s.hold }

// A tap of an app that `device home` or `device lock` holds out of sight is refused before its target is resolved, so nothing is aimed or
// sent; in the foreground the target is the tap's own.
func TestATapIsRefusedBeforeItsTargetWhileTheAppIsInTheBackground(t *testing.T) {
	t.Parallel()
	screen := &sceneScreen{hold: ports.SceneHome}
	v := &Verbs{screens: func(context.Context, model.DeviceID) (ports.Observer, error) { return screen, nil }}
	resolved := 0
	target := v.foregroundOnly(func(context.Context, *service.Request) (tapservice.Call, error) {
		resolved++
		return tapservice.Call{}, nil
	})
	_, err := target(t.Context(), &service.Request{Device: "d1"})
	var refused *service.Failure
	if !errors.As(err, &refused) || refused.Class != service.ClassBusy || refused.Next != "frostline --device d1 device foreground" || resolved != 0 {
		t.Fatalf("refusal %v (resolved %d)", err, resolved)
	}
	screen.hold = ports.SceneLocked // `device lock`: the way back is unlock, not foreground
	_, err = target(t.Context(), &service.Request{Device: "d1"})
	if !errors.As(err, &refused) || refused.Next != "frostline --device d1 device unlock" || resolved != 0 {
		t.Fatalf("locked refusal %v (resolved %d)", err, resolved)
	}
	screen.hold = ports.SceneShown
	if _, err = target(t.Context(), &service.Request{Device: "d1"}); err != nil || resolved != 1 {
		t.Fatalf("in the foreground: %v (resolved %d)", err, resolved)
	}
}
