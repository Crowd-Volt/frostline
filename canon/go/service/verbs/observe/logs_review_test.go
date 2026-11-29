package observeverbs

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/domain/model"
	"frostline/ports"
)

// reviewWorld is a box with one ready session on run r-live, and the files a test adds.
func reviewWorld(files map[string]string) *oracleWorld {
	w := &oracleWorld{State: "/s", Now: 1_700_000_000, Boot: "boot", Sessions: map[string]json.RawMessage{}, Stored: map[string]json.RawMessage{},
		Owners: map[string]string{}}
	w.World = map[string]struct {
		Data  string  `json:"data"`
		Dir   bool    `json:"dir"`
		Mtime float64 `json:"mtime"`
		Dev   uint64  `json:"dev"`
		Ino   uint64  `json:"ino"`
	}{}
	for rel, text := range files {
		e := w.World[rel]
		if text == "/" {
			e.Dir = true
		} else {
			e.Data, e.Dev, e.Ino = base64.StdEncoding.EncodeToString([]byte(text)), 1, uint64(len(w.World)+1) //nolint:gosec // a small count
		}
		w.World[rel] = e
	}
	live, _ := json.Marshal(map[string]any{"id": "s1", "device": "solo", "state": "ready", "run": "/s/runs/r-live", "frames": "/s/frames-live",
		"app_run": "/s/launch-live", "boot_id": "boot", "supervisor_pid": 7, "t_up": w.Now - 100})
	w.Sessions["ready"], w.Stored[ports.SoloSession] = live, live
	return w
}

// openedHost records every folder a read listed or opened a log in.
type openedHost struct {
	*worldHost
	folders []string
}

func (h *openedHost) Open(ctx context.Context, dir model.GuestPath, name string) (ports.LogFile, error) {
	h.folders = append(h.folders, dir.UnsafeGuestPath())
	return h.worldHost.Open(ctx, dir, name)
}

func (h *openedHost) Entries(ctx context.Context, dir model.GuestPath) ([]ports.LogEntry, error) {
	h.folders = append(h.folders, dir.UnsafeGuestPath())
	return h.worldHost.Entries(ctx, dir)
}

// B3: the session store alone says which folders a run's logs are in. The run's own session.json is no record of anything: a run
// the store does not know is refused in words, and only its own run folder is read.
func TestReviewOnlyTheSessionStoreChoosesARunsFolders(t *testing.T) {
	t.Parallel()
	mirror := `{"id":"r-old","run":"/s/runs/r-old","state":"ready","device":"solo","app_run":"/s/launch-other","frames":"/s/frames-other"}`
	w := reviewWorld(map[string]string{
		"runs": "/", "runs/r-old": "/", "runs/r-old/session.json": mirror, "runs/r-old/run-sh.log": "launcher line\n",
		"runs/r-old/frames-logs": "/", "runs/r-old/frames-logs/lsd.stderr": "own service line\n", "runs/r-live": "/",
		"launch-other": "/", "launch-other/stderr.log": "other app stderr\n", "launch-other/stdout.log": "other app stdout\n",
		"launch-other/tccd.stderr": "other helper\n", "frames-other": "/", "frames-other/notifyd.stderr": "other frames\n",
	})
	ask := func(args string) (map[string]json.RawMessage, string) {
		host := &openedHost{worldHost: &worldHost{w: w, alive: true, session: "ready"}}
		_, got := servedLogs(t, host, w, args)
		for _, folder := range host.folders {
			if folder != "/s/runs/r-old" && folder != "/s/runs/r-old/frames-logs" {
				t.Errorf("%s read %s", args, folder)
			}
		}
		whole, _ := json.Marshal(got)
		if strings.Contains(string(whole), "other ") {
			t.Errorf("%s served another folder's log: %s", args, whole)
		}
		var message string
		_ = json.Unmarshal(got["message"], &message)
		return got, message
	}
	for _, args := range []string{`{"run":"r-old"}`, `{"run":"r-old","native":true}`, `{"run":"r-old","app_stdout":true}`} {
		got, message := ask(args)
		if string(got["ok"]) != "false" || message != "run r-old has no session record, so its app log cannot be located" ||
			string(got["have"]) != `["launcher"]` {
			t.Errorf("%s answered %s %v", args, message, got)
		}
	}
	got, _ := ask(`{"run":"r-old","launcher":true}`)
	if string(got["ok"]) != "true" || string(got["lines"]) != `["launcher line"]` {
		t.Errorf("the launcher log: %v", got)
	}
	got, _ = ask(`{"run":"r-old","service":"list"}`)
	if string(got["services"]) != `["lsd"]` {
		t.Errorf("services: %v", got)
	}
	if got, _ = ask(`{"run":"r-old","service":"tccd"}`); string(got["ok"]) != "false" {
		t.Errorf("a service of a folder only the copy names: %v", got)
	}
}

// B2: the broker's window (Code Mode), a secret across the 2000-character cut of a console message.
func TestReviewTheBrokerScrubsBeforeItCuts(t *testing.T) {
	t.Parallel()
	const secret = "Zq9SECRETx7Kp2Lm4Nw" //nolint:gosec // a fake
	for name, c := range map[string]struct{ before, secret string }{
		"64 hex": {" ", strings.Repeat("a3f1", 16)}, "bearer": {" Bearer ", secret}, "token=": {" token=", secret},
		"ghp": {" ", "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"}, "signature=": {" signature=", secret},
	} {
		for inside := 1; inside < len(c.before)+len(c.secret); inside += 4 {
			message := strings.Repeat("ab ", 700)[:2000-inside] + c.before + c.secret
			row, _ := json.Marshal(map[string]any{"level": 1, "kind": "rctlog", "message": message})
			w := reviewWorld(map[string]string{"frames-live/frostline-js-console.log": string(row) + "\n"})
			_, got := servedLogs(t, &worldHost{w: w, alive: true, session: "ready"}, w, `{"tail":3,"broker_window":""}`)
			var lines []map[string]string
			if err := json.Unmarshal(got["lines"], &lines); err != nil || len(lines) != 1 {
				t.Fatalf("%s: %v %v", name, got, err)
			}
			body := strings.TrimPrefix(c.secret, "ghp_")
			if strings.Contains(lines[0]["message"], body[:4]) {
				t.Fatalf("%s: the broker shows the start of the secret: %q", name, lines[0]["message"][1950:])
			}
		}
	}
}

// B1 in Code Mode: a window that starts inside a key block returns none of it, the short last line included.
func TestReviewTheBrokerWindowHidesAKeyItStartsInside(t *testing.T) {
	t.Parallel()
	body := "q1W2e3R4t5Y6u7I8o9P0aSdFgHjKlZxCvBnM1234567890abcdefABCDEFGHIJKL\n"
	log := "-----BEGIN RSA PRIVATE KEY-----\n" + strings.Repeat(body, brokerWindow/len(body)+4) + "Q0FBQUE9\n"
	w := reviewWorld(map[string]string{"launch-live/stderr.log": log})
	for _, args := range []string{`{"native":true,"tail":100,"broker_window":""}`, `{"native":true,"tail":100,"broker_window":"","grep":"Q0FB"}`} {
		_, got := servedLogs(t, &worldHost{w: w, alive: true, session: "ready"}, w, args)
		var lines []string
		if err := json.Unmarshal(got["lines"], &lines); err != nil {
			t.Fatalf("%v %v", got, err)
		}
		lines = slices.DeleteFunc(lines, func(l string) bool { return l == "<redacted>" })
		if len(lines) != 0 {
			t.Errorf("%s returned %d lines, the last %q", args, len(lines), lines[len(lines)-1])
		}
	}
}
