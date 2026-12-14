package main

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/principal"
	"frostline/domain/room"
	"frostline/schema"
)

// userCheckTakes are the open-ended background takes one run of the user checks holds at once (#3010): rec_native's
// `record DIR --native --strip --background` and ui_main's `record DIR --layers --background --min-frames 1`.
func userCheckTakes(run string) []*schema.RecordArgs {
	yes, one := true, int64(1)
	native, layers := "/caller/"+run+"-rec", "/caller/"+run+"-layers"
	return []*schema.RecordArgs{
		{Out: &native, Background: &yes, Native: &yes, Strip: &yes},
		{Out: &layers, Background: &yes, Layers: &yes, MinFrames: &one},
	}
}

// #3010: two runs of the user checks side by side as one account (the canary's checks 5 and 5s, a CI user's two jobs) hold four
// open-ended takes at once. Each was held at its folder's cap and its tar's, so the fourth was refused "no room for another
// recording of yours" with a TiB free (12-14 lab 3, 192 GB free). A take is held for its folder now: all four fit the 20 GiB share.
func TestTheOpenEndedTakesOfTwoUserCheckRunsFitOneShare(t *testing.T) {
	const block = 4096
	state := t.TempDir()
	b := archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: 1 << 40, inodes: 10_000_000}, block, nil
	}}
	user := principal.Principal{UID: 1000, Account: "user"}
	scope := writeRecordSessionFixture(t, state)
	var open []*recordDirectory
	defer func() {
		for _, d := range open {
			d.Close()
		}
	}()
	for _, run := range []string{"fl1", "fl1s"} {
		for _, args := range userCheckTakes(run) {
			d, err := b.beginRecording(t.Context(), state, user, "dev", scope, args)
			if err != nil {
				t.Fatalf("%s was refused beside the other run's takes: %v", *args.Out, err)
			}
			open = append(open, d)
		}
	}
}

// A stopped take's tar is held while it is made, for what the take wrote (room.TarReserve of its output folder), and never less than
// the tar it packs. When the share is really full the hold is refused in the room's words; a take whose tar is made needs none.
func TestAStoppedTakesTarIsHeldForWhatItWrote(t *testing.T) {
	const block = 4096
	state := t.TempDir()
	free := uint64(1 << 40)
	b := archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: free, inodes: 10_000_000}, block, nil
	}}
	user := principal.Principal{UID: 1000, Account: "user"}
	scope := writeRecordSessionFixture(t, state)
	d, err := b.beginRecording(t.Context(), state, user, "dev", scope, userCheckTakes("fl1")[0])
	if err != nil || d == nil {
		t.Fatal("no take:", err)
	}
	defer d.Close()
	out := filepath.Join(d.path, "output")
	must(t, os.MkdirAll(filepath.Join(out, "frames"), 0o700))
	must(t, os.WriteFile(filepath.Join(out, "summary.json"), []byte(`{"frames": 3}`), 0o600))
	for i, n := range []int{1, 70_000, 2_000_001} {
		must(t, os.WriteFile(filepath.Join(out, "frames", strings.Repeat("f", i+1)+".png"), bytes.Repeat([]byte{7}, n), 0o600))
	}

	handle, err := b.reserveTar(t.Context(), state, user, d)
	must(t, err)
	held := b.book.Sum(user.UID, archiveUsage.plus)
	root, err := os.OpenRoot(out)
	must(t, err)
	defer func() { _ = root.Close() }()
	var tarball bytes.Buffer
	must(t, packRecording(t.Context(), root, &tarball))
	packed := uint64(tarball.Len()) //nolint:gosec // a length is not negative
	if held.bytes < packed || held.bytes > 2*packed+64*block || held.inodes != 1 {
		t.Fatalf("the tar of %d bytes is held at %+v", tarball.Len(), held)
	}
	b.release(handle)
	if left := b.book.Sum(user.UID, archiveUsage.plus); left != (archiveUsage{}) {
		t.Fatalf("release left %+v held", left)
	}

	// The box keeps its floor: with room for the take and not its tar, the stop is refused and says which limit.
	charges, err := recordingUsage(t.Context(), state, user.UID, block)
	must(t, err)
	free = archiveDiskFloor + charges.active.bytes + held.bytes/2
	_, err = b.reserveTar(t.Context(), state, user, d)
	var refused *room.Refusal
	if !errors.Is(err, errArchiveSpace) || !errors.As(err, &refused) || !strings.Contains(refused.What, "short of disk") {
		t.Fatalf("a tar past the floor was not refused in the room's words: %v", err)
	}

	must(t, os.WriteFile(filepath.Join(d.path, recordTarName), tarball.Bytes(), 0o600))
	if handle, err := b.reserveTar(t.Context(), state, user, d); handle != 0 || err != nil {
		t.Fatalf("a take with its tar made was held again: %d %v", handle, err)
	}
}
