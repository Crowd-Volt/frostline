package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"math"
	"path"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
	"frostline/service/authz"
)

// Reads are the host facts the read verbs of the family (apps, devices, ps) answer from. The core wires them (adapters/
// hostfacts and the state store); tests replace them.
type Reads struct {
	Facts     authz.Facts
	BgFrozen  func() *lifecycle.BgPause
	Procs     func(ctx context.Context, scope lifecycle.ProcScope) ([]lifecycle.DeviceProc, error)
	Owners    func(ctx context.Context) (map[string]string, error)
	RunOwners func(ctx context.Context) (map[string]string, error)
	// ClaimDevice records account as the owner of device when nothing owns it, in one statement, and answers whether account
	// owns it afterwards (never replacing another account's record).
	ClaimDevice func(ctx context.Context, device, account string) (owned bool, err error)
	Profiles    func() ([]status.Profile, error)
	Types       func() ([]lifecycle.DeviceType, error)
	Apps        func(caller string) ([]lifecycle.App, error)
	Judge       func() service.Judge
	Now         func() time.Time
	HostCPUs    func() []int
	LaunchAlias func() (internal, public string)
	Forwards    func(device string) []lifecycle.Forward
	Sessions    func(ctx context.Context) (map[string]json.RawMessage, error)
	// Steps and StatusHost are the device runtime's records and the host's status facts (status, stats and wait).
	Steps      ports.HostSteps
	StatusHost ports.StatusHost
	Marks      func(c *service.Request) status.Marks
	AgentRoot  string
	AppsDir    string
	ServiceUID uint32
}

// bgDevice is the runtime's own background device.
const bgDevice = "bgcache"

// who is the caller as the verbs' rules see it: Account is the member or admin of a team box ("" for the service, root, a
// single-user box); Team is the box's team mode.
type who struct {
	Account string
	Team    bool
	Admin   bool
}

func (r *Reads) who(c *service.Request) who {
	w := who{Team: c.Team}
	if c.Principal.Role == principal.RoleAdmin || c.Principal.Role == principal.RoleMember {
		w.Account = c.Principal.Account
	}
	if w.Account != "" && w.Team {
		w.Admin = authz.IsAdmin(authz.Caller{Account: w.Account, Team: true}, r.Facts)
	}
	return w
}

func (r *Reads) now() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

// round1 is Python's round(x, 1).
func round1(x float64) float64 { return math.Round(x*10) / 10 }

// reply writes a read verb's answer as frostline_core.emit does: the result with cmd and ms, as JSON, as the typed reply, or
// as the human lines.
func (r *Reads) reply(c *service.Request, cmd string, started time.Time, res map[string]any, human func(status.Marks) []string) (service.Reply, error) {
	res["cmd"] = cmd
	res["ms"] = round1(float64(r.now().Sub(started).Microseconds()) / 1000)
	body, err := json.Marshal(res)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "could not encode "+cmd)
	}
	if r.LaunchAlias != nil {
		if internal, public := r.LaunchAlias(); internal != "" {
			body = bytes.ReplaceAll(body, []byte(`"`+internal+`"`), []byte(`"`+public+`"`))
			body = bytes.ReplaceAll(body, []byte(internal+"/"), []byte(public+"/"))
		}
	}
	if c.Reply == wire.ReplyTyped {
		if len(body) > wire.MaxFrame-4096 {
			return service.Reply{}, failure(wire.CodeEvidenceUnavailable, "the "+cmd+" result exceeds the typed reply limit")
		}
		return service.Reply{Started: true, Result: body}, nil
	}
	text := string(body)
	if c.Output != wire.OutputJSON {
		marks := status.UnicodeMarks
		if r.Marks != nil {
			marks = r.Marks(c)
		}
		text = strings.Join(human(marks), "\n")
	}
	if text != "" {
		if _, err := fmt.Fprintln(c.Stdout, text); err != nil {
			return service.Reply{}, failure(wire.CodeDeviceFailure, "could not write "+cmd)
		}
	}
	return service.Reply{Started: true}, nil
}

// failure is a read that could not be answered, nothing changed: the pipeline answers it with the standard exit of its code.
func failure(code wire.Code, message string) *wire.Error {
	return &wire.Error{Code: code, Message: message, Effect: wire.EffectNone}
}

// stored is one session record with the facts every read verb needs from it.
type stored struct {
	key   string
	doc   map[string]any
	rec   service.SessionRecord
	alive bool
}

func str(m map[string]any, k string) string {
	s, _ := m[k].(string)
	return s
}

// load reads every stored session and judges its supervisor (frostline_core.stored_sessions and supervisor_alive).
func (r *Reads) load(ctx context.Context) ([]*stored, error) {
	docs, err := r.Sessions(ctx)
	if err != nil {
		return nil, err
	}
	judge := r.Judge()
	keys := make([]string, 0, len(docs))
	for k := range docs {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	var out []*stored
	for _, k := range keys {
		var doc map[string]any
		var rec service.SessionRecord
		if json.Unmarshal(docs[k], &doc) != nil || json.Unmarshal(docs[k], &rec) != nil || doc == nil {
			continue
		}
		out = append(out, &stored{key: k, doc: doc, rec: rec,
			alive: rec.SupervisorPID > 0 && judge.Judge(&rec) == service.Alive})
	}
	return out, nil
}

func (s *stored) device() string {
	if d := str(s.doc, "device"); d != "" {
		return d
	}
	if s.key == soloKey {
		return ""
	}
	return s.key
}

func terminal(state string) bool { return state == "ended" || state == "failed" }

// ownerBook is who owns what on a team box: a device's owner by device name, a run's owner by run id.
type ownerBook struct{ device, run map[string]string }

// owners reads the book of a team box (a single-user box has none and judges no row).
func (r *Reads) owners(ctx context.Context, w who) (ownerBook, error) {
	book := ownerBook{device: map[string]string{}, run: map[string]string{}}
	if !w.Team {
		return book, nil
	}
	var err error
	if book.device, err = r.Owners(ctx); err != nil {
		return book, err
	}
	book.run, err = r.RunOwners(ctx)
	return book, err
}

// of is the owner a session is judged by, as frostline_users.device_owner has it: its run's owner when it has a run, else its
// device's. A run with no owner record is unowned, whoever owns the device.
func (b ownerBook) of(s *stored) string {
	if run := str(s.doc, "run"); run != "" {
		if path.Base(path.Dir(run)) != "runs" {
			return "" // not a run folder: no owner record stands for it (frostline_users._owner_kind)
		}
		return b.run[path.Base(run)]
	}
	return b.device[s.device()]
}

// readDenial is frostline_users.read_denial for one session row: nil when the caller may see it.
func (r *Reads) readDenial(c *service.Request, w who, s *stored, owners ownerBook) *authz.Denial {
	if !w.Team {
		return nil
	}
	device := s.device()
	if device == "" {
		device = "solo"
	}
	sub := authz.StatusSubject{Device: device, HasSession: true, RunOwner: owners.of(s)}
	return authz.ReadDenial(authz.Caller{Account: w.Account, Team: true}, sub, c.RunOwnerOnly, r.Facts)
}

// fail answers as frostline_core's Fail(error, message, phase=, next=) does: the JSON refusal on stdout (the human line on
// stderr), the exit code of its class, and the same refusal as the wire error's data. Exit codes: timeout 5, internal 22.
func fail(c *service.Request, cmd string, code wire.Code, class, message, phase, next string, exit int) service.Reply {
	obj := map[string]any{"ok": false, "cmd": cmd, "error": class, "message": message, "phase": phase, "next": next}
	data, err := json.Marshal(obj)
	if err != nil {
		data = nil
	}
	out, text := c.Stdout, string(data)+"\n"
	if c.Output != wire.OutputJSON {
		out, text = c.Stderr, "frostline: "+message+"\n  Next:  "+next+"\n"
	}
	if out != nil {
		_, _ = fmt.Fprint(out, text)
	}
	return service.Reply{Code: exit, Err: &wire.Error{Code: code, Message: message, Effect: wire.EffectNone, Data: data}}
}
