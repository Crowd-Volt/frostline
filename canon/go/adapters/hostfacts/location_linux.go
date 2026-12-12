package hostfacts

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The display host's location follower (runtime host_scene.m): the core publishes "<seq>\n<set|route MS|clear>\n" then one
// "<lat> <lon>\n" line per point in locationRequestFile, and the host answers "seq=<seq> outcome=<word> points=<n>\n" in
// locationStatusFile once locationd has the location (`device location`).
const (
	locationRequestFile = "location-request"
	locationStatusFile  = "location-status"
	locationLineMax     = 128
)

var errLocationAnswer = errors.New("display host answered no location status")

func (o observer) Location(ctx context.Context, change string, points []ports.Coordinate, every, wait time.Duration) (ports.LocationState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.LocationState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return askLocation(ctx, dir, locationRequest(change, points, every), wait)
}

// locationRequest is the request's body after its seq line: the change, then each point with six decimals (about 0.1 m).
func locationRequest(change string, points []ports.Coordinate, every time.Duration) []byte {
	var b bytes.Buffer
	b.WriteString(change)
	if change == "route" {
		fmt.Fprintf(&b, " %d", every.Milliseconds())
	}
	b.WriteByte('\n')
	for _, p := range points {
		fmt.Fprintf(&b, "%s %s\n", strconv.FormatFloat(p.Latitude, 'f', 6, 64), strconv.FormatFloat(p.Longitude, 'f', 6, 64))
	}
	return b.Bytes()
}

// askLocation publishes one location request (the body locationRequest made) in dir and waits up to wait for the display host's
// answer to it.
func askLocation(ctx context.Context, dir *guest.Directory, body []byte, wait time.Duration) (ports.LocationState, error) {
	watch, err := dir.Watch()
	if err != nil {
		return ports.LocationState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	// Publish never replaces a name, so the last request goes first; the follower sees no file in between and waits for the next
	if err = dir.Remove(ctx, locationRequestFile); err != nil && !guest.IsMissing(err) {
		return ports.LocationState{}, ClassifyRead(fmt.Errorf("clear the last location request: %w", err))
	}
	if err = dir.Publish(ctx, locationRequestFile, append(fmt.Appendf(nil, "%d\n", seq), body...)); err != nil {
		return ports.LocationState{}, ClassifyRead(fmt.Errorf("publish the location request: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, locationStatusFile, locationLineMax); ok {
			if answer, answerSeq, ok := parseLocationStatus(line); ok && answerSeq == seq {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.LocationState{}, ClassifyRead(fmt.Errorf("%w: %w", errLocationAnswer, err))
		}
	}
}

// parseLocationStatus reads the host's answer. The guest writes it, so any field that is not exactly the shape is no answer; even
// the exact shape is only the device's own report (`device location` says so).
func parseLocationStatus(line string) (ports.LocationState, uint64, bool) {
	fields := strings.Split(line, " ") // one space each: no tab, no run of spaces
	if len(fields) != 3 {
		return ports.LocationState{}, 0, false
	}
	var values [3]string
	for i, key := range []string{"seq=", "outcome=", "points="} {
		value, found := strings.CutPrefix(fields[i], key)
		if !found {
			return ports.LocationState{}, 0, false
		}
		values[i] = value
	}
	seq, err := strconv.ParseUint(values[0], 10, 64)
	points, pointsErr := strconv.ParseUint(values[2], 10, 16)
	canonical := err == nil && pointsErr == nil && strconv.FormatUint(seq, 10) == values[0] &&
		strconv.FormatUint(points, 10) == values[2] // no leading zero, no sign
	if !canonical || !privacyWord.MatchString(values[1]) {
		return ports.LocationState{}, 0, false
	}
	return ports.LocationState{Outcome: values[1], Points: int(points)}, seq, true
}
