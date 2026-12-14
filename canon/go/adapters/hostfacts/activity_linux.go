package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The display host's activity follower (runtime host_scene.m): the core publishes "<seq>\n<bundle id>\n<https link>" in
// activityRequestFile and the host answers "seq=<seq> outcome=<word>\n" in activityStatusFile once it handed the app's scene a
// browsing-web user activity for the link, as a device does for a universal link (`device open-url`).
const (
	activityRequestFile = "activity-request"
	activityStatusFile  = "activity-status"
	activityLineMax     = 64
)

var (
	errActivityAnswer = errors.New("display host answered no activity status")
	// activityOutcome is the only shape of the guest-written outcome that counts as an answer.
	activityOutcome = regexp.MustCompile(`^[a-z][a-z-]{0,30}$`)
)

func (o observer) ContinueActivity(ctx context.Context, bundle, link string, wait time.Duration) (ports.ActivityState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.ActivityState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return askActivity(ctx, dir, bundle, link, wait)
}

// askActivity publishes one activity request in dir and waits up to wait for the display host's answer to it.
func askActivity(ctx context.Context, dir *guest.Directory, bundle, link string, wait time.Duration) (ports.ActivityState, error) {
	watch, err := dir.Watch()
	if err != nil {
		return ports.ActivityState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	// Publish never replaces a name, so the last request goes first; the follower sees no file in between and waits for the next
	if err = dir.Remove(ctx, activityRequestFile); err != nil && !guest.IsMissing(err) {
		return ports.ActivityState{}, ClassifyRead(fmt.Errorf("clear the last activity request: %w", err))
	}
	if err = dir.Publish(ctx, activityRequestFile, fmt.Appendf(nil, "%d\n%s\n%s\n", seq, bundle, link)); err != nil {
		return ports.ActivityState{}, ClassifyRead(fmt.Errorf("publish the activity request: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, activityStatusFile, activityLineMax); ok {
			if answer, answerSeq, ok := parseActivityStatus(line); ok && answerSeq == seq {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.ActivityState{}, ClassifyRead(fmt.Errorf("%w: %w", errActivityAnswer, err))
		}
	}
}

// parseActivityStatus reads the host's answer. The guest writes it, so anything that is not exactly the shape is no answer.
func parseActivityStatus(line string) (ports.ActivityState, uint64, bool) {
	if len(line) > activityLineMax {
		return ports.ActivityState{}, 0, false
	}
	fields := strings.Split(line, " ")
	if len(fields) != 2 {
		return ports.ActivityState{}, 0, false
	}
	value, found := strings.CutPrefix(fields[0], "seq=")
	if !found || value == "" || strings.ContainsFunc(value, func(r rune) bool { return r < '0' || r > '9' }) {
		return ports.ActivityState{}, 0, false
	}
	seq, err := strconv.ParseUint(value, 10, 64)
	if err != nil {
		return ports.ActivityState{}, 0, false
	}
	outcome, found := strings.CutPrefix(fields[1], "outcome=")
	if !found || !activityOutcome.MatchString(outcome) {
		return ports.ActivityState{}, 0, false
	}
	return ports.ActivityState{Outcome: outcome}, seq, true
}
