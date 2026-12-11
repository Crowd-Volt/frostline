package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The display host's scene-foreground follower (runtime host_scene.m): the core publishes "<0|1> <seq>\n" in
// sceneForegroundFile and the host answers "foreground=<0|1> seq=<seq> scene=<errno>\n" in sceneForegroundStatus once it ran
// C106's Home path (or its return) for it.
const (
	sceneForegroundFile   = "scene-foreground"
	sceneForegroundStatus = "scene-foreground-status"
	sceneLineMax          = 96
)

var errSceneAnswer = errors.New("display host answered no scene-foreground status")

func (o observer) SetForeground(ctx context.Context, foreground bool, wait time.Duration) (ports.SceneState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.SceneState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return askScene(ctx, dir, foreground, wait)
}

// askScene publishes one scene request in dir and waits up to wait for the display host's answer to it.
func askScene(ctx context.Context, dir *guest.Directory, foreground bool, wait time.Duration) (ports.SceneState, error) {
	watch, err := dir.Watch()
	if err != nil {
		return ports.SceneState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	want := 0
	if foreground {
		want = 1
	}
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	// Publish never replaces a name, so the last request goes first; the follower sees no file in between and waits for the next
	if err = dir.Remove(ctx, sceneForegroundFile); err != nil && !guest.IsMissing(err) {
		return ports.SceneState{}, ClassifyRead(fmt.Errorf("clear the last scene request: %w", err))
	}
	if err = dir.Publish(ctx, sceneForegroundFile, fmt.Appendf(nil, "%d %d\n", want, seq)); err != nil {
		return ports.SceneState{}, ClassifyRead(fmt.Errorf("publish the scene request: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if answer, ok := readSceneStatus(waitCtx, dir); ok && answer.seq == seq {
			return ports.SceneState{Foreground: answer.foreground == 1, Errno: answer.errno}, nil
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.SceneState{}, ClassifyRead(fmt.Errorf("%w: %w", errSceneAnswer, err))
		}
	}
}

func (o observer) Backgrounded(ctx context.Context) bool {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return false
	}
	defer func() { _ = dir.Close() }()
	return sceneBackgrounded(ctx, dir)
}

// sceneBackgrounded says dir's last scene request was the background one and the host answered it as done.
func sceneBackgrounded(ctx context.Context, dir *guest.Directory) bool {
	want, seq, ok := readSceneRequest(ctx, dir)
	if !ok || want != 0 {
		return false
	}
	answer, ok := readSceneStatus(ctx, dir)
	return ok && answer.seq == seq && answer.foreground == 0 && answer.errno == 0
}

type sceneAnswer struct {
	foreground int
	seq        uint64
	errno      int
}

func readSceneLine(ctx context.Context, dir *guest.Directory, name string) (string, bool) {
	return readGuestLine(ctx, dir, name, sceneLineMax)
}

// readGuestLine reads a guest file of at most limit bytes as one line; a file over limit is no line.
func readGuestLine(ctx context.Context, dir *guest.Directory, name string, limit int64) (string, bool) {
	snapshot, err := dir.ReadFile(ctx, name, limit)
	if err != nil {
		return "", false
	}
	raw, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return "", false
	}
	return strings.TrimSuffix(string(raw), "\n"), true
}

// readSceneRequest reads the core's last request: "<0|1> <seq>".
func readSceneRequest(ctx context.Context, dir *guest.Directory) (want int, seq uint64, ok bool) {
	line, ok := readSceneLine(ctx, dir, sceneForegroundFile)
	if !ok {
		return 0, 0, false
	}
	w, s, found := strings.Cut(line, " ")
	if !found || (w != "0" && w != "1") {
		return 0, 0, false
	}
	seq, err := strconv.ParseUint(s, 10, 64)
	if err != nil {
		return 0, 0, false
	}
	return int(w[0] - '0'), seq, true
}

// readSceneStatus reads the host's answer. The guest writes it, so any field that is not exactly the shape is no answer.
func readSceneStatus(ctx context.Context, dir *guest.Directory) (sceneAnswer, bool) {
	line, ok := readSceneLine(ctx, dir, sceneForegroundStatus)
	if !ok {
		return sceneAnswer{}, false
	}
	return parseSceneStatus(line)
}

func parseSceneStatus(line string) (sceneAnswer, bool) {
	fields := strings.Fields(line)
	if len(fields) != 3 {
		return sceneAnswer{}, false
	}
	var answer sceneAnswer
	for i, key := range []string{"foreground=", "seq=", "scene="} {
		value, found := strings.CutPrefix(fields[i], key)
		if !found {
			return sceneAnswer{}, false
		}
		var err error
		switch i {
		case 0:
			if value != "0" && value != "1" {
				return sceneAnswer{}, false
			}
			answer.foreground = int(value[0] - '0')
		case 1:
			answer.seq, err = strconv.ParseUint(value, 10, 64)
		case 2:
			answer.errno, err = strconv.Atoi(value)
		}
		if err != nil {
			return sceneAnswer{}, false
		}
	}
	return answer, true
}
