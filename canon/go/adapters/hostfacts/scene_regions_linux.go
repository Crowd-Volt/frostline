package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The display host's scene-region follower (runtime host_scene.m, on for every dual-panel launch): the core publishes one spec
// line in sceneRegionsFile ("" for none, "division:X,Y,W,H" for a fold) and the host answers "spec=<spec> scenes=<n> sent=<k>\n"
// in sceneRegionsStatus once it sent the spec to its app scenes as a settings update (`device posture`). The answer carries no
// seq: the core removes the last answer before it publishes and takes only an answer naming its own spec.
const (
	sceneRegionsFile   = "scene-regions"
	sceneRegionsStatus = "scene-regions-status"
	regionsLineMax     = 256
	// regionsCountDigits caps a count in the answer: the guest writes it.
	regionsCountDigits = 6
)

var errRegionsAnswer = errors.New("display host answered no scene-regions status")

func (o observer) SceneRegions(ctx context.Context, spec string, wait time.Duration) (ports.RegionsState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.RegionsState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return askRegions(ctx, dir, spec, wait)
}

// askRegions publishes one spec in dir and waits up to wait for the display host's answer naming it.
func askRegions(ctx context.Context, dir *guest.Directory, spec string, wait time.Duration) (ports.RegionsState, error) {
	watch, err := dir.Watch()
	if err != nil {
		return ports.RegionsState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	// The last answer goes first, so an answer to the last request for the same spec is never taken for this one's
	for _, name := range []string{sceneRegionsStatus, sceneRegionsFile} { // Publish never replaces a name
		if err = dir.Remove(ctx, name); err != nil && !guest.IsMissing(err) {
			return ports.RegionsState{}, ClassifyRead(fmt.Errorf("clear the last %s: %w", name, err))
		}
	}
	if err = dir.Publish(ctx, sceneRegionsFile, []byte(spec+"\n")); err != nil {
		return ports.RegionsState{}, ClassifyRead(fmt.Errorf("publish the scene regions: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, sceneRegionsStatus, regionsLineMax); ok {
			if answer, ok := parseRegionsStatus(line); ok && answer.Spec == spec {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.RegionsState{}, ClassifyRead(fmt.Errorf("%w: %w", errRegionsAnswer, err))
		}
	}
}

// parseRegionsStatus reads the host's answer. The guest writes it, so any field that is not exactly the shape is no answer: a
// count is a plain decimal of at most regionsCountDigits digits, and sent is never more than scenes.
func parseRegionsStatus(line string) (ports.RegionsState, bool) {
	fields := strings.Split(line, " ")
	if len(fields) != 3 {
		return ports.RegionsState{}, false
	}
	spec, ok := strings.CutPrefix(fields[0], "spec=")
	if !ok || !validRegionSpec(spec) {
		return ports.RegionsState{}, false
	}
	scenes, ok := regionsCount(fields[1], "scenes=")
	sent, sentOK := regionsCount(fields[2], "sent=")
	if !ok || !sentOK || sent > scenes {
		return ports.RegionsState{}, false
	}
	return ports.RegionsState{Spec: spec, Scenes: scenes, Sent: sent}, true
}

func regionsCount(field, key string) (int, bool) {
	value, ok := strings.CutPrefix(field, key)
	if !ok || value == "" || len(value) > regionsCountDigits || (len(value) > 1 && value[0] == '0') ||
		strings.Trim(value, "0123456789") != "" {
		return 0, false
	}
	n, err := strconv.Atoi(value)
	return n, err == nil
}

// validRegionSpec is the spec alphabet the core writes: a kind word, then decimal numbers.
func validRegionSpec(spec string) bool {
	return strings.Trim(spec, "abcdefghijklmnopqrstuvwxyz0123456789.,:-") == ""
}
