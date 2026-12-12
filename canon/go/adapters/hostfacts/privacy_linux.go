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
	errPrivacyAnswer = errors.New("display host answered no privacy status")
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
	watch, err := dir.Watch()
	if err != nil {
		return ports.PrivacyState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	// Publish never replaces a name, so the last request goes first; the follower sees no file in between and waits for the next
	if err = dir.Remove(ctx, privacyRequestFile); err != nil && !guest.IsMissing(err) {
		return ports.PrivacyState{}, ClassifyRead(fmt.Errorf("clear the last privacy request: %w", err))
	}
	if err = dir.Publish(ctx, privacyRequestFile, fmt.Appendf(nil, "%d\n%s\n", seq, request)); err != nil {
		return ports.PrivacyState{}, ClassifyRead(fmt.Errorf("publish the privacy request: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, privacyStatusFile, privacyLineMax); ok {
			if answer, answerSeq, ok := parsePrivacyStatus(line); ok && answerSeq == seq {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.PrivacyState{}, ClassifyRead(fmt.Errorf("%w: %w", errPrivacyAnswer, err))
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
