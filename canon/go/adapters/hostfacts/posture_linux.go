package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/internal/events"
	"frostline/ports"
)

// The display host folds a phone with two screens (runtime host_scene.m followPosture) as one line in postureFile says, which the runner
// writes before the phone starts and the core writes anew for `device posture`:
//
//	seq=<n> posture=<closed|half|open> screen=<panel id> hinge=<UIHingeStatus>,<radians> [motion=1 ]regions=<scene regions, may be empty>
//
// It answers in postureStatus, with the request's own seq, when the apps have taken the screen and the picture is that screen's:
//
//	seq=<n> scenes=<n> sent=<n> applied=<n> failed=<n> shown=<0|1> ms=<n> stands=<0..4>[ error=<word>]
//
// stands is how the app stands on the lit screen, 0 with no app on the phone.
const (
	postureFile    = "posture"
	postureStatus  = "posture-status"
	postureLineMax = 256
	// postureSaysMax caps the request itself, which names every region of a posture.
	postureSaysMax = 1024
	// postureCountDigits caps a count in the answer: the guest writes it.
	postureCountDigits = 6
)

var errPostureAnswer = errors.New("display host answered no posture status")

func (o observer) Posture(ctx context.Context, posture lifecycle.Posture, wait time.Duration) (ports.PostureState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.PostureState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	asking, appEnded := whileAppLives(ctx, &o.session.session)
	answer, err := askPosture(asking, dir, posture, uint64(max(1, time.Now().UnixNano())), wait) //nolint:gosec // never negative
	if ended := appEnded(); err != nil && ended && ctx.Err() == nil {
		return answer, &ports.ReadError{Kind: ports.ReadAppEnded, Cause: err}
	}
	if err != nil {
		return answer, err
	}
	if answer.Orientation == 0 { // no app: as the phone stands
		if answer.Orientation, err = ReadOrientation(ctx, dir); err != nil {
			return ports.PostureState{}, ClassifyRead(err)
		}
	}
	return answer, nil
}

// hostGoesOn is how long an answer may still come once the app's process has ended: the display host ends with it within a moment.
const hostGoesOn = time.Second

// whileAppLives is ctx until the app on the screen has ended (and hostGoesOn after it). ended releases it and says whether the app did. An app
// that nobody can name is not watched.
func whileAppLives(ctx context.Context, session *ControlSession) (living context.Context, ended func() bool) {
	living, over := context.WithCancel(ctx)
	_, here, ok := appProcessOf(ctx, session)
	if !ok || here <= 1 {
		return living, func() bool { over(); return false }
	}
	exited, release := events.ExitChan(int(here))
	watched := make(chan bool, 1)
	go func() {
		select {
		case <-living.Done():
			watched <- false
			return
		case <-exited:
		}
		select {
		case <-living.Done():
		case <-time.After(hostGoesOn):
		}
		over()
		watched <- true
	}()
	return living, func() bool { over(); defer release(); return <-watched }
}

// Posture is how a phone with two screens is folded (closed, half or open), by the line in the frames folder of its session that the runner
// and `device posture` write; "" when it says nothing of the kind. The guest can write that folder too: one of the three words or none.
func (l *Lifecycle) Posture(ctx context.Context, frames model.GuestPath) string {
	return folded(ctx, l.State, uint32(os.Getuid()), frames) //nolint:gosec // a uid
}

func folded(ctx context.Context, state string, uid uint32, frames model.GuestPath) string {
	if frames.IsZero() {
		return ""
	}
	dir, err := OpenFrames(ctx, state, uid, &ControlSession{Frames: frames})
	if err != nil {
		return ""
	}
	defer func() { _ = dir.Close() }()
	line, _ := readGuestLine(ctx, dir, postureFile, postureSaysMax)
	fields := strings.Fields(line)
	if len(fields) < 2 {
		return ""
	}
	if word, ok := strings.CutPrefix(fields[1], "posture="); ok && slices.Contains([]string{"closed", "half", "open"}, word) {
		return word
	}
	return ""
}

// postureLine is the request (screen_geometry.h fl_posture_parse; device_profile.py posture_line writes the same for the start).
func postureLine(posture lifecycle.Posture, seq uint64) string {
	motion := ""
	if posture.Motion {
		motion = "motion=1 "
	}
	return fmt.Sprintf("seq=%d posture=%s screen=%d hinge=%d,%.6g %sregions=%s\n", seq, posture.Name, posture.Panel, posture.Hinge, posture.Angle, motion, posture.Regions)
}

// askPosture publishes the posture in dir and waits up to wait for the display host's answer to seq.
func askPosture(ctx context.Context, dir *guest.Directory, posture lifecycle.Posture, seq uint64, wait time.Duration) (ports.PostureState, error) {
	watch, err := dir.Watch()
	if err != nil {
		return ports.PostureState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	if err = dir.Remove(ctx, postureStatus); err != nil && !guest.IsMissing(err) {
		return ports.PostureState{}, ClassifyRead(fmt.Errorf("clear the last %s: %w", postureStatus, err))
	}
	if err = putPosture(ctx, dir, []byte(postureLine(posture, seq))); err != nil {
		return ports.PostureState{}, ClassifyRead(fmt.Errorf("publish the posture: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, postureStatus, postureLineMax); ok {
			if answer, ok := parsePostureStatus(line, seq); ok {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.PostureState{}, ClassifyRead(fmt.Errorf("%w: %w", errPostureAnswer, err))
		}
	}
}

// putPosture puts line in the place of the one that is there, in one step: `status`, the page and the phone's next start read it, so a call that
// is cut off or a full disk leaves the old line, never none. What is no plain file of the kind holds no posture and is removed first.
func putPosture(ctx context.Context, dir *guest.Directory, line []byte) error {
	if _, plain := readGuestLine(ctx, dir, postureFile, postureSaysMax); plain {
		if there, err := dir.Swap(ctx, postureFile, line); there || err != nil {
			return err //nolint:wrapcheck // the caller names it
		}
	}
	if err := ctx.Err(); err != nil { // the read may have failed for this alone
		return err //nolint:wrapcheck // the caller names it
	}
	if err := dir.Remove(ctx, postureFile); err != nil && !guest.IsMissing(err) {
		return fmt.Errorf("clear the last %s: %w", postureFile, err)
	}
	return dir.Publish(ctx, postureFile, line) //nolint:wrapcheck // the caller names it
}

// parsePostureStatus reads the host's answer to seq. The guest writes it, so any field that is not exactly the shape is no answer: a count
// is a plain decimal of at most postureCountDigits digits, and no more scenes took the posture than there are.
func parsePostureStatus(line string, seq uint64) (ports.PostureState, bool) {
	fields := strings.Split(line, " ")
	keys := []string{"scenes=", "sent=", "applied=", "failed=", "shown=", "ms=", "stands="}
	if len(fields) < 1+len(keys) || len(fields) > 2+len(keys) || fields[0] != "seq="+strconv.FormatUint(seq, 10) {
		return ports.PostureState{}, false
	}
	counts := make([]int, len(keys))
	for i, key := range keys {
		n, ok := postureCount(fields[1+i], key)
		if !ok {
			return ports.PostureState{}, false
		}
		counts[i] = n
	}
	answer := ports.PostureState{Scenes: counts[0], Sent: counts[1], Applied: counts[2], Failed: counts[3], Shown: counts[4] == 1,
		Took: time.Duration(counts[5]) * time.Millisecond, Orientation: model.Orientation(counts[6])} //nolint:gosec // refused below unless 0..4
	if answer.Sent > answer.Scenes || answer.Applied > answer.Sent || answer.Failed > answer.Scenes || counts[4] > 1 || counts[6] > 4 {
		return ports.PostureState{}, false
	}
	if len(fields) == 2+len(keys) {
		word, ok := strings.CutPrefix(fields[1+len(keys)], "error=")
		if !ok || !slices.Contains([]string{"no-answer", "malformed", "regions"}, word) {
			return ports.PostureState{}, false
		}
		answer.Error = word
	}
	return answer, true
}

func postureCount(field, key string) (int, bool) {
	value, ok := strings.CutPrefix(field, key)
	if !ok || value == "" || len(value) > postureCountDigits || (len(value) > 1 && value[0] == '0') ||
		strings.Trim(value, "0123456789") != "" {
		return 0, false
	}
	n, err := strconv.Atoi(value)
	return n, err == nil
}
