package hostfacts

import (
	"context"
	"fmt"
	"io"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/domain/observe"
	"frostline/ports"
)

// The display host's Face ID follower (runtime host_scene.m): the core publishes "<seq>\n<word>\n" in faceRequestFile and the host
// answers "seq=<seq> outcome=<word> enrolled=<0|1> asking=<0|1>\n" in faceStatusFile (`device face-id`). sheetFile is the host's record
// of a sheet of iOS's own above the app (system_sheet.h), written when one comes and when it goes.
const (
	faceRequestFile = "face-request"
	faceStatusFile  = "face-status"
	faceLineMax     = 128
	sheetFile       = "frostline-system-sheet.json"
	maxSheetRead    = 4 << 10
	faceLeaves      = 4 * time.Second // how long a match waits for the sheet to go
)

func (o observer) Face(ctx context.Context, word string, asked, wait time.Duration) (ports.FaceState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.FaceState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return showFace(ctx, dir, word, asked, wait)
}

// showFace sends word; "match" and "no-match" once Face ID's sheet is up, waiting up to asked for it, and a match until the sheet has gone.
func showFace(ctx context.Context, dir *guest.Directory, word string, asked, wait time.Duration) (ports.FaceState, error) {
	host := &hostQuestion{request: faceRequestFile, status: faceStatusFile, lineMax: faceLineMax}
	if word != "match" && word != "no-match" {
		return askHost(ctx, dir, host, word, wait, parseFaceStatus)
	}
	state, err := askHost(ctx, dir, host, "status", wait, parseFaceStatus)
	if err != nil {
		return state, err
	}
	if !state.Asking {
		if !state.Enrolled || !awaitSheet(ctx, dir, true, asked) {
			state.Outcome = "not-asked"
			return state, faceStopped(ctx)
		}
	}
	if state, err = askHost(ctx, dir, host, word, wait, parseFaceStatus); err != nil || word != "match" || state.Outcome != "done" {
		return state, err
	}
	state.Asking = !awaitSheet(ctx, dir, false, faceLeaves)
	return state, faceStopped(ctx)
}

// faceStopped is the caller's own end, if that is why a wait here was over.
func faceStopped(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("device face-id: %w", err)
	}
	return nil
}

// awaitSheet waits up to wait for Face ID's sheet to be up, or not to be, and says whether it is so.
func awaitSheet(ctx context.Context, dir *guest.Directory, up bool, wait time.Duration) bool {
	watch, err := dir.Watch()
	if err != nil {
		return false
	}
	defer func() { _ = watch.Close() }()
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if faceSheetUp(ctx, dir) == up {
			return true
		}
		if watch.Wait(waitCtx) != nil {
			return false
		}
	}
}

// faceSheetUp reads the host's record of the sheet above the app.
func faceSheetUp(ctx context.Context, dir *guest.Directory) bool {
	snapshot, err := dir.ReadFile(ctx, sheetFile, maxSheetRead)
	if err != nil {
		return false
	}
	raw, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return false
	}
	sheet := guest.ValidateSheet(raw)
	return sheet != nil && sheet.Service == observe.FaceIDSheet
}

// parseFaceStatus reads the host's answer. The guest writes it, so any field that is not exactly the shape is no answer; even the exact
// shape is only the device's own report.
func parseFaceStatus(line string) (ports.FaceState, uint64, bool) {
	fields := strings.Split(line, " ") // one space each: no tab, no run of spaces
	if len(fields) != 4 {
		return ports.FaceState{}, 0, false
	}
	var values [4]string
	for i, key := range []string{"seq=", "outcome=", "enrolled=", "asking="} {
		value, found := strings.CutPrefix(fields[i], key)
		if !found || i > 1 && value != "0" && value != "1" {
			return ports.FaceState{}, 0, false
		}
		values[i] = value
	}
	seq, ok := canonicalUint(values[0], 64)
	if !ok || !privacyWord.MatchString(values[1]) {
		return ports.FaceState{}, 0, false
	}
	return ports.FaceState{Outcome: values[1], Enrolled: values[2] == "1", Asking: values[3] == "1"}, seq, true
}
