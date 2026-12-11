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

// The display host's push follower (runtime host_scene.m): the core publishes "<seq>\n<bundle id>\n<payload JSON>" in
// pushRequestFile and the host answers "seq=<seq> outcome=<word> foreground=<0|1> id=<request id>\n" in pushStatusFile once
// its notification engine handled it (`device push`).
const (
	pushRequestFile = "push-request"
	pushStatusFile  = "push-status"
	pushLineMax     = 160
)

var (
	errPushAnswer = errors.New("display host answered no push status")
	// pushOutcome and pushID are the only shapes of the guest-written fields that count as an answer.
	pushOutcome = regexp.MustCompile(`^[a-z][a-z-]{0,30}$`)
	pushID      = regexp.MustCompile(`^(-|[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12})$`)
)

func (o observer) Push(ctx context.Context, bundle string, payload []byte, wait time.Duration) (ports.PushState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.PushState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return askPush(ctx, dir, bundle, payload, wait)
}

// askPush publishes one push request in dir and waits up to wait for the display host's answer to it.
func askPush(ctx context.Context, dir *guest.Directory, bundle string, payload []byte, wait time.Duration) (ports.PushState, error) {
	watch, err := dir.Watch()
	if err != nil {
		return ports.PushState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	// Publish never replaces a name, so the last request goes first; the follower sees no file in between and waits for the next
	if err = dir.Remove(ctx, pushRequestFile); err != nil && !guest.IsMissing(err) {
		return ports.PushState{}, ClassifyRead(fmt.Errorf("clear the last push request: %w", err))
	}
	body := fmt.Appendf(nil, "%d\n%s\n", seq, bundle)
	if err = dir.Publish(ctx, pushRequestFile, append(body, payload...)); err != nil {
		return ports.PushState{}, ClassifyRead(fmt.Errorf("publish the push request: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, pushStatusFile, pushLineMax); ok { // its own cap: the longest answer is over the scene line's
			if answer, answerSeq, ok := parsePushStatus(line); ok && answerSeq == seq {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.PushState{}, ClassifyRead(fmt.Errorf("%w: %w", errPushAnswer, err))
		}
	}
}

// parsePushStatus reads the host's answer. The guest writes it, so any field that is not exactly the shape is no answer.
func parsePushStatus(line string) (ports.PushState, uint64, bool) {
	if len(line) > pushLineMax {
		return ports.PushState{}, 0, false
	}
	fields := strings.Fields(line)
	if len(fields) != 4 {
		return ports.PushState{}, 0, false
	}
	var (
		answer ports.PushState
		seq    uint64
	)
	for i, key := range []string{"seq=", "outcome=", "foreground=", "id="} {
		value, found := strings.CutPrefix(fields[i], key)
		if !found {
			return ports.PushState{}, 0, false
		}
		switch i {
		case 0:
			n, err := strconv.ParseUint(value, 10, 64)
			if err != nil {
				return ports.PushState{}, 0, false
			}
			seq = n
		case 1:
			if !pushOutcome.MatchString(value) {
				return ports.PushState{}, 0, false
			}
			answer.Outcome = value
		case 2:
			if value != "0" && value != "1" {
				return ports.PushState{}, 0, false
			}
			answer.Foreground = value == "1"
		case 3:
			if !pushID.MatchString(value) {
				return ports.PushState{}, 0, false
			}
			if value != "-" {
				answer.ID = value
			}
		}
	}
	return answer, seq, true
}
