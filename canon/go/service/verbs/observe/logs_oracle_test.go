package observeverbs

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/logs"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/domain/redact/redacttest"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// testdata/logs_oracle.json is what Python's `frostline logs` answered over one world of logs, sessions and runs
// (testdata/logs_oracle_gen.py).
//
//go:embed testdata/logs_oracle.json
var logsOracle []byte

type oracleWorld struct {
	// Launches is what the store recorded of each run's launch.
	Launches map[string]ports.RunLaunch `json:"-"`
	World    map[string]struct {
		Data  string  `json:"data"`
		Dir   bool    `json:"dir"`
		Mtime float64 `json:"mtime"`
		Dev   uint64  `json:"dev"`
		Ino   uint64  `json:"ino"`
	} `json:"world"`
	Sessions map[string]json.RawMessage `json:"sessions"`
	Stored   map[string]json.RawMessage `json:"stored"`
	Owners   map[string]string          `json:"owners"`
	State    string                     `json:"state"`
	Boot     string                     `json:"boot"`
	Secrets  []string                   `json:"secrets"`
	Cases    []oracleCase               `json:"cases"`
	Now      float64                    `json:"now"`
}

type oracleCase struct {
	Want struct {
		Out     map[string]json.RawMessage `json:"out"`
		Extra   map[string]json.RawMessage `json:"extra"`
		Kind    string                     `json:"kind"`
		Message string                     `json:"message"`
		OK      bool                       `json:"ok"`
	} `json:"want"`
	Session   string          `json:"session"`
	Device    string          `json:"device"`
	Args      json.RawMessage `json:"args"`
	Team      []any           `json:"team"`
	OwnerOnly bool            `json:"owner_only"`
}

// memLog is a log held in memory.
type memLog struct {
	data        []byte
	device, ino uint64
}

func (m *memLog) ReadAt(p []byte, off int64) (int, error) {
	if off >= int64(len(m.data)) {
		return 0, io.EOF
	}
	n := copy(p, m.data[off:])
	if n < len(p) {
		return n, io.EOF
	}
	return n, nil
}
func (m *memLog) Size() int64                      { return int64(len(m.data)) }
func (m *memLog) Close() error                     { return nil }
func (m *memLog) Identity() (device, inode uint64) { return m.device, m.ino }

// worldHost is the oracle world as a ports.LogHost.
type worldHost struct {
	w       *oracleWorld
	session string // the stored record of the device the case reads: "" none
	alive   bool
}

func (h *worldHost) rel(dir model.GuestPath, name string) string {
	return strings.TrimPrefix(path.Join(dir.UnsafeGuestPath(), name), h.w.State+"/")
}

func (h *worldHost) Session(context.Context, string) ([]byte, error) {
	if h.session == "" {
		return nil, os.ErrNotExist
	}
	return h.w.Sessions[h.session], nil
}

func (h *worldHost) RunDoc(context.Context, string, ports.RunDocKind) ([]byte, bool, error) {
	return nil, false, nil
}

func (h *worldHost) Sessions(context.Context) (map[string][]byte, error) {
	out := map[string][]byte{}
	for key, doc := range h.w.Stored {
		out[key] = doc
	}
	if h.session != "" {
		out[ports.SoloSession] = h.w.Sessions[h.session]
	} else {
		delete(out, ports.SoloSession)
	}
	return out, nil
}

func (h *worldHost) RunOwner(_ context.Context, run string) (string, error) {
	return h.w.Owners[run], nil
}

func (h *worldHost) RunLaunch(_ context.Context, run string) (ports.RunLaunch, bool, error) {
	kept, found := h.w.Launches[run]
	return kept, found, nil
}

func (h *worldHost) Runs(context.Context) ([]ports.LogRun, error) {
	var out []ports.LogRun
	for rel, e := range h.w.World {
		if name, ok := strings.CutPrefix(rel, "runs/"); ok && e.Dir && !strings.Contains(name, "/") && !strings.HasPrefix(name, ".") {
			out = append(out, ports.LogRun{Name: name, Changed: e.Mtime})
		}
	}
	slices.SortFunc(out, func(a, b ports.LogRun) int {
		if a.Changed != b.Changed {
			if a.Changed > b.Changed {
				return -1
			}
			return 1
		}
		return strings.Compare(a.Name, b.Name)
	})
	return out, nil
}

func (h *worldHost) RunExists(_ context.Context, name string) (bool, error) {
	return h.w.World["runs/"+name].Dir, nil
}

func (h *worldHost) Entries(_ context.Context, dir model.GuestPath) ([]ports.LogEntry, error) {
	prefix := h.rel(dir, "")
	if e, ok := h.w.World[prefix]; !ok || !e.Dir {
		return nil, os.ErrNotExist
	}
	var out []ports.LogEntry
	for rel, e := range h.w.World {
		if name, ok := strings.CutPrefix(rel, prefix+"/"); ok && !strings.Contains(name, "/") {
			out = append(out, ports.LogEntry{Name: name, Regular: !e.Dir})
		}
	}
	slices.SortFunc(out, func(a, b ports.LogEntry) int { return strings.Compare(a.Name, b.Name) })
	return out, nil
}

func (h *worldHost) Open(_ context.Context, dir model.GuestPath, name string) (ports.LogFile, error) {
	e, ok := h.w.World[h.rel(dir, name)]
	if !ok || e.Dir {
		return nil, os.ErrNotExist
	}
	data, err := base64.StdEncoding.DecodeString(e.Data)
	if err != nil {
		return nil, err
	}
	return &memLog{data: data, device: e.Dev, ino: e.Ino}, nil
}

func (h *worldHost) LaunchAlias(context.Context) bool { return false }

func (h *worldHost) Where(dir model.GuestPath, name string) string {
	return path.Join(dir.UnsafeGuestPath(), name)
}

func (h *worldHost) Liveness(int, string) status.Liveness {
	return status.Liveness{BootID: h.w.Boot, Matches: h.alive}
}

func (h *worldHost) Secrets() [][]byte {
	out := make([][]byte, len(h.w.Secrets))
	for i, s := range h.w.Secrets {
		out[i] = []byte(s)
	}
	return out
}

func (h *worldHost) StateDir() string { return h.w.State }

// worldFacts are the accounts of the oracle's team box.
type worldFacts struct{ owners map[string]string }

func (f worldFacts) InGroup(_, group string) (bool, error) {
	return group == "frostline-users", nil
}
func (f worldFacts) MemberList() ([]string, error) { return []string{"alice", "bob", "carol"}, nil }
func (f worldFacts) UID(account string) (uint32, bool, error) {
	return uint32(1000 + len(account)), true, nil //nolint:gosec // a short name
}
func (f worldFacts) Owner(device string) (string, bool, error) {
	owner := f.owners[device]
	return owner, owner != "", nil
}

// logsReply runs one oracle case through the handler and reads the JSON it printed.
func logsReply(t *testing.T, w *oracleWorld, c *oracleCase) (map[string]json.RawMessage, int) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "logs")(c.Args)
	if err != nil {
		t.Fatalf("decode %s: %v", c.Args, err)
	}
	host := &worldHost{w: w, alive: c.Session != "orphan", session: c.Session}
	if c.Session == "none" {
		host.session = ""
	}
	clock := Clock{Now: func() time.Time { return time.Unix(0, int64(w.Now*1e9)) }}
	verbs := &Verbs{Logs: host, Facts: worldFacts{owners: w.Owners}, Clock: clock}
	var out, errs bytes.Buffer
	call := &service.Request{
		Caller: service.Caller{RunOwnerOnly: c.OwnerOnly},
		Verb:   "logs",
		Args:   decoded,
		Stdout: &out,
		Stderr: &errs,
		Reply:  wire.ReplyText,
		Output: wire.OutputJSON,
		Commit: func() error { return nil },
		Device: wire.DeviceID(c.Device),
	}
	if c.Team != nil {
		call.Team = true
		account, _ := c.Team[0].(string)
		call.Principal = principal.Principal{Account: account, Role: principal.RoleMember}
		if service, _ := c.Team[1].(bool); service {
			call.Principal = principal.Principal{Role: principal.RoleService}
		}
	} else {
		call.Principal = principal.Principal{Role: principal.RoleService}
	}
	outcome, _ := verbs.handler("logs")(t.Context(), call)
	var body map[string]json.RawMessage
	if err = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &body); err != nil {
		t.Fatalf("answer %q (stderr %q): %v", out.String(), errs.String(), err)
	}
	return body, outcome.Code
}

func sameJSON(a, b json.RawMessage) bool {
	var x, y any
	if json.Unmarshal(a, &x) != nil || json.Unmarshal(b, &y) != nil {
		return false
	}
	return reflect.DeepEqual(x, y)
}

func describeCase(c *oracleCase) string {
	return fmt.Sprintf("session %s team %v device %q owner-only %v args %s", c.Session, c.Team, c.Device, c.OwnerOnly, c.Args)
}

// TestLogsEqualsPython compares every reply with the Python CLI's over the same world: the same lines, counts, cursors and words.
// The grep dialect's sentence is the one thing that differs on purpose.
func TestLogsEqualsPython(t *testing.T) {
	t.Parallel()
	var w oracleWorld
	if err := json.Unmarshal(logsOracle, &w); err != nil {
		t.Fatal(err)
	}
	if len(w.Cases) < 300 {
		t.Fatalf("only %d recorded cases", len(w.Cases))
	}
	failures, more := 0, 0
	// the cases whose answer is meant to differ: each must come back empty
	onPurpose := map[int]string{
		86: `--grep x --level fatal: Python's two rows matched only the x inside the fixture secret, which --grep no longer sees`,
	}
	// `--run last` on a device with no run record of its own no longer reads the newest run on the box (another session's, in the DJ
	// team's report): it answers not-found and names that run. Python read it.
	ownRunOnly := map[int]bool{246: true, 288: true, 290: true, 325: true, 375: true}
	for i := range w.Cases {
		c := &w.Cases[i]
		got, code := logsReply(t, &w, c)
		if ownRunOnly[i] {
			var kind, newest string
			_ = json.Unmarshal(got["error"], &kind)
			_ = json.Unmarshal(got["newest_run"], &newest)
			if code != 7 || kind != "not-found" || newest == "" {
				t.Errorf("case %d (%s): last of a device with no run record of its own: exit %d, %v", i, describeCase(c), code, got)
			}
			var message string
			_ = json.Unmarshal(got["message"], &message)
			if member := len(c.Team) == 2 && c.Team[0] != "" && c.Team[1] != true; member && strings.Contains(message, "another session") {
				t.Errorf("case %d (%s): a team member is offered their own runs, not told one may be another's: %s", i, describeCase(c), message)
			}
			continue
		}
		if why := onPurpose[i]; why != "" {
			if code != 0 || string(got["count"]) != "0" || string(got["lines"]) != "[]" {
				t.Errorf("case %d (%s), %s: %v", i, describeCase(c), why, got)
			}
			continue
		}
		var problem string
		switch {
		case c.Want.OK:
			var hidMore bool
			problem, hidMore = compareSuccess(got, c.Want.Out, code)
			if hidMore {
				more++
			}
		default:
			problem = compareFailure(got, c, code)
		}
		if problem != "" {
			failures++
			if failures <= 8 {
				t.Errorf("case %d (%s): %s", i, describeCase(c), problem)
			}
		}
	}
	if failures > 8 {
		t.Errorf("%d of %d cases differ", failures, len(w.Cases))
	}
	if more != answersWithMoreHidden {
		t.Errorf("%d answers hide more than Python's, expected %d", more, answersWithMoreHidden)
	}
}

// answersWithMoreHidden is how many answers show less of a line than Python's did: the shapes Python lacked, and the whole scrubber
// on every string of a console row.
const answersWithMoreHidden = 16

func compareSuccess(got, want map[string]json.RawMessage, code int) (problem string, hidMore bool) {
	if code != 0 {
		return fmt.Sprintf("exit %d, reply %v", code, got), false
	}
	for key, value := range want {
		if key == "pattern" {
			continue
		}
		if !sameJSON(got[key], value) {
			if key == "lines" && redacttest.AtLeast(got[key], value) {
				hidMore = true
				continue
			}
			return fmt.Sprintf("%s: got %.1500s want %.1500s", key, got[key], value), false
		}
	}
	for key := range got {
		if _, ok := want[key]; !ok && key != "cmd" && key != "ms" {
			return "extra key " + key + " " + string(got[key]), false
		}
	}
	return "", hidMore
}

func compareFailure(got map[string]json.RawMessage, c *oracleCase, code int) string {
	var kind, message string
	_ = json.Unmarshal(got["error"], &kind)
	_ = json.Unmarshal(got["message"], &message)
	if string(got["ok"]) != "false" || kind != c.Want.Kind || message != c.Want.Message || code == 0 {
		return fmt.Sprintf("answered %v (exit %d), want %s: %s", got, code, c.Want.Kind, c.Want.Message)
	}
	for key, value := range c.Want.Extra {
		if !sameJSON(got[key], value) {
			return fmt.Sprintf("%s: got %.300s want %.300s", key, got[key], value)
		}
	}
	return ""
}

func TestLogsDialectNamesRE2(t *testing.T) {
	t.Parallel()
	if !strings.Contains(logs.Dialect, "RE2") {
		t.Fatal(logs.Dialect)
	}
	if _, err := logs.Compile("a(?=b)"); err == nil {
		t.Fatal("lookahead accepted")
	}
	_ = errors.New
}

// refusingHost is the oracle world whose logs open with an error.
type refusingHost struct {
	*worldHost
	err error
}

func (h *refusingHost) Open(context.Context, model.GuestPath, string) (ports.LogFile, error) {
	return nil, h.err
}

func servedLogs(t *testing.T, host ports.LogHost, w *oracleWorld, args string) (service.Reply, map[string]json.RawMessage) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "logs")([]byte(args))
	if err != nil {
		t.Fatal(err)
	}
	clock := Clock{Now: func() time.Time { return time.Unix(0, int64(w.Now*1e9)) }}
	var out bytes.Buffer
	call := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Role: principal.RoleService}},
		Verb:   "logs",
		Args:   decoded,
		Stdout: &out,
		Stderr: io.Discard,
		Reply:  wire.ReplyText,
		Output: wire.OutputJSON,
		Commit: func() error { return nil },
	}
	reply, _ := (&Verbs{Logs: host, Facts: worldFacts{owners: w.Owners}, Clock: clock}).handler("logs")(t.Context(), call)
	var body map[string]json.RawMessage
	if err = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &body); err != nil {
		t.Fatalf("answer %q: %v", out.String(), err)
	}
	return reply, body
}

func TestLogsRefusesALogItCannotOpenSafely(t *testing.T) {
	t.Parallel()
	var w oracleWorld
	if err := json.Unmarshal(logsOracle, &w); err != nil {
		t.Fatal(err)
	}
	host := &refusingHost{worldHost: &worldHost{w: &w, alive: true, session: "solo-ready"}, err: errors.New("a link on the way")}
	for _, args := range []string{`{"native":true}`, `{"run":"r-live","launcher":true}`} {
		_, got := servedLogs(t, host, &w, args)
		var kind, message string
		_ = json.Unmarshal(got["error"], &kind)
		_ = json.Unmarshal(got["message"], &message)
		if string(got["ok"]) != "false" || kind != "permission" || message != "could not safely open device log" {
			t.Errorf("%s answered %v", args, got)
		}
	}
}

func TestBoundedLogsKeepTheirCursorOutOfTheCallLog(t *testing.T) {
	t.Parallel()
	var w oracleWorld
	if err := json.Unmarshal(logsOracle, &w); err != nil {
		t.Fatal(err)
	}
	host := &worldHost{w: &w, alive: true, session: "solo-ready"}
	reply, got := servedLogs(t, host, &w, `{"native":true,"tail":3,"broker_window":""}`)
	if string(got["ok"]) != "true" || !reply.RowBare {
		t.Fatalf("answer %v, bare %v", got, reply.RowBare)
	}
	if reply, _ = servedLogs(t, host, &w, `{"native":true,"tail":3}`); reply.RowBare {
		t.Fatal("an ordinary read left its arguments out of the call log")
	}
}

func TestLogsRefusesNumbersAndPatternsNoReadCanAfford(t *testing.T) {
	t.Parallel()
	var w oracleWorld
	if err := json.Unmarshal(logsOracle, &w); err != nil {
		t.Fatal(err)
	}
	host := &worldHost{w: &w, alive: true, session: "solo-ready"}
	long := strings.Repeat("a", patternLimit+1)
	for _, args := range []string{`{"native":true,"tail":-1}`, `{"native":true,"tail":1000001}`, `{"run":"r-live","head":-5}`, `{"cursor":-1}`,
		`{"native":true,"grep":"` + long + `"}`, `{"run":"r-live","service":"notifyd","tail":-1}`} {
		_, got := servedLogs(t, host, &w, args)
		var kind string
		_ = json.Unmarshal(got["error"], &kind)
		if string(got["ok"]) != "false" || kind != "usage" {
			t.Errorf("%.80s answered %v", args, got)
		}
	}
	for _, args := range []string{`{"native":true,"tail":1000000}`, `{"native":true,"tail":0}`, `{"native":true,"grep":"` + long[1:] + `"}`} {
		if _, got := servedLogs(t, host, &w, args); string(got["ok"]) != "true" {
			t.Errorf("%.80s answered %v", args, got)
		}
	}
}

func TestLogsPathsAreSpelledTheWayTheCLIPrintsThem(t *testing.T) {
	t.Parallel()
	o := newObject().set("path", "/s/demoapp-launch/r/x/stderr.log").set("run", "/s/demoapp-launch").set("lines", []string{"see /s/demoapp-launch/r/y and /t/demoapp-launch/r"}).
		set("other", "/s/demoapp-launcher/r")
	publicLaunch(o, "/s")
	got, _ := json.Marshal(o)
	want := `{"path":"/s/launch/r/x/stderr.log","run":"/s/launch","lines":["see /s/launch/r/y and /t/demoapp-launch/r"],"other":"/s/demoapp-launcher/r"}`
	if string(got) != want {
		t.Errorf("got %s", got)
	}
}
