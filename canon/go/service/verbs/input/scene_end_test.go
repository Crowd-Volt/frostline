package inputverbs

import (
	"bytes"
	"context"
	"errors"
	"io"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

// stillScene is the scene of a device that shows nothing new: its reader waits until it is told to stop.
type stillScene struct{ ports.SceneSource }

func (stillScene) Next(ctx context.Context) ([]byte, error) { <-ctx.Done(); return nil, ctx.Err() }
func (stillScene) Close() error                             { return nil }

// endedScreen is a device whose session is another one from the second check on.
type endedScreen struct {
	ports.Observer
	checks int
}

func (s *endedScreen) Geometry() model.Geometry { return model.Geometry{Width: 2, Height: 2} }
func (s *endedScreen) SceneStream(context.Context, int) (ports.SceneSource, error) {
	return stillScene{}, nil
}
func (s *endedScreen) Check(context.Context) error {
	if s.checks++; s.checks > 1 {
		return errors.New("the device session changed")
	}
	return nil
}

// The bug: the watcher found that the device had ended and only the watcher ended. The session waited for a tap that says nothing more, so
// after a down and an up the browser view kept the scene of the device before (MEASURED: one scene session for two devices).
func TestASceneSessionEndsWhenItsDeviceDoes(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		args, err := service.SchemaDecoder(catalog(t), "scene")([]byte(`{}`))
		if err != nil {
			t.Fatal(err)
		}
		stdinR, stdin := io.Pipe() // the viewer stays
		open := func(context.Context, model.DeviceID) (ports.Observer, error) { return &endedScreen{}, nil }
		ctx, cancel := context.WithTimeout(t.Context(), 10*liveCheck)
		defer cancel()
		start := time.Now()
		out, err := New(nil, nil, open, nil).Scene().Handle(ctx, Request{Start: start,
			Call: &service.Request{Device: "a", Args: args, Stdin: stdinR, Stdout: &bytes.Buffer{}}})
		_ = stdin.Close()
		body, _ := out.Body.(*sceneReply)
		if err != nil || body == nil || body.OK || !strings.Contains(body.Ended, "session changed") {
			t.Fatalf("reply = %+v, %v", body, err)
		}
		if took := time.Since(start); took > 3*liveCheck {
			t.Fatalf("the session ended after %v", took)
		}
	})
}
