package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/ports"
)

// The stop's teardown, done in the core (frostline_commands.lifecycle.down_step "reap" and "finish", _down_finish and
// _teardown_result; frostline_core.reap_leftovers, reap_dead_session, release_dead_mounts, shutdown_resources, the deleted
// _drop_launch_secrets, and _sweep_launch_secrets; the prefix wait over the core's own process query). What follows the teardown
// (the tracer's abort, the order kick, the pool's refill) is the runtime's Tail, after a finish only.

const (
	// secretsMaxAge is how old a launch's secret payload is when every down sweeps it (LAUNCH_SECRETS_MAX_AGE_S).
	secretsMaxAge = 600 * time.Second
	// launchStdoutMax bounds the read of a launch's stdout and its controller's app.stdout: a larger one is refused.
	launchStdoutMax = 4 << 20
)

// teardownRoots are where the teardown looks: the cgroup tree, /proc, and the mount census of the core's own namespace.
type teardownRoots struct {
	Cgroup, Proc, MountInfo string
}

func (s *Stopper) roots() teardownRoots {
	r := s.Roots
	if r.Cgroup == "" {
		r.Cgroup = "/sys/fs/cgroup"
	}
	if r.Proc == "" {
		r.Proc = "/proc"
	}
	if r.MountInfo == "" {
		r.MountInfo = "/proc/self/mountinfo"
	}
	return r
}

func (s *Stopper) systemctl() Systemctl {
	if s.Systemctl != nil {
		return s.Systemctl
	}
	return UserSystemctl
}

func (s *Stopper) runs() string {
	if s.Runs != "" {
		return s.Runs
	}
	return filepath.Join(s.State, "runs")
}

// current is the device's record as frostline_core.read_session showed it: a session that is not over, whose supervisor is gone
// or whose boot is not this one, reads failed and orphaned (never written back here: the verb records the end).
func (s *Stopper) current(ctx context.Context, device string) (map[string]any, error) {
	doc, raw, err := s.record(ctx, device)
	if err != nil || doc == nil {
		return doc, err
	}
	if state, _ := doc["state"].(string); !terminalState(state) && s.Orphan != nil {
		if why := s.Orphan(raw); why != "" {
			doc["previous_state"], doc["state"], doc["orphaned"], doc["why"] = doc["state"], "failed", true, why
		}
	}
	return doc, nil
}

func terminalState(state string) bool { return state == "ended" || state == "failed" }

// stopped is the last record of session sid that the device's record no longer is (a newer session replaced it): the copy the
// core keeps under the session's run, used only when it names this session, this run folder and this device
// (lifecycle._stopped_record).
func (s *Stopper) stopped(ctx context.Context, device, sid string) map[string]any {
	if s.Stopped == nil || !sessionIDRE.MatchString(sid) || strings.Contains(sid, "..") {
		return nil
	}
	raw, found, err := s.Stopped(ctx, sid)
	var doc map[string]any
	if err != nil || !found || json.Unmarshal(raw, &doc) != nil {
		return nil
	}
	if !tdIs(doc["id"], sid) || !tdIs(doc["run"], filepath.Join(s.runs(), sid)) {
		return nil
	}
	if d, _ := doc["device"].(string); d != device {
		return nil
	}
	return doc
}

func noSessionFailure() error {
	return &ports.StopFailure{Class: "no-session", Message: "no frostline session", Fields: map[string]json.RawMessage{}}
}

// Reap implements ports.Stopper (down_step "reap"): an ended session with no supervisor; its execs, its processes and its
// mounts.
func (s *Stopper) Reap(ctx context.Context, as ports.RunAs, w ports.StopSpec, sid string) (ports.Teardown, error) {
	rec, err := s.current(ctx, as.Device)
	if err != nil {
		return ports.Teardown{}, err
	}
	if rec == nil || !tdIs(rec["id"], sid) {
		return ports.Teardown{}, noSessionFailure()
	}
	execs := s.stopExecs(ctx, as.Device, sid)
	left, reaped, err := s.reapLeftovers(ctx, as.Device, rec)
	if err != nil {
		return ports.Teardown{}, err
	}
	if len(left) == 0 {
		s.releaseMounts(ctx, rec)
	}
	out := map[string]any{"ok": len(left) == 0, "session": sid, "state": rec["state"], "already": true, "leftover": left, "reaped": reaped}
	if len(execs) > 0 {
		out["execs_stopped"] = execs.encode()
		out["ok"] = out["ok"] == true && allRows(decodeRows(execs.encode()), "released", "left_alone")
	}
	resources := s.shutdownResources(ctx, rec, left)
	out["shutdown_resources"] = resources
	out["ok"] = out["ok"] == true && resources["cleanup_verified"] == true
	return teardownResult(as.Device, out) // a reap has no tail: its one part, the doctor report, went with `up --doctor` (#2365)
}

// Finish implements ports.Stopper (down_step "finish"): everything after the supervisor is gone, for the session this down
// meant. A newer session on the device is never touched.
func (s *Stopper) Finish(ctx context.Context, as ports.RunAs, w ports.StopSpec, sid string, in *ports.StopFinish) (ports.Teardown, error) {
	rec, err := s.current(ctx, as.Device)
	if err != nil {
		return ports.Teardown{}, err
	}
	var superseded any
	if rec == nil || !tdIs(rec["id"], sid) {
		var newer any
		if rec != nil {
			newer = rec["id"]
		}
		old := s.stopped(ctx, as.Device, sid)
		if old == nil && newer == nil {
			return ports.Teardown{}, noSessionFailure()
		}
		if old == nil { // nothing is left that a record can name: the newer session's `up` ended this launch before it replaced the record
			return teardownResult(as.Device, map[string]any{"ok": true, "session": sid, "already": true, "superseded_by": newer})
		}
		rec, superseded = old, newer
	}
	out, err := s.finish(ctx, as, w, rec, superseded, in)
	if err != nil {
		return ports.Teardown{}, err
	}
	return teardownResult(as.Device, out)
}

func (s *Stopper) finish(ctx context.Context, as ports.RunAs, w ports.StopSpec, rec map[string]any, superseded any, in *ports.StopFinish) (map[string]any, error) {
	s.dropSecrets(rec) // canon4.26 goal 2: normally the runner deleted it already
	s.sweepSecrets()   // REVIEW-1561 P1: and any killed launch's payload older than 10 minutes
	if state, _ := rec["state"].(string); !terminalState(state) {
		rec["state"], rec["ended"] = "ended", epochS(s.now())
	}
	left, reaped, err := s.reapLeftovers(ctx, as.Device, rec) // lab 3 v53 L3-0299: down reaps what the teardown left (exact pids)
	if err != nil {
		return nil, err
	}
	if len(left) == 0 { // a runner killed before its EXIT trap (an orphaned session) left its prefix mounts
		s.releaseMounts(ctx, rec)
	}
	var waited *float64
	if prefix, _ := rec["prefix"].(string); w.Wait && truthy(rec["prefix"]) {
		within := time.Duration(math.Max(1, in.Deadline-epochS(s.now())) * float64(time.Second))
		took, still, err := s.waitPrefixGone(ctx, prefix, within)
		if err != nil {
			return nil, err
		}
		waited = &took
		if len(left) == 0 {
			for _, p := range still {
				left = append(left, p.PID)
			}
		}
	}
	id := rec["id"]
	out := map[string]any{"ok": len(left) == 0, "session": id, "state": rec["state"], "down_s": pyRound(epochS(s.now())-in.Started, 1),
		"leftover": left, "reaped": reaped, "darling_procs_on_host": s.darlingProcs(), "reason": rec["reason"]}
	if superseded != nil {
		out["superseded_by"] = superseded // the device runs a newer session now; this down left it alone
	}
	resources := s.shutdownResources(ctx, rec, left)
	out["shutdown_resources"] = resources
	out["ok"] = out["ok"] == true && resources["cleanup_verified"] == true
	if waited != nil {
		out["waited_s"], out["processes_left"] = *waited, len(left)
	}
	if execs := decodeRows(in.Execs); len(execs) > 0 {
		out["execs_stopped"] = in.Execs
		out["ok"] = out["ok"] == true && allRows(execs, "released")
	}
	if len(in.Audio) > 0 && string(in.Audio) != "null" && truthy(decodeAny(in.Audio)) {
		out["audio"] = in.Audio
	}
	s.tail(ctx, as, w, rec, tailIn{OK: out["ok"] == true, PoolEpoch: in.PoolEpoch}, out)
	return out, nil
}

// reapLeftovers ends the launch by cgroup: its unit and its helpers' scopes, waiting until they are empty. It answers what is
// left and what was still running (frostline_core.reap_leftovers); a host that cannot be read or signalled is a cleanup that
// could not be verified.
func (s *Stopper) reapLeftovers(ctx context.Context, device string, rec map[string]any) (left []any, reaped []string, err error) {
	name, _ := rec["unit"].(string)
	r := s.roots()
	u := &unitStop{systemctl: s.systemctl(), name: name, root: r.Cgroup, proc: r.Proc}
	found, rest, err := u.stop(ctx, unitStopWait)
	if err != nil {
		detail, _ := json.Marshal(truncRunes(err.Error(), 200))
		resources, _ := json.Marshal(map[string]any{"runtime_stopped": nil, "private_mounts": "unknown", "retained_shared_caches": []any{},
			"errors": []string{"process-inspection-or-signal-failed"}, "cleanup_verified": false})
		fields := map[string]json.RawMessage{"session": jsonOf(rec["id"]), "detail": detail, "shutdown_resources": resources}
		for key, value := range wayOn(nextstep.Frostline("down").Or(nextstep.Frostline("doctor")).Hint("it tries the cleanup again"), device) {
			fields[key] = jsonOf(value)
		}
		return nil, nil, &ports.StopFailure{Class: "cleanup-failed", Message: "launch cleanup could not be verified; runtime processes may remain", Fields: fields}
	}
	left = make([]any, 0, len(rest))
	for _, row := range rest {
		left = append(left, row)
	}
	return left, found, nil
}

// wayOn is a next step as the keys of an answer, for the device it is about ("": the session without a name).
func wayOn(step nextstep.Step, device string) map[string]any {
	keys := map[string]any{}
	said := step.Said(device)
	if said.Next != "" {
		keys["next"] = said.Next
	}
	if said.Hint != "" {
		keys["hint"] = said.Hint
	}
	if len(said.Or) != 0 {
		keys["or"] = said.Or
	}
	return keys
}

func jsonOf(v any) json.RawMessage {
	b, err := json.Marshal(v)
	if err != nil {
		return json.RawMessage("null")
	}
	return b
}

// releaseMounts is frostline_core.release_dead_mounts: the kit's mount helper, once, for a mount the census shows. The lab
// route has no mount helper of the kit's (Unmount nil), and releases nothing.
func (s *Stopper) releaseMounts(ctx context.Context, rec map[string]any) {
	if s.Kit == nil {
		return
	}
	releaseDeadMounts(s.State, s.roots().MountInfo, rec, func(target string) error { return s.Kit.Unmount(ctx, target) })
}

// shutdownResources reports the selected session only (frostline_core.shutdown_resources): ended is not evidence of cleanup.
func (s *Stopper) shutdownResources(ctx context.Context, rec map[string]any, left []any) map[string]any {
	rec = launchRecord(rec)
	var stopped *bool
	errs := []string{}
	if truthy(rec["unit"]) {
		v := len(left) == 0
		stopped = &v
	} else {
		errs = append(errs, "process-roots-unavailable")
	}
	if early := nothingToRelease(rec, stopped); early != nil {
		return early
	}
	run := s.ownAppRun(ctx, rec)
	if run != "" && s.staleRun(rec, run) {
		run = ""
	}
	// A start of the machine ended every program and every mount of the launch, so there is no view left whose receipt could be read: what
	// the kernel shows now is the whole answer. Without this such a phone said "unverified" at every down, for good.
	restarted := s.earlierBoot(rec)
	out := inspectTeardown(s.State, s.roots().MountInfo, rec, run, stopped, s.Kit != nil && !restarted)
	if _, told := out["shared_cache_identity"]; told && restarted {
		out["shared_cache_identity"] = "none: the machine was started again since this launch"
	}
	all, _ := out["errors"].([]string)
	out["errors"] = append(all, errs...)
	out["cleanup_verified"] = out["cleanup_verified"] == true && len(errs) == 0
	return out
}

// staleRun says whether the app run belongs to an earlier boot or was made before this session's up.
func (s *Stopper) staleRun(rec map[string]any, run string) bool {
	if b, _ := rec["boot_id"].(string); truthy(rec["boot_id"]) && b != s.bootID() { // one that cannot be read too: then nothing is certain
		return true
	}
	up := math.Inf(1)
	if t, ok := rec["t_up"].(float64); ok {
		up = t
	}
	return runCreated(run) < up-2
}

// earlierBoot says whether the machine was certainly started again since the launch: both boots are known, and they differ.
func (s *Stopper) earlierBoot(rec map[string]any) bool {
	then, _ := rec["boot_id"].(string)
	now := s.bootID()
	return then != "" && now != "" && then != now
}

func (s *Stopper) bootID() string {
	if s.BootID != "" {
		return s.BootID
	}
	b, err := os.ReadFile(filepath.Join(s.roots().Proc, "sys", "kernel", "random", "boot_id")) //nolint:gosec // procfs
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}

// runCreated is a runner folder's creation time from its name (YYYYMMDDTHHMMSSZ-xxxx), else its modification time
// (frostline_core._run_created).
func runCreated(run string) float64 {
	name := filepath.Base(run)
	if len(name) >= 16 {
		if t, err := time.Parse("20060102T150405Z", name[:16]); err == nil {
			return float64(t.Unix())
		}
	}
	info, err := os.Stat(run)
	if err != nil {
		return 0
	}
	return epochS(info.ModTime())
}

// ownAppRun is this session's native app run: its controller's app.stdout names the run (frostline_core.own_app_run); "" when
// there is none. The controller is the one derived from the unit the record names (ownController, as
// frostline_launch.launch_controller since #2668), never one the run's launch.stdout names: a device writes its run folder and
// could point it at another launch's controller. A device can write app.stdout too, so it is read by readDeviceFile's rules
// (#2630) beneath the state folder.
func (s *Stopper) ownAppRun(ctx context.Context, rec map[string]any) string {
	unit, _ := rec["unit"].(string)
	ctl, ok := ownController(s.State, unit)
	if !ok {
		return ""
	}
	app, err := readDeviceFile(ctx, s.State, s.uid(), filepath.Join(ctl, "app.stdout"), launchStdoutMax)
	if err != nil {
		return ""
	}
	first, _, _ := strings.Cut(replaceInvalid(app), "\n")
	p := strings.TrimSpace(first)
	if info, err := os.Stat(p); p == "" || err != nil || !info.IsDir() {
		return ""
	}
	return p
}

// secretsPayload is a start's payload in its own folder of the state's secrets folder (frostline_core._private_launch_file).
const secretsPayload = "launch.json"

// dropSecrets deletes the launch's secret payload, and the folder of its own that it was in: SESSION/launch.json, whether the record names
// it or not (an `up` that was killed may have written it before its record said so), and the file that the record names, which an older
// kit made directly in the state's secrets folder. That path must be clean and without a dot name, and each step is taken through the
// folder before it, so that no link on the way is followed. The phone's processes can write in the folder that is the session's own: it
// goes with all that is in it, so that no other name or copy of the payload stays.
func (s *Stopper) dropSecrets(rec map[string]any) {
	dir := filepath.Join(s.State, "secrets")
	dfd, err := unix.Open(dir, unix.O_PATH|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return
	}
	defer func() { _ = unix.Close(dfd) }()
	if id, _ := rec["id"].(string); id != "" && !strings.HasPrefix(id, ".") && !strings.Contains(id, "/") {
		dropSecretsFolder(dfd, id, time.Time{})
	}
	sec, _ := rec["secrets"].(map[string]any)
	p, _ := sec["file"].(string)
	rel, inside := strings.CutPrefix(p, dir+"/")
	if !inside || filepath.Clean(p) != p || strings.HasPrefix(rel, ".") {
		return
	}
	if own, name, nested := strings.Cut(rel, "/"); !nested {
		dropSecretsFile(dfd, rel, time.Time{})
	} else if name == secretsPayload {
		dropSecretsFolder(dfd, own, time.Time{})
	}
}

// dropSecretsFolder deletes the folder NAME of DFD with all that is in it, and no link leads it out of there. With a BEFORE (the sweep, which
// knows no session of the folder) it deletes a payload older than that, and an older folder that is empty then: the folder of a start that
// is about to write its payload is young.
func dropSecretsFolder(dfd int, name string, before time.Time) {
	own, err := unix.Openat(dfd, name, unix.O_PATH|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return
	}
	defer func() { _ = unix.Close(own) }()
	if before.IsZero() {
		if root, opened := os.OpenRoot("/proc/self/fd/" + strconv.Itoa(dfd)); opened == nil {
			_ = root.RemoveAll(name)
			_ = root.Close()
		}
		return
	}
	var st unix.Stat_t
	err = unix.Fstat(own, &st)
	dropSecretsFile(own, secretsPayload, before)
	if err == nil && time.Unix(st.Mtim.Unix()).Before(before) {
		_ = unix.Unlinkat(dfd, name, unix.AT_REMOVEDIR)
	}
}

func dropSecretsFile(dfd int, name string, before time.Time) {
	var st unix.Stat_t
	if unix.Fstatat(dfd, name, &st, unix.AT_SYMLINK_NOFOLLOW) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG {
		return
	}
	if before.IsZero() || time.Unix(st.Mtim.Unix()).Before(before) {
		_ = unix.Unlinkat(dfd, name, 0)
	}
}

// sweepSecrets deletes every payload older than secretsMaxAge: a launch killed before its runner read it leaves its file.
func (s *Stopper) sweepSecrets() {
	dir := filepath.Join(s.State, "secrets")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	dfd, err := unix.Open(dir, unix.O_PATH|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return
	}
	defer func() { _ = unix.Close(dfd) }()
	for _, e := range entries {
		name := e.Name()
		if strings.HasPrefix(name, ".") {
			continue
		}
		if e.IsDir() {
			dropSecretsFolder(dfd, name, s.now().Add(-secretsMaxAge))
			continue
		}
		if !strings.HasSuffix(name, ".json") {
			continue
		}
		info, err := os.Lstat(filepath.Join(dir, name))
		if err == nil && s.now().Sub(info.ModTime()) > secretsMaxAge {
			_ = os.Remove(filepath.Join(dir, name))
		}
	}
}

// waitPrefixGone waits until no device process runs on prefix (the core's own process query, as `_ps` reads it), up to
// within. It answers how long it waited and what is still there. The wait is each process's exit (its pidfd), then the query
// again for any the first one did not list; a process that is listed again after its exit was seen ends the wait.
func (s *Stopper) waitPrefixGone(ctx context.Context, prefix string, within time.Duration) (float64, []lifecycle.DeviceProc, error) {
	t0 := s.now()
	end := t0.Add(within)
	exited := map[int]bool{}
	for {
		procs, err := s.procs(ctx)
		if err != nil {
			return 0, nil, fmt.Errorf("the device processes: %w", err)
		}
		var still []lifecycle.DeviceProc
		again := false
		for _, p := range procs {
			if p.Folder == prefix {
				still = append(still, p)
				again = again || exited[p.PID]
			}
		}
		if len(still) == 0 || again || !s.now().Before(end) {
			return pyRound(s.now().Sub(t0).Seconds(), 2), still, nil
		}
		for _, p := range still {
			gone, err := WaitExit(ctx, p.PID, end.Sub(s.now()))
			if err != nil {
				return 0, nil, err
			}
			exited[p.PID] = gone
		}
	}
}

// procs are the device processes the core's own `_ps` sees: its account's device cgroups.
func (s *Stopper) procs(ctx context.Context) ([]lifecycle.DeviceProc, error) {
	if s.Procs != nil {
		return s.Procs(ctx)
	}
	roots := DefaultProcRoots()
	roots.Proc = s.roots().Proc
	return ReadDeviceProcs(ctx, roots, []uint32{s.uid()}, nil, true, s.now())
}

// darlingProcs counts the host's mldr, DisplayHost and darlingserver processes, anyone's.
func (s *Stopper) darlingProcs() int {
	dir := s.roots().Proc
	entries, err := os.ReadDir(dir)
	if err != nil {
		return 0
	}
	n := 0
	for _, e := range entries {
		if _, err := strconv.Atoi(e.Name()); err != nil {
			continue
		}
		comm, err := os.ReadFile(filepath.Join(dir, e.Name(), "comm")) //nolint:gosec // procfs
		if err != nil {
			continue
		}
		switch strings.TrimSpace(string(comm)) {
		case "mldr", "DisplayHost", "darlingserver":
			n++
		}
	}
	return n
}

// pyRound is Python's round(v, digits): the nearest decimal, ties to even on the exact binary value.
func pyRound(v float64, digits int) float64 {
	r, err := strconv.ParseFloat(strconv.FormatFloat(v, 'f', digits, 64), 64)
	if err != nil {
		return v
	}
	return r
}

func decodeAny(raw json.RawMessage) any {
	var v any
	if json.Unmarshal(raw, &v) != nil {
		return nil
	}
	return v
}

// decodeRows is a list of exec rows as the ask answered it; anything else is none.
func decodeRows(raw json.RawMessage) []map[string]any {
	var rows []map[string]any
	if len(raw) == 0 || json.Unmarshal(raw, &rows) != nil {
		return nil
	}
	return rows
}

// allRows says whether every row has one of keys true (Python's `r.get(k) or ...`).
func allRows(rows []map[string]any, keys ...string) bool {
	for _, r := range rows {
		ok := false
		for _, k := range keys {
			ok = ok || truthy(r[k])
		}
		if !ok {
			return false
		}
	}
	return true
}

// teardownResult is lifecycle._teardown_result: what remains, and the teardown's verdict in words.
func teardownResult(device string, out map[string]any) (ports.Teardown, error) {
	resources, _ := out["shutdown_resources"].(map[string]any)
	remaining := []map[string]any{}
	leftover, _ := out["leftover"].([]any)
	if len(leftover) > 0 || resources["runtime_stopped"] == false {
		remaining = append(remaining, map[string]any{"kind": "runtime-processes", "count": len(leftover)})
	}
	if resources["private_mounts"] == "remaining" {
		remaining = append(remaining, map[string]any{"kind": "private-mounts"})
	}
	for _, row := range execRowsOf(out["execs_stopped"]) {
		if truthy(row["released"]) || truthy(row["left_alone"]) {
			continue
		}
		resource := map[string]any{"kind": "exec"}
		if pid, ok := row["pid"].(float64); ok && pid == math.Trunc(pid) {
			resource["pid"] = int(pid)
		}
		remaining = append(remaining, resource)
	}
	out["remaining_resources"] = remaining
	if out["ok"] == true {
		out["teardown"] = "complete"
		if truthy(out["already"]) {
			out["teardown"] = "already-stopped"
		}
	} else {
		out["error"] = "cleanup-failed"
		maps.Copy(out, wayOn(nextstep.Frostline("down", "--wait").Or(nextstep.Frostline("device", "list")).Hint("it tries the cleanup again"), device))
		out["teardown"], out["message"] = "unverified", "resource cleanup could not be verified"
		if len(remaining) > 0 {
			kinds := make([]string, 0, len(remaining))
			for _, r := range remaining {
				kinds = append(kinds, r["kind"].(string)) //nolint:forcetypeassert // set above
			}
			out["teardown"], out["message"] = "partial", "resources remain after teardown: "+strings.Join(kinds, ", ")
		}
	}
	raw, err := json.Marshal(out)
	if err != nil {
		return ports.Teardown{}, fmt.Errorf("the teardown: %w", err)
	}
	var t ports.Teardown
	if err := json.Unmarshal(raw, &t); err != nil {
		return ports.Teardown{}, fmt.Errorf("the teardown: %w", err)
	}
	return t, nil
}

// execRowsOf is the exec rows of an answer's execs_stopped, as the ask's JSON or as decoded rows.
func execRowsOf(v any) []map[string]any {
	switch x := v.(type) {
	case json.RawMessage:
		return decodeRows(x)
	case []map[string]any:
		return x
	}
	return nil
}
