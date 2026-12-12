// Package labstop is `frostline-core stop`: the lab route's stop of a lab tree's own launch (lv.Down.TreeStop), run once by the
// tree's own prebuilt core as the developer (stack/tools/lab_down.sh). The session record is the account core's, reached through
// its socket as every other process of the tree reaches it (frostline_sessions); this process never opens the core's store.
package labstop

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/domain/principal"
	lv "frostline/service/verbs/lifecycle"
)

// maxTimeout is a day: a larger number of seconds would overflow the stop's deadline (a time.Duration), which wraps or saturates
// by CPU, so it is refused with the NaN, infinite, zero and negative ones.
const maxTimeout = 86400

// Usage is the entry's words.
const Usage = "usage: frostline-core stop --state DIR --runs DIR [--session SID] [--timeout S]"

// callLimit bounds one store call: the core answers a record read or merge at once.
const callLimit = 30 * time.Second

// Wire is the core's wiring of a Down on a tree's state (hostfacts.Stopper with no kit custody): STATE is the tree's state
// folder, RUNS its run folder, SESSIONS the account core's records and STOPPED its copy of a run's record.
type Wire func(state, runs string, sessions lv.DownSessions, stopped func(ctx context.Context, sid string) ([]byte, bool, error)) *lv.Down

// Main runs the entry with ARGS (after `stop`) and prints its answer, one JSON object, on OUT: 0 when it stopped or there was
// nothing to stop, 1 when the stop failed, 2 for words it does not take.
func Main(ctx context.Context, args []string, out io.Writer, build Wire) int {
	began := time.Now()
	fs := flag.NewFlagSet("frostline-core stop", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	state := fs.String("state", "", "the tree's state folder")
	runs := fs.String("runs", "", "the tree's run folder")
	session := fs.String("session", "", "stop only while the device runs this session")
	timeout := fs.Float64("timeout", 240, "seconds the supervisor gets to end")
	if err := fs.Parse(args); err != nil || fs.NArg() != 0 || !filepath.IsAbs(*state) || !filepath.IsAbs(*runs) ||
		!(*timeout > 0) || *timeout > maxTimeout {
		_, _ = fmt.Fprintln(out, `{"ok":false,"error":"usage","message":`+quote(Usage)+`}`)
		return 2
	}
	store := Sessions{Client: local.Client{Socket: local.CoreSocketPath()}}
	down := build(filepath.Clean(*state), filepath.Clean(*runs), store, store.RunSession)
	down.Judge = lv.TreeJudge
	caller := principal.Principal{PID: int32(os.Getpid()), UID: uint32(os.Getuid())} //nolint:gosec // a pid and a uid fit
	res, ok := down.TreeStop(ctx, caller, filepath.Clean(*runs), *session, *timeout)
	if res == nil {
		res = map[string]json.RawMessage{}
	}
	res["cmd"], res["seconds"] = json.RawMessage(`"lab-down"`), json.RawMessage(strconv.FormatFloat(math.Round(time.Since(began).Seconds()*10)/10, 'f', -1, 64))
	body, err := json.Marshal(res)
	if err != nil {
		body, ok = []byte(`{"ok":false,"error":"internal","cmd":"lab-down","message":`+quote(err.Error())+`}`), false
	}
	_, _ = fmt.Fprintln(out, string(body))
	if ok {
		return 0
	}
	return 1
}

func quote(s string) string {
	b, _ := json.Marshal(s) //nolint:errchkjson // a string always encodes
	return string(b)
}

// Sessions is lv.DownSessions over the account core's `_session` verb (frostline_sessions: get, merge, run-get).
// It sends no origin and no agent session: the lab scripts run outside ssh, serve, Code Mode and MCP, where frostline_sessions
// sends none either.
type Sessions struct{ Client local.Client }

// errStore is a store call the core did not answer.
var errStore = errors.New("the session store (frostline-core)")

func (s Sessions) call(ctx context.Context, args map[string]string) (map[string]json.RawMessage, error) {
	body, err := json.Marshal(args)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, callLimit)
	defer cancel()
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_session", Args: body, Reply: wire.ReplyTyped,
		Output: wire.OutputJSON, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}}
	var stderr strings.Builder
	exit, err := s.Client.Call(ctx, call, nil, local.Streams{Stdin: strings.NewReader(""), Stdout: io.Discard, Stderr: &stderr}, nil, nil)
	if err != nil {
		return nil, fmt.Errorf("%w did not answer %s: %w", errStore, args["action"], err)
	}
	if exit.Error != nil || exit.Code != 0 {
		why := strings.TrimSpace(stderr.String())
		if exit.Error != nil {
			why = exit.Error.Message
		}
		return nil, fmt.Errorf("%w refused %s: %s", errStore, args["action"], why)
	}
	var got map[string]json.RawMessage
	if err := json.Unmarshal(exit.Result, &got); err != nil {
		return nil, fmt.Errorf("%w: %s answered no object: %w", errStore, args["action"], err)
	}
	return got, nil
}

// doc is a call's "doc": the record, or found false for null.
func (s Sessions) doc(ctx context.Context, action, key string) ([]byte, bool, error) {
	got, err := s.call(ctx, map[string]string{"action": action, "device": key})
	if err != nil {
		return nil, false, err
	}
	raw := got["doc"]
	if len(raw) == 0 || string(raw) == "null" {
		return nil, false, nil
	}
	return raw, true, nil
}

// Get is the stored record of a device ("@solo" for the solo session).
func (s Sessions) Get(ctx context.Context, key string) ([]byte, bool, error) {
	return s.doc(ctx, "get", key)
}

// RunSession is the store's copy of a session's record under its run (ports.RunSession).
func (s Sessions) RunSession(ctx context.Context, sid string) ([]byte, bool, error) {
	return s.doc(ctx, "run-get", sid)
}

// Merge is a compare-and-set merge of FIELDS of the record at key, as `_session merge` writes it.
func (s Sessions) Merge(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage) (bool, error) {
	names, err := json.Marshal(fields)
	if err != nil {
		return false, err
	}
	args := map[string]string{"action": "merge", "device": key, "doc": string(doc), "fields": string(names)}
	if expect != nil {
		want, merr := json.Marshal(expect)
		if merr != nil {
			return false, merr
		}
		args["expect"] = string(want)
	}
	got, err := s.call(ctx, args)
	if err != nil {
		return false, err
	}
	var wrote bool
	_ = json.Unmarshal(got["wrote"], &wrote)
	return wrote, nil
}

// Changed is never closed: this process sees no write of the core's, so a wait on a record reads it again on its own timer.
func (Sessions) Changed(string) <-chan struct{} { return nil }
