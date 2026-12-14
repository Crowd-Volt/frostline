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
// C106's Home path (or its return) for it. `device lock` adds the core's own record, "<seq> <0|1>\n" in sceneLockFile: the
// background request the lock holds, and whether the app was in the foreground before it. The display host never reads it; a
// lock record that names any other request is stale.
const (
	sceneForegroundFile   = "scene-foreground"
	sceneForegroundStatus = "scene-foreground-status"
	sceneLockFile         = "scene-lock"
	sceneLineMax          = 96
)

var errNotBackground = errors.New("the app is not in the background")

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

func (o observer) Scene(ctx context.Context) ports.SceneHold {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.SceneShown
	}
	defer func() { _ = dir.Close() }()
	return sceneHold(ctx, dir)
}

func (o observer) MarkLocked(ctx context.Context, shown bool) error {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return markLocked(ctx, dir, shown)
}

func (o observer) ClearLock(ctx context.Context) (bool, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return false, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return clearLock(ctx, dir)
}

// sceneHold says what holds dir's app out of sight: its last scene request was the background one and the host answered it as
// done (SceneHome), and the lock record names that request (SceneLocked).
func sceneHold(ctx context.Context, dir *guest.Directory) ports.SceneHold {
	seq, ok := sceneBackground(ctx, dir)
	if !ok {
		return ports.SceneShown
	}
	if locked, _, found := readSceneLock(ctx, dir); found && locked == seq {
		return ports.SceneLocked
	}
	return ports.SceneHome
}

// sceneBackground is the sequence number of dir's background request, when it is the last request and the host carried it out.
func sceneBackground(ctx context.Context, dir *guest.Directory) (uint64, bool) {
	want, seq, ok := readSceneRequest(ctx, dir)
	if !ok || want != 0 {
		return 0, false
	}
	answer, ok := readSceneStatus(ctx, dir)
	return seq, ok && answer.seq == seq && answer.foreground == 0 && answer.errno == 0
}

// markLocked writes the lock record for dir's current background request.
func markLocked(ctx context.Context, dir *guest.Directory, shown bool) error {
	seq, ok := sceneBackground(ctx, dir)
	if !ok {
		return errNotBackground
	}
	before := 0
	if shown {
		before = 1
	}
	if err := dir.Remove(ctx, sceneLockFile); err != nil && !guest.IsMissing(err) { // a publish never replaces a name
		return ClassifyRead(fmt.Errorf("clear the last lock record: %w", err))
	}
	if err := dir.Publish(ctx, sceneLockFile, fmt.Appendf(nil, "%d %d\n", seq, before)); err != nil {
		return ClassifyRead(fmt.Errorf("publish the lock record: %w", err))
	}
	return nil
}

// clearLock removes dir's lock record and says whether the app was in the foreground before the lock. No record is no error.
func clearLock(ctx context.Context, dir *guest.Directory) (bool, error) {
	_, shown, found := readSceneLock(ctx, dir)
	if err := dir.Remove(ctx, sceneLockFile); err != nil && !guest.IsMissing(err) {
		return false, ClassifyRead(fmt.Errorf("remove the lock record: %w", err))
	}
	return found && shown, nil
}

// readSceneLock reads the lock record: "<seq> <0|1>". The guest can write the file too, so any other shape is no record.
func readSceneLock(ctx context.Context, dir *guest.Directory) (seq uint64, shown, ok bool) {
	line, ok := readSceneLine(ctx, dir, sceneLockFile)
	if !ok {
		return 0, false, false
	}
	s, before, found := strings.Cut(line, " ")
	if !found || (before != "0" && before != "1") {
		return 0, false, false
	}
	seq, err := strconv.ParseUint(s, 10, 64)
	if err != nil {
		return 0, false, false
	}
	return seq, before == "1", true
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
