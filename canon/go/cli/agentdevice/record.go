package agentdevice

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"frostline/cli/selfcall"
)

// A recording is frostline record --background --video, run as the front's own command: it writes into a folder of the caller, which a
// call of the adapter cannot carry. The folder is the adapter's own, and the client gets the film as it gets a screenshot. No path of a
// request is used.
const (
	takeFrames   = 1800 // of one take: what it may write is held in the account's share of the box from its start
	takeRate     = 15   // frames a second, unless --fps says so
	takeRateMost = 60
	takeWait     = 90 * time.Second // for the command that begins or ends one; the client waits about as long
	takeEndWait  = 10 * time.Second // when the launch itself ends
	filmName     = "recording.mp4"
)

// Front runs one frostline command on the launch's device and returns its exit code and JSON answer.
type Front func(ctx context.Context, limit time.Duration, args ...string) (int, []byte)

// OwnFront is the Front of a launch: this executable, on the launch's context and device.
func OwnFront(executable, contextName, device string) Front {
	if executable == "" {
		executable, _ = os.Executable()
	}
	return func(ctx context.Context, limit time.Duration, args ...string) (int, []byte) {
		return selfcall.Run(ctx, &selfcall.Call{Progress: io.Discard, Executable: executable, Context: contextName, Device: device, Args: args, Timeout: limit})
	}
}

// take is a recording that runs: one at a time, whichever session began it.
type take struct {
	folder  string // the adapter's own, mode 0700
	seconds int
	touches bool
}

func (t *take) out() string { return filepath.Join(t.folder, "take") }

// ownCommand runs a command of the front; a failure is the command's own message, as with call.
func (a *Adapter) ownCommand(ctx context.Context, limit time.Duration, args ...string) ([]byte, error) {
	code, out := a.front(ctx, limit, args...)
	if code != 0 {
		f := failureOf(Reply{JSON: out, Code: code})
		return nil, &rpcError{Code: codeFailed, Message: f.Message, Hint: f.hint()}
	}
	return out, nil
}

func cmdRecord(ctx context.Context, a *Adapter, _ *session, p *commandParams) (any, error) {
	action := ""
	if len(p.Positionals) > 0 {
		action = strings.ToLower(p.Positionals[0])
	}
	switch {
	case a.front == nil:
		return nil, unsupported("record")
	case action == "start" && len(p.Positionals) <= 2:
		return a.startTake(ctx, p)
	case action == "stop" && len(p.Positionals) <= 2:
		return a.stopTake(ctx)
	}
	return nil, invalid("record takes start or stop, and a path", "invalid_args")
}

func (a *Adapter) startTake(ctx context.Context, p *commandParams) (any, error) {
	if a.take != nil {
		return nil, invalid("a recording runs already: record stop ends it", "recording_active")
	}
	rate := takeRate
	if fps, given, ok := flagNumber(p, "fps"); given {
		if !ok || fps < 1 || fps > takeRateMost || fps != float64(int(fps)) {
			return nil, invalid("--fps takes 1 to 60", "invalid_args")
		}
		rate = int(fps)
	}
	folder, err := os.MkdirTemp("", "frostline-agent-device-")
	if err != nil {
		return nil, &rpcError{Code: codeFailed, Message: "no folder for the recording could be made"}
	}
	t := &take{folder: folder, seconds: takeFrames / rate, touches: !flagBool(p, "hideTouches")}
	args := []string{"record", t.out(), "--background", "--video", "--seconds", strconv.Itoa(t.seconds), "--fps", strconv.Itoa(rate)}
	if t.touches {
		args = append(args, "--touches")
	}
	if a.owner != "" {
		args = append(args, "--owner", a.owner)
	}
	if _, err = a.ownCommand(ctx, takeWait, args...); err != nil {
		_ = os.RemoveAll(folder)
		return nil, err
	}
	a.take = t
	return map[string]any{"recording": "started", "outPath": filmName, "showTouches": t.touches,
		"warning": "it ends by itself after " + strconv.Itoa(t.seconds) + " s; record stop gives what there is"}, nil
}

func (a *Adapter) stopTake(ctx context.Context) (any, error) {
	t := a.take
	if t == nil {
		return nil, invalid("no recording runs", "no_recording")
	}
	out, err := a.ownCommand(ctx, takeWait, "record", "--stop", t.out())
	if err != nil {
		return nil, err // the take stays, so that stop can be asked again
	}
	a.take = nil
	defer func() { _ = os.RemoveAll(t.folder) }()
	var got struct {
		Seconds float64 `json:"seconds"`
	}
	_ = json.Unmarshal(out, &got)
	film, err := readFilm(filepath.Join(t.out(), "video.mp4"))
	if err != nil {
		return nil, err
	}
	id, ok := a.artifacts.put(film)
	if !ok {
		return nil, &rpcError{Code: codeFailed, Message: "the film is larger than 8 MiB", Hint: "record a shorter part, or with a lower --fps"}
	}
	return map[string]any{"recording": "stopped", "outPath": filmName, "durationMs": int(got.Seconds * 1000), "showTouches": t.touches,
		"artifacts": []any{map[string]any{"field": "outPath", "artifactId": id, "fileName": filmName, "artifactType": "recording"}}}, nil
}

// selfOwner names this process to a recorder, which ends with it: PID:START, where START is field 22 of /proc/PID/stat.
func selfOwner() string {
	raw, err := os.ReadFile("/proc/self/stat")
	if err != nil {
		return ""
	}
	fields := strings.Fields(string(raw[bytes.LastIndexByte(raw, ')')+1:])) // from field 3 on
	if len(fields) < 20 {
		return ""
	}
	return strconv.Itoa(os.Getpid()) + ":" + fields[19]
}

// readFilm reads the film, one byte past what can be handed over at most.
func readFilm(path string) ([]byte, error) {
	file, err := os.Open(path) // #nosec G304 -- in the adapter's own folder
	if errors.Is(err, os.ErrNotExist) {
		return nil, &rpcError{Code: codeFailed, Message: "the recording has no film: this machine has no ffmpeg that could make one"}
	}
	if err == nil {
		defer func() { _ = file.Close() }()
		var film bytes.Buffer
		if _, err = io.Copy(&film, io.LimitReader(file, maxArtifact+1)); err == nil {
			return film.Bytes(), nil
		}
	}
	return nil, &rpcError{Code: codeFailed, Message: "the film could not be read"}
}

// endTake ends a recording that nobody stopped, when the launch ends; its film goes with it.
func (a *Adapter) endTake(ctx context.Context) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.take == nil {
		return
	}
	_, _ = a.front(ctx, takeEndWait, "record", "--stop", a.take.out())
	_ = os.RemoveAll(a.take.folder)
	a.take = nil
}
