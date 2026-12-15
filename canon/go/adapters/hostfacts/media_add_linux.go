package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The media import (`device media add`, runtime/linux-media-import): the core writes the inbox mediaInbox/NN.EXT through the one
// door, then "<seq>\n<count>\n" in mediaRequestFile. DisplayHost's media follower starts the import helper, which imports exactly
// those names and answers "seq=<seq> outcome=<word> photos=<n> videos=<n> contacts=<n> failed=<n>\n" in mediaStatusFile, or the
// follower answers "outcome=no-helper\n" when this launch has no helper, or "outcome=no-privacy-service\n" when it hosts no TCC
// service (Photos and Contacts let the helper in only through one). The core removes the inbox after, whatever happened.
const (
	mediaInbox       = "media-in"
	mediaRequestFile = "media-request"
	mediaStatusFile  = "media-status"
	mediaLineMax     = 128
	// mediaInboxKeep is the most names the core removes from an inbox: the files it wrote and as many again the guest added.
	mediaInboxKeep = 32
	// mediaCountMax is the most a count in the answer may say: twelve vCards of 4 MiB hold far fewer contacts.
	mediaCountMax = 100_000
	// mediaInFlightMax is the most tmpfs bytes the core's media calls may leave charged to it: the bytes in flight, plus the
	// shared memory its cgroup holds already. The core writes the inbox to the device's tmpfs, so those pages count against the
	// core's own memory (3 GiB) until they are freed, and an app can keep them (a pipe it spliced them into) past Release.
	// Measured with 10 devices up and busy (4 rendering, 6 running flows): the core's shmem stayed under 100 KiB and its anon
	// under 250 MiB, so the gate subtracts no baseline, and 1 GiB leaves the core more than half of its 3 GiB.
	mediaInFlightMax = 1 << 30
	// mediaRoomSpare is the free space a call leaves on the device beyond the files three times over: the inbox, the import
	// helper's private copy and the photo library's own while the device imports them.
	mediaRoomSpare = 64 << 20
)

// mediaInFlight is the inbox bytes the core's media calls hold now; shmem reads the shared memory the core's cgroup is charged
// for (a test stubs it).
var mediaInFlight = struct { //nolint:gochecknoglobals // one count for the core process: its media calls share its memory
	shmem func() (int64, bool)
	sync.Mutex
	bytes int64
}{shmem: coreShmem}

// holdMediaBytes takes n of the core's media bytes, or ErrMediaBusy: when the bytes in flight, the shared memory the core is
// charged for already (pages an app still holds count there) and n are over mediaInFlightMax. The bytes a call has written
// show in both, so the count only errs high. release gives the bytes back.
func holdMediaBytes(n int64) (release func(), err error) {
	mediaInFlight.Lock()
	defer mediaInFlight.Unlock()
	shmem, _ := mediaInFlight.shmem()
	if shmem+mediaInFlight.bytes+n > mediaInFlightMax {
		return nil, ports.ErrMediaBusy
	}
	mediaInFlight.bytes += n
	return func() {
		mediaInFlight.Lock()
		mediaInFlight.bytes -= n
		mediaInFlight.Unlock()
	}, nil
}

var (
	errMediaAnswer = errors.New("the device's import helper answered no media status")
	mediaOutcome   = regexp.MustCompile(`^[a-z][a-z-]{0,30}$`)
)

func (o observer) AddMedia(ctx context.Context, files []ports.MediaFile, wait time.Duration) (ports.MediaState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.MediaState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return addMedia(ctx, dir, files, wait)
}

// addMedia fills the inbox in dir, publishes the request and waits up to wait for the answer to it. The inbox and the request
// are removed on the way out, answered or not, and every file the core wrote is emptied through its own descriptor, whatever
// name an app in the device moved it to.
func addMedia(ctx context.Context, dir *guest.Directory, files []ports.MediaFile, wait time.Duration) (ports.MediaState, error) {
	var total int64
	for _, file := range files {
		total += file.Size
	}
	release, err := holdMediaBytes(total)
	if err != nil {
		return ports.MediaState{}, ClassifyRead(err)
	}
	defer release()
	watch, err := dir.Watch()
	if err != nil {
		return ports.MediaState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	if err = clearMedia(ctx, dir); err != nil {
		return ports.MediaState{}, ClassifyRead(fmt.Errorf("%w: %w", ports.ErrMediaInboxHeld, err))
	}
	free, err := dir.Free()
	if err != nil {
		return ports.MediaState{}, ClassifyRead(err)
	}
	if need := 3*total + mediaRoomSpare; free < need {
		return ports.MediaState{}, ClassifyRead(fmt.Errorf("%w: %d MiB free, %d MiB needed", ports.ErrMediaNoRoom, free>>20, need>>20))
	}
	if err = dir.Remove(ctx, mediaStatusFile); err != nil && !guest.IsMissing(err) {
		return ports.MediaState{}, ClassifyRead(fmt.Errorf("clear the last media status: %w", err))
	}
	defer func() { _ = clearMedia(context.WithoutCancel(ctx), dir) }()
	written, err := fillInbox(ctx, dir, files)
	defer func() {
		for _, file := range written {
			_ = file.Release()
		}
	}()
	if err != nil {
		return ports.MediaState{}, ClassifyRead(err)
	}
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	if err = dir.Publish(ctx, mediaRequestFile, fmt.Appendf(nil, "%d\n%d\n", seq, len(files))); err != nil {
		return ports.MediaState{}, ClassifyRead(fmt.Errorf("publish the media request: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, mediaStatusFile, mediaLineMax); ok {
			if answer, answerSeq, ok := parseMediaStatus(line); ok && (answerSeq == seq || unsequenced(answer.Outcome)) {
				return answer, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			return ports.MediaState{}, ClassifyRead(fmt.Errorf("%w: %w", errMediaAnswer, err))
		}
	}
}

// clearMedia removes the request and the inbox (names only, never a link's target).
func clearMedia(ctx context.Context, dir *guest.Directory) error {
	if err := dir.Remove(ctx, mediaRequestFile); err != nil && !guest.IsMissing(err) {
		return err //nolint:wrapcheck // the caller says which step
	}
	return dir.RemoveFolder(ctx, mediaInbox, mediaInboxKeep) //nolint:wrapcheck // the caller says which step
}

// fillInbox makes the inbox and writes each file as NN.EXT, in order, exactly its size. It returns the files written so far,
// for the caller to Release, even when one fails.
func fillInbox(ctx context.Context, dir *guest.Directory, files []ports.MediaFile) ([]*guest.Written, error) {
	inbox, err := dir.MakeFolder(ctx, mediaInbox)
	if err != nil {
		return nil, fmt.Errorf("make the media inbox: %w", err)
	}
	defer func() { _ = inbox.Close() }()
	written := make([]*guest.Written, 0, len(files))
	for i, file := range files {
		name := fmt.Sprintf("%02d.%s", i+1, file.Ext)
		one, err := inbox.PublishFrom(ctx, name, file.Body, file.Size)
		if err != nil {
			return written, fmt.Errorf("write %s to the media inbox: %w", name, err)
		}
		written = append(written, one)
	}
	return written, nil
}

// unsequenced says the follower's own answers, which carry no sequence: the launch cannot carry out any request.
func unsequenced(outcome string) bool {
	return outcome == "no-helper" || outcome == "no-privacy-service"
}

// parseMediaStatus reads the answer. The guest writes it, so any field that is not exactly the shape is no answer; even the exact
// shape is only the device's own report (`device media add` says so).
func parseMediaStatus(line string) (ports.MediaState, uint64, bool) {
	if outcome, found := strings.CutPrefix(line, "outcome="); found && unsequenced(outcome) {
		return ports.MediaState{Outcome: outcome}, 0, true
	}
	fields := strings.Split(line, " ") // one space each: no tab, no run of spaces
	if len(line) > mediaLineMax || len(fields) != 6 {
		return ports.MediaState{}, 0, false
	}
	var values [6]string
	for i, key := range []string{"seq=", "outcome=", "photos=", "videos=", "contacts=", "failed="} {
		value, found := strings.CutPrefix(fields[i], key)
		if !found {
			return ports.MediaState{}, 0, false
		}
		values[i] = value
	}
	seq, err := strconv.ParseUint(values[0], 10, 64)
	if err != nil || strconv.FormatUint(seq, 10) != values[0] || !mediaOutcome.MatchString(values[1]) {
		return ports.MediaState{}, 0, false
	}
	var counts [4]int
	for i, value := range values[2:] {
		n, err := strconv.Atoi(value)
		if err != nil || n < 0 || n > mediaCountMax || strconv.Itoa(n) != value { // no leading zero, no sign
			return ports.MediaState{}, 0, false
		}
		counts[i] = n
	}
	return ports.MediaState{Outcome: values[1], Photos: counts[0], Videos: counts[1], Contacts: counts[2], Failed: counts[3]}, seq, true
}

// coreShmem is the "shmem" of the memory cgroup this process runs in (cgroup v2), the tmpfs pages it is charged for; false when
// it cannot be read (no unified cgroup), and then the gate counts only the bytes in flight.
func coreShmem() (int64, bool) {
	raw, err := readCapped("/proc/self/cgroup", loadFileLimit)
	if err != nil {
		return 0, false
	}
	path, found := strings.CutPrefix(strings.TrimSpace(string(raw)), "0::")
	if !found || strings.Contains(path, "\n") || strings.Contains(path, "..") {
		return 0, false
	}
	stat, err := readCapped("/sys/fs/cgroup"+filepath.Clean("/"+path)+"/memory.stat", loadFileLimit)
	if err != nil {
		return 0, false
	}
	for line := range strings.SplitSeq(string(stat), "\n") {
		if value, ok := strings.CutPrefix(line, "shmem "); ok {
			n, err := strconv.ParseInt(value, 10, 64)
			return n, err == nil
		}
	}
	return 0, false
}
