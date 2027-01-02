package hostfacts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/events"
	"frostline/ports"
)

// Recordings is ports.RecordFolders over the folder a take's recorder writes: Python's frostline_record stop protocol (the
// recorder-identity.json receipt, the stop marker, the pidfd) and its readers (live.json, the completion marker, a recovered
// summary). The folder is the core's own private one; every file in it is the recorder's, written as the service user.
type Recordings struct{}

var _ ports.RecordFolders = Recordings{}

const (
	maxRecordFile   = 4 << 20 // summary.json, live.json and the receipts are small; a take's frames are never read here
	recordStartWait = 10 * time.Second
	recordVideoWait = 30 * time.Second
)

// How long a recorder that is gone without a summary is waited for (tests shorten it).
var recordGoneWait = 3 * time.Second //nolint:gochecknoglobals // a fixed table

// recordFile reads one regular file of the take's folder: no link, owned by the service, bounded.
func recordFile(root *os.Root, name string, checkMode bool) ([]byte, error) {
	f, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller tests the error's kind
	}
	defer func() { _ = f.Close() }()
	st, err := f.Stat()
	if err != nil {
		return nil, err //nolint:wrapcheck // as above
	}
	info, ok := st.Sys().(*syscall.Stat_t)
	if !st.Mode().IsRegular() || !ok || int(info.Uid) != os.Geteuid() || st.Size() > maxRecordFile || (checkMode && st.Mode().Perm()&0o022 != 0) {
		return nil, &ports.OwnershipError{Message: "untrusted recording file " + name}
	}
	data, err := io.ReadAll(io.LimitReader(f, maxRecordFile+1))
	if err != nil {
		return nil, err //nolint:wrapcheck // as above
	}
	return data, nil
}

func decodeObject(data []byte) (map[string]any, error) {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber() // a summary keeps its numbers as the recorder wrote them (1.0 stays 1.0)
	var obj map[string]any
	if err := dec.Decode(&obj); err != nil || obj == nil {
		return nil, errors.New("not a JSON object")
	}
	return obj, nil
}

// Live implements ports.RecordFolders.
func (Recordings) Live(dir string) (ports.StopAnswer, string, error) {
	root, err := os.OpenRoot(dir)
	if err != nil {
		return nil, "", ports.ErrNoLive
	}
	defer func() { _ = root.Close() }()
	data, err := recordFile(root, "live.json", false)
	if err != nil {
		return nil, "", ports.ErrNoLive
	}
	live, err := decodeObject(data)
	if err != nil {
		return nil, "", ports.ErrNoLive
	}
	session := ""
	if raw, serr := recordFile(root, "session.json", false); serr == nil {
		var ident struct {
			Session string `json:"session"`
		}
		if json.Unmarshal(raw, &ident) == nil {
			session = ident.Session
		}
	}
	return toDoc(live), session, nil
}

// procRoot is where processes are read (a test shows one a /proc that hides them).
var procRoot = "/proc" //nolint:gochecknoglobals // replaced in tests only

// procStat is the fields of /proc/PID/stat after the command name: state is field 3, start the start time in ticks (field 22).
func procStat(pid int) (state, start string, err error) {
	raw, err := os.ReadFile(filepath.Join(procRoot, strconv.Itoa(pid), "stat")) //nolint:gosec // a pid's own record
	if err != nil {
		return "", "", err //nolint:wrapcheck // the caller tests the error's kind
	}
	end := bytes.LastIndexByte(raw, ')')
	if end < 0 {
		return "", "", errors.New("malformed stat")
	}
	fields := strings.Fields(string(raw[end+1:]))
	if len(fields) < 20 {
		return "", "", errors.New("malformed stat")
	}
	return fields[0], fields[19], nil
}

// Alive implements ports.RecordFolders.
func (Recordings) Alive(dir string) (alive, known bool) {
	root, err := os.OpenRoot(dir)
	if err != nil {
		return false, false
	}
	defer func() { _ = root.Close() }()
	raw, err := recordFile(root, "recorder.pid", false)
	if err != nil {
		return false, false
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(raw)))
	if err != nil || pid < 1 {
		return false, false
	}
	return pidRuns(pid), true
}

// pidRuns says whether pid runs (a zombie does not). A box's /proc may hide a process that runs, from its own account too
// (hidepid=invisible, a team box, and a recorder that is not a worker of its own: #2134): one that is not there is asked for by a
// signal that is not sent, as frostline_record._signals does.
func pidRuns(pid int) bool {
	state, _, err := procStat(pid)
	if errors.Is(err, os.ErrNotExist) {
		return processAlive(pid)
	}
	return err == nil && state != "Z"
}

// procIdentity is Python's process_identity: what proves a pid is still the process a receipt names.
type procIdentity struct {
	Boot  string `json:"boot_id"`
	Start string `json:"start_ticks"`
	UIDs  []int  `json:"uids"`
	PID   int    `json:"pid"`
}

func processIdentity(pid int) (procIdentity, string, error) {
	state, start, err := procStat(pid)
	if err != nil {
		return procIdentity{}, "", err
	}
	status, err := os.ReadFile(filepath.Join(procRoot, strconv.Itoa(pid), "status")) //nolint:gosec // as above
	if err != nil {
		return procIdentity{}, "", err //nolint:wrapcheck // the caller tests the error's kind
	}
	var uids []int
	for line := range strings.SplitSeq(string(status), "\n") {
		if rest, ok := strings.CutPrefix(line, "Uid:"); ok {
			for _, field := range strings.Fields(rest) {
				n, convErr := strconv.Atoi(field)
				if convErr != nil {
					return procIdentity{}, "", convErr //nolint:wrapcheck // as above
				}
				uids = append(uids, n)
			}
			break
		}
	}
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return procIdentity{}, "", err //nolint:wrapcheck // as above
	}
	return procIdentity{PID: pid, Start: start, UIDs: uids, Boot: strings.TrimSpace(string(boot))}, state, nil
}

func (a procIdentity) same(b procIdentity) bool {
	if a.PID != b.PID || a.Start != b.Start || a.Boot != b.Boot || len(a.UIDs) != len(b.UIDs) {
		return false
	}
	for i := range a.UIDs {
		if a.UIDs[i] != b.UIDs[i] {
			return false
		}
	}
	return true
}

// receipt is recorder-identity.json: the recorder's process identity, and what the take is bound to.
type receipt struct {
	Output  string          `json:"output"`
	Session json.RawMessage `json:"session"`
	procIdentity
	Directory [2]uint64 `json:"directory"`
	Ino       uint64    `json:"ino"` // the process's pidfs inode; 0 in a receipt from before it was written, and before Linux 6.9
	Version   int       `json:"version"`
	Owner     int       `json:"owner"`
}

// runs says that the process the receipt names still runs, by its inode, which needs no /proc; without one by what /proc says of it.
func (r *receipt) runs() bool {
	if r.Ino != 0 {
		boot, err := readBounded("/proc/sys/kernel/random/boot_id", 4096)
		return err == nil && strings.TrimSpace(string(boot)) == r.Boot && events.Runs(r.PID, r.Ino)
	}
	actual, state, err := processIdentity(r.PID)
	return err == nil && actual.same(r.procIdentity) && state != "Z"
}

// sessionNames is the run and the session a receipt's binding names.
func sessionNames(raw json.RawMessage) (run, session string, err error) {
	var s struct {
		Session string `json:"session"`
		Run     string `json:"run"`
	}
	if err := json.Unmarshal(raw, &s); err != nil {
		return "", "", err //nolint:wrapcheck // the caller only tests failure
	}
	return s.Run, s.Session, nil
}

// sameJSON is Python's == on two decoded JSON values.
func sameJSON(a, b []byte) bool {
	var x, y any
	if json.Unmarshal(a, &x) != nil || json.Unmarshal(b, &y) != nil {
		return false
	}
	xa, _ := json.Marshal(x) // object keys are sorted by encoding/json: equal values give equal bytes
	ya, _ := json.Marshal(y)
	return bytes.Equal(xa, ya)
}

// readReceipt is frostline_record._receipt: the receipt of this take's own recorder, or an ownership refusal.
func readReceipt(root *os.Root, dir string) (*receipt, error) {
	data, err := recordFile(root, "recorder-identity.json", true)
	if err != nil {
		return nil, err
	}
	var r receipt
	if json.Unmarshal(data, &r) != nil {
		return nil, &ports.OwnershipError{Message: "invalid recording receipt schema"}
	}
	st, err := root.Lstat(".")
	if err != nil || st == nil {
		return nil, &ports.OwnershipError{Message: "invalid recording receipt schema"}
	}
	info, ok := st.Sys().(*syscall.Stat_t)
	if !ok {
		return nil, &ports.OwnershipError{Message: "invalid recording receipt schema"}
	}
	sess, serr2 := recordFile(root, "session.json", false)
	if serr2 != nil {
		return nil, &ports.OwnershipError{Message: "recording receipt binding mismatch or incomplete session identity"}
	}
	run, session, jerr := sessionNames(r.Session)
	if jerr != nil || r.Version != 1 || r.Output != filepath.Clean(dir) || r.Directory != [2]uint64{uint64(info.Dev), info.Ino} || //nolint:gosec // dev and inode numbers
		r.Owner != os.Geteuid() || !sameJSON(r.Session, sess) || run == "" || session == "" || r.PID <= 0 {
		return nil, &ports.OwnershipError{Message: "recording receipt binding mismatch or incomplete session identity"}
	}
	return &r, nil
}

// Complete implements ports.RecordFolders: frostline_record._completed (a pre-encode summary is partial; the final commit marker
// holds the sha256 of summary.json and of the recorder's receipt).
func (Recordings) Complete(dir string) bool {
	root, err := os.OpenRoot(dir)
	if err != nil {
		return false
	}
	defer func() { _ = root.Close() }()
	return completed(root)
}

// Kept implements ports.RecordFolders. A take that has nothing is deleted, so only what is certainly not there counts as nothing: a
// folder or a file that cannot be read is kept.
func (Recordings) Kept(dir string) bool {
	unread := func(err error) bool { return err != nil && !errors.Is(err, os.ErrNotExist) }
	root, err := os.OpenRoot(dir)
	if err != nil {
		return unread(err)
	}
	defer func() { _ = root.Close() }()
	if frames, framesErr := countFrames(root); frames > 0 || unread(framesErr) {
		return true
	}
	for name, least := range map[string]int64{"frames.raw": 1, "video.mp4": videoLeast, "video.unfinished.mp4": videoLeast} {
		if st, statErr := root.Lstat(name); unread(statErr) || statErr == nil && st.Size() >= least {
			return true
		}
	}
	return false
}

// videoLeast is the size under which a video file has no picture yet.
const videoLeast = 1024

// countFrames is how many frames a take's folder holds, with why it could not be told.
func countFrames(root *os.Root) (frames int, err error) {
	f, err := root.Open("frames")
	if err != nil {
		return 0, fmt.Errorf("open a recording's frames: %w", err)
	}
	defer func() { _ = f.Close() }()
	names, err := f.Readdirnames(-1)
	for _, name := range names {
		if strings.HasSuffix(name, ".png") {
			frames++
		}
	}
	if err != nil {
		return frames, fmt.Errorf("list a recording's frames: %w", err)
	}
	return frames, nil
}

func completed(root *os.Root) bool {
	data, err := recordFile(root, "recording-complete.json", false)
	if err != nil {
		return false
	}
	var marker map[string]string
	if json.Unmarshal(data, &marker) != nil {
		return false
	}
	for _, name := range []string{"summary.json", "recorder-identity.json"} {
		body, readErr := recordFile(root, name, false)
		sum := sha256.Sum256(body)
		if readErr != nil || marker[name] != hex.EncodeToString(sum[:]) {
			return false
		}
	}
	return true
}

// ended is the summary of a take that has already ended, else nil.
func ended(root *os.Root) map[string]any {
	if !completed(root) {
		return nil
	}
	data, err := recordFile(root, "summary.json", false)
	if err != nil {
		return nil
	}
	summary, err := decodeObject(data)
	if err != nil {
		return nil
	}
	return summary
}

func recordHas(root *os.Root, name string) bool {
	_, err := root.Lstat(name)
	return err == nil
}

// starting: the recorder was spawned (DIR/recorder.json is its log) and has not yet published its identity: a stop that lands in
// that window waits for it, it ends at its first loop on DIR/stop.
func starting(root *os.Root) bool {
	if recordHas(root, "recorder-identity.json") {
		return false
	}
	st, err := root.Lstat("recorder.json")
	return err == nil && st != nil && time.Since(st.ModTime()) < recordStartWait
}

// startingUntil is when the take stops being "starting" (its recorder has published no identity and was spawned less than
// recordStartWait ago), if it is starting now.
func startingUntil(root *os.Root) (time.Time, bool) {
	if !starting(root) {
		return time.Time{}, false
	}
	st, err := root.Lstat("recorder.json")
	if err != nil || st == nil {
		return time.Time{}, false
	}
	return st.ModTime().Add(recordStartWait), true
}

func earlier(a, b time.Time) time.Time {
	if b.Before(a) {
		return b
	}
	return a
}

// lastState is what the take's live.json said, for a message.
func lastState(root *os.Root) string {
	data, err := recordFile(root, "live.json", false)
	if err != nil {
		return ""
	}
	live, err := decodeObject(data)
	if err != nil {
		return ""
	}
	show := func(k string) string {
		if v, ok := live[k]; ok && v != nil {
			return fmt.Sprint(v)
		}
		return "None"
	}
	return fmt.Sprintf(" (the recorder said %s, %s frames written, %s host s)", show("state"), show("frames_written"), show("host_s"))
}

// Stop implements ports.RecordFolders: frostline_record.stop. Uncertain ownership never signals.
func (r Recordings) Stop(ctx context.Context, dir string, wait time.Duration) (ports.StopAnswer, bool, error) {
	summary, already, err := r.stop(ctx, dir, wait)
	return toDoc(summary), already, err
}

// toDoc is a decoded JSON object as the raw members the ports carry (numbers as the recorder wrote them).
func toDoc(doc map[string]any) ports.StopAnswer {
	out := make(ports.StopAnswer, len(doc))
	for k, v := range doc {
		if raw, err := json.Marshal(v); err == nil {
			out[k] = raw
		}
	}
	return out
}

// writeStop makes the stop marker the recorder polls for: a new regular file, never through a link and never waiting on a pipe.
func writeStop(root *os.Root) error {
	f, err := root.OpenFile("stop", os.O_WRONLY|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0o600)
	if err != nil {
		return err //nolint:wrapcheck // the caller only tests that it failed
	}
	defer func() { _ = f.Close() }()
	if st, statErr := f.Stat(); statErr != nil || !st.Mode().IsRegular() {
		return errors.New("the stop marker is not a regular file")
	}
	return nil
}

func (Recordings) stop(ctx context.Context, dir string, wait time.Duration) (map[string]any, bool, error) {
	dir = filepath.Clean(dir)
	root, err := os.OpenRoot(dir)
	if err != nil {
		return nil, false, &ports.OwnershipError{Message: "take has no recording folder; retained at " + dir}
	}
	defer func() { _ = root.Close() }()
	if recordHas(root, "summary.json") && !recordHas(root, "recorder-identity.json") && !starting(root) {
		return nil, false, &ports.OwnershipError{Message: "take has no recorder-identity.json; retained at " + dir}
	}
	wasDone := ended(root)
	if werr := writeStop(root); werr != nil {
		if wasDone == nil {
			return nil, false, &ports.OwnershipError{Message: werr.Error()}
		}
		wasDone["already_ended"] = true
		return wasDone, true, nil
	}
	wake, err := newTakeWake(root)
	if err != nil {
		return nil, false, err
	}
	defer wake.close()
	end := time.Now().Add(wait)
	var goneAt time.Time
	for {
		if cerr := ctx.Err(); cerr != nil {
			return nil, false, fmt.Errorf("stop: %w", cerr)
		}
		r, rerr := readReceipt(root, dir)
		if rerr != nil {
			r = nil
		}
		alive := false
		if raw, perr := recordFile(root, "recorder.pid", false); perr == nil {
			if pid, convErr := strconv.Atoi(strings.TrimSpace(string(raw))); convErr == nil {
				alive = pidRuns(pid)
				if r == nil {
					wake.watchPID(pid) // no receipt yet: the pid file's is the best there is
				}
			} else {
				alive = starting(root)
			}
		} else {
			alive = starting(root)
		}
		if r != nil {
			alive = r.runs() // a zombie does not: it has finished every write
			wake.watchPID(r.PID)
		}
		hasSummary := recordHas(root, "summary.json")
		switch {
		case hasSummary && !alive && completed(root):
			data, readErr := recordFile(root, "summary.json", false)
			summary, decodeErr := decodeObject(data)
			if readErr != nil || decodeErr != nil {
				return nil, false, &ports.OwnershipError{Message: "the take's summary could not be read"}
			}
			if wasDone != nil {
				summary["already_ended"] = true
			}
			return summary, wasDone != nil, nil
		case !alive && !hasSummary:
			// the recorder is gone and wrote no summary (killed, or it died with its device): answer with what is on disk
			// instead of waiting out the stop and failing without a reason
			if goneAt.IsZero() {
				goneAt = time.Now()
			}
			if time.Since(goneAt) >= recordGoneWait {
				return recovered(ctx, root, dir), false, nil
			}
		default:
			goneAt = time.Time{}
		}
		if !time.Now().Before(end) {
			break
		}
		// Woken by a change in the take or the recorder's exit; the deadlines are the stop's own, the gone window's end and the
		// end of the start window (a recorder that has not published its identity is "starting" only for recordStartWait).
		next := end
		if !goneAt.IsZero() {
			next = earlier(next, goneAt.Add(recordGoneWait))
		}
		if until, ok := startingUntil(root); ok {
			next = earlier(next, until)
		}
		if werr := wake.awaitChange(ctx, next); werr != nil {
			return nil, false, werr
		}
	}
	waited := strconv.FormatFloat(wait.Seconds(), 'g', -1, 64)
	r, err := readReceipt(root, dir)
	if err == nil {
		err = terminate(r)
	}
	if err != nil {
		return nil, false, &ports.OwnershipError{Message: fmt.Sprintf("stop timed out after %s s%s; signal refused; retain recording at %s (%v)",
			waited, lastState(root), dir, err)}
	}
	return nil, false, &ports.OwnershipError{Message: fmt.Sprintf("stop timed out after %s s%s; SIGTERM sent through verified pidfd; retain recording at %s and retry after exit",
		waited, lastState(root), dir)}
}

// terminate is frostline_record._owned_pidfd and the signal: the pid is pinned before its identity is read, so once that is
// proved no later occupant of the number can be signalled.
func terminate(r *receipt) error {
	fd, err := unix.PidfdOpen(r.PID, 0)
	if err != nil {
		return fmt.Errorf("pin recorder: %w", err)
	}
	defer func() { _ = unix.Close(fd) }()
	if !r.runs() {
		return errors.New("recorder process identity changed")
	}
	for _, uid := range r.UIDs { // what runs() proved
		if uid != r.Owner {
			return errors.New("recorder process identity changed")
		}
	}
	poll := []unix.PollFd{{Fd: int32(fd), Events: unix.POLLIN}} //nolint:gosec // a descriptor
	if n, pollErr := unix.Poll(poll, 0); pollErr == nil && n > 0 {
		return errors.New("recorder exited")
	}
	if err := unix.PidfdSendSignal(fd, unix.SIGTERM, nil, 0); err != nil {
		return fmt.Errorf("signal recorder: %w", err)
	}
	return nil
}

// recovered is frostline_record.recovered_summary: what a take whose recorder died without a summary still holds.
func recovered(ctx context.Context, root *os.Root, dir string) map[string]any {
	frames, _ := countFrames(root)
	summary := map[string]any{"frames": frames, "kept": frames, "ended_by": "recorder-gone", "recovered": true}
	if frames > 0 {
		summary["note"] = fmt.Sprintf("the recorder process ended without writing its summary (killed, or it died with its device); %d frames are on disk in %s/frames and no video was encoded", frames, dir)
	} else {
		summary["note"] = "the recorder process ended without writing its summary and left no frames: nothing was captured (a native take keeps its frames in the device scratch folder until the take ends, so they are gone)"
	}
	if st, err := root.Lstat("frames.raw"); err == nil && st.Size() > 0 {
		summary["raw_bytes"] = st.Size()
	}
	if video := findVideo(ctx, root, dir); video != nil {
		summary["video"] = video.path
		summary["video_bytes"] = video.size
		if video.frames >= 0 {
			summary["video_frames"] = video.frames
		}
		held := "some"
		if video.frames >= 0 {
			held = strconv.Itoa(video.frames)
		}
		extra := ""
		if frames > 0 {
			extra = fmt.Sprintf("; %d PNG frames are also in %s/frames", frames, dir)
		}
		summary["note"] = fmt.Sprintf("the recorder process ended without writing its summary (killed, or it died with its device); the video it had encoded holds %s frames: %s (%d bytes)%s",
			held, video.path, video.size, extra)
		if video.frames > frames {
			summary["frames"], summary["kept"] = video.frames, video.frames
		}
		summary["video_recovered"] = true
	}
	if data, err := recordFile(root, "live.json", false); err == nil {
		if live, decodeErr := decodeObject(data); decodeErr == nil {
			summary["last_state"] = live
		}
	}
	return summary
}

type video struct {
	path   string
	size   int64
	frames int // -1 when ffprobe is not there or could not count
}

// findVideo is the video a take already holds.
func findVideo(ctx context.Context, root *os.Root, dir string) *video {
	for _, name := range []string{"video.mp4", "video.unfinished.mp4"} { // finished, or the live encoder's own
		file, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
		if err != nil {
			continue
		}
		st, statErr := file.Stat()
		if statErr != nil || !st.Mode().IsRegular() || st.Size() < videoLeast {
			_ = file.Close()
			continue
		}
		out := &video{path: filepath.Join(dir, name), size: st.Size(), frames: -1}
		probe, lookErr := exec.LookPath("ffprobe")
		if lookErr != nil {
			_ = file.Close()
			return out
		}
		// the probe reads the file this call opened (fd 3 of the child), never a path a link could redirect
		probeCtx, cancel := context.WithTimeout(ctx, recordVideoWait)
		cmd := exec.CommandContext(probeCtx, probe, "-v", "error", "-select_streams", "v:0", "-count_packets", //nolint:gosec // the kit's own host tool, a file of the take's private folder
			"-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", "/proc/self/fd/3")
		cmd.ExtraFiles = []*os.File{file}
		text, runErr := cmd.Output()
		cancel()
		_ = file.Close()
		if runErr == nil {
			first, _, _ := strings.Cut(strings.TrimSpace(string(text)), ",")
			if n, convErr := strconv.Atoi(first); convErr == nil {
				out.frames = n
			}
		}
		return out
	}
	return nil
}

// endedTakeKeep is how long a take whose session ended is kept for its owner to collect (frostline record --stop DIR).
const endedTakeKeep = 24 * time.Hour

// EndedTakeKept says a take whose own session is over (and none replaced it) is still kept: its output folder was written to within
// the day. A take whose folder cannot be read is not kept.
func EndedTakeKept(take *os.Root) bool {
	output, err := take.Lstat("output")
	return err == nil && output != nil && time.Since(output.ModTime()) <= endedTakeKeep
}
