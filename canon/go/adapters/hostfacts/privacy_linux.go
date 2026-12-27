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

// The display host's privacy follower (runtime host_scene.m): the core publishes "<seq>\n<action> <bundle id> <service>\n" in
// privacyRequestFile and the host answers "seq=<seq> outcome=<word> service=<service or ->\n" in privacyStatusFile once it set
// the service (`device privacy`).
const (
	privacyRequestFile = "privacy-request"
	privacyStatusFile  = "privacy-status"
	privacyLineMax     = 128
)

var (
	errHostAnswer = errors.New("display host gave no answer")
	// privacyWord is the only shape of a guest-written outcome or service that counts as an answer.
	privacyWord = regexp.MustCompile(`^[a-z][a-z-]{0,30}$`)
)

func (o observer) Privacy(ctx context.Context, action, bundle, service string, wait time.Duration) (ports.PrivacyState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.PrivacyState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return askPrivacy(ctx, dir, action+" "+bundle+" "+service, wait)
}

// askPrivacy publishes one privacy request (the checked "<action> <bundle> <service>") in dir and waits up to wait for the
// display host's answer to it.
func askPrivacy(ctx context.Context, dir *guest.Directory, request string, wait time.Duration) (ports.PrivacyState, error) {
	return askHost(ctx, dir, &hostQuestion{request: privacyRequestFile, status: privacyStatusFile, lineMax: privacyLineMax}, request, wait,
		parsePrivacyStatus)
}

// hostQuestion is one follower of the display host: the file it reads its requests from and the file it answers in.
type hostQuestion struct {
	request, status string
	lineMax         int64
}

// askHost publishes "<seq>\n<request>\n" for one follower of the display host and waits up to wait for the answer that names seq.
func askHost[State any](ctx context.Context, dir *guest.Directory, host *hostQuestion, request string, wait time.Duration,
	parse func(line string) (State, uint64, bool),
) (State, error) {
	var none State
	watch, err := dir.Watch()
	if err != nil {
		return none, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	// Publish never replaces a name, so the last request goes first; the follower sees no file in between and waits for the next
	if err = dir.Remove(ctx, host.request); err != nil && !guest.IsMissing(err) {
		return none, ClassifyRead(fmt.Errorf("clear the last %s: %w", host.request, err))
	}
	if err = dir.Publish(ctx, host.request, fmt.Appendf(nil, "%d\n%s\n", seq, request)); err != nil {
		return none, ClassifyRead(fmt.Errorf("publish the %s: %w", host.request, err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, host.status, host.lineMax); ok {
			if answer, answerSeq, ok := parse(line); ok && answerSeq == seq {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return none, ClassifyRead(fmt.Errorf("%w in %s: %w", errHostAnswer, host.status, err))
		}
	}
}

// parsePrivacyStatus reads the host's answer. The guest writes it, so any field that is not exactly the shape is no answer. Even
// the exact shape is only the device's own report: any app in the device can write it (`device privacy` says so).
func parsePrivacyStatus(line string) (ports.PrivacyState, uint64, bool) {
	if len(line) > privacyLineMax {
		return ports.PrivacyState{}, 0, false
	}
	fields := strings.Split(line, " ") // one space each: no tab, no run of spaces
	if len(fields) != 3 {
		return ports.PrivacyState{}, 0, false
	}
	var values [3]string
	for i, key := range []string{"seq=", "outcome=", "service="} {
		value, found := strings.CutPrefix(fields[i], key)
		if !found {
			return ports.PrivacyState{}, 0, false
		}
		values[i] = value
	}
	seq, err := strconv.ParseUint(values[0], 10, 64)
	canonical := err == nil && strconv.FormatUint(seq, 10) == values[0] // no leading zero
	if !canonical || !privacyWord.MatchString(values[1]) || (values[2] != "-" && !privacyWord.MatchString(values[2])) {
		return ports.PrivacyState{}, 0, false
	}
	answer := ports.PrivacyState{Outcome: values[1]}
	if values[2] != "-" {
		answer.Service = values[2]
	}
	return answer, seq, true
}
