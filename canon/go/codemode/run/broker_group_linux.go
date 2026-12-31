//go:build linux

package run

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
	"frostline/internal/sampler"
	"frostline/internal/statelayout"
)

// groupEnvelope is d.all(DEVICES).PATH(OPTIONS): one call, plus one per member.
func (b *Broker) groupEnvelope(ctx context.Context, raw any, s *step) (map[string]any, error) {
	args, ok := raw.(map[string]any)
	if !ok || len(args) != 3 || !hasKeys(args, "path", "options", "devices") {
		return nil, malformed("expected a typed method, its options and the devices of a group")
	}
	path, isText := args["path"].(string)
	spec, found := runverbs.Method(path)
	if fanout, _ := spec.Get("fanout"); !isText || !found || !runjson.Truthy(fanout) {
		return nil, malformed("operation is not allowed on a group")
	}
	s.typedPath = path
	shape, _ := spec.Get("args")
	if shape == nil {
		return nil, malformed("operation is not allowed on a group")
	}
	if bad, mismatched := runverbs.Mismatch(args["options"], shape); mismatched {
		key := "options"
		if bad != "" {
			key = runverbs.ShownKey(bad)
		}
		return nil, typedArgs(path, "refused "+key, key)
	}
	names, err := b.groupNames(args["devices"])
	if err != nil {
		return nil, err
	}
	return b.groupCall(ctx, path, args["options"], names), nil
}

// groupNames are a group's device names in order; null is the run's device.
func (b *Broker) groupNames(given any) ([]string, error) {
	list, ok := given.([]any)
	if !ok || len(list) < 1 || len(list) > groupMax {
		return nil, refuse("d.all takes 1 to %d devices", groupMax)
	}
	var names []string
	for _, raw := range list {
		if raw == nil {
			raw = b.opts.Device
		}
		name, isText := raw.(string)
		if !isText || name != b.opts.Device && DeviceNameProblem(name) != "" {
			return nil, refuse("d.all takes devices or device names: letters, digits and hyphens, at most 16 characters")
		}
		if slices.Contains(names, name) {
			return nil, refuse("d.all names %s twice", name)
		}
		names = append(names, name)
	}
	return names, nil
}

// lockMember takes a member's device run lock for the rest of the run: nil, or the member's answer. Custody answers first.
func (b *Broker) lockMember(ctx context.Context, name string) map[string]any {
	b.mu.Lock()
	_, held := b.memberLocks[name]
	b.mu.Unlock()
	if name == b.opts.Device || held {
		return nil
	}
	if refused, ok := b.opts.Caller.Call(ctx, []string{"--json", "--device", name, "status"}, CallOptions{MaxSeconds: custodyProbeS}).(map[string]any); ok && refused["error"] == "permission" {
		return merged(map[string]any{"ok": false}, pick(refused, append(wayKeys(), "error", "message", "refused_by")...))
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if _, held := b.memberLocks[name]; held {
		return nil
	}
	if b.closed {
		return map[string]any{"ok": false, "error": "run-stopped", "message": "the run is over"}
	}
	lockPath, info := statelayout.ScriptLock(b.opts.State, name)
	fd := tryLock(lockPath)
	if fd < 0 {
		holder := readHolder(info)
		if holder != nil && holder.Session == b.opts.Session {
			return BusyResult(name, &Busy{Holder: holder}, b.opts.Session)
		}
		return map[string]any{"ok": false, "error": "busy", "device": name, "message": fmt.Sprintf("device %s is busy: another run holds it", name)}
	}
	b.memberLocks[name] = holdDevice(fd, -1, info, b.opts.RunID, b.opts.Session)
	return nil
}

func (b *Broker) unlockMember(name string) {
	b.mu.Lock()
	var locks *Locks
	if b.memberCalls[name] == 0 {
		locks = b.memberLocks[name]
		delete(b.memberLocks, name)
	}
	b.mu.Unlock()
	if locks != nil {
		locks.Release()
	}
}

// groupSlot takes one of the account's groupSlots member-call slots, until the deadline: its fd, or -1.
func (b *Broker) groupSlot(ctx context.Context) int {
	slot := -1
	_ = sampler.Until(ctx, sampler.Retry, 50*time.Millisecond, func(context.Context) (bool, error) {
		for k := range groupSlots {
			if fd := tryLock(filepath.Join(b.opts.State, fmt.Sprintf("group-slot-%d.lock", k))); fd >= 0 {
				slot = fd
				return true, nil
			}
		}
		b.mu.Lock()
		closed := b.closed
		b.mu.Unlock()
		return closed || !b.opts.Deadline.IsZero() && !time.Now().Before(b.opts.Deadline), nil
	})
	return slot
}

// crashed is a member call that panicked, as its reply: the run's first failure (internal), and the stream closes after this reply.
func (b *Broker) crashed(path, name string, recovered any) map[string]any {
	message := panicked(recovered)
	b.record(nil, 0, map[string]any{"call": map[string]any{"verb": clipRunes(path, 40), "target": name, "ms": 0, "settled": nil, "ok": false},
		"error": "internal", "message": message}, true)
	b.mu.Lock()
	b.hangup = true
	b.mu.Unlock()
	return map[string]any{"ok": false, "error": "internal", "device": name, "message": message}
}

// memberCall is one member's call: its group slot is freed and its count dropped however the call ends, a panic too, so the
// run's teardown still releases the member's lock.
func (b *Broker) memberCall(ctx context.Context, name string, slot int, c *call, request map[string]any) map[string]any {
	b.mu.Lock()
	b.memberCalls[name]++
	b.mu.Unlock()
	defer func() {
		if slot >= 0 {
			_ = unix.Close(slot)
		}
		b.mu.Lock()
		b.memberCalls[name]--
		b.mu.Unlock()
	}()
	return b.handle(ctx, request, c)
}

// groupCall runs the typed call on every member, at most groupSlots of the account's at once, each a call of its own.
func (b *Broker) groupCall(ctx context.Context, path string, options any, names []string) map[string]any {
	member := func(name string) map[string]any {
		var outside error
		if b.scoped && b.opts.Token != nil {
			if _, err := runpolicy.DeviceFor(b.opts.Token, devicePtr(name)); err != nil {
				outside = err
			}
		}
		slot := -1
		if outside == nil {
			if busy := b.lockMember(ctx, name); busy != nil {
				return busy
			}
			if slot = b.groupSlot(ctx); slot < 0 {
				return map[string]any{"ok": false, "error": "busy", "device": name, "message": "the account's group calls stayed busy until the run's deadline"}
			}
		}
		c := &call{outside: outside}
		if name != b.opts.Device {
			c.device, c.member = name, name
		}
		reply := b.memberCall(ctx, name, slot, c, map[string]any{"op": "device", "args": map[string]any{"path": path, "options": runjson.Clone(options)}})
		b.mu.Lock()
		over := b.closed
		b.mu.Unlock()
		if name != b.opts.Device && (over || reply["error"] == "permission" || reply["error"] == "scope" || reply["error"] == "usage") {
			b.unlockMember(name)
		}
		b.cleanNext(reply)
		return reply
	}
	replies := make([]map[string]any, len(names))
	work := make(chan int)
	var wg sync.WaitGroup
	answer := func(i int) {
		defer func() { // a panic in a member's call fails the run, never the process
			if recovered := recover(); recovered != nil {
				replies[i] = b.crashed(path, names[i], recovered)
			}
		}()
		replies[i] = member(names[i])
	}
	for range min(groupSlots, len(names)) {
		wg.Go(func() {
			for i := range work {
				answer(i)
			}
		})
	}
	for i := range names {
		work <- i
	}
	close(work)
	wg.Wait()
	rows := make([]any, len(names))
	failed := []any{}
	for i, name := range names {
		row := map[string]any{"device": name}
		for k, v := range replies[i] {
			if k != "device" {
				row[k] = v
			}
		}
		rows[i] = row
		if !runjson.Truthy(row["ok"]) {
			failed = append(failed, name)
		}
	}
	return map[string]any{"ok": len(failed) == 0, "failed": failed, "devices": rows}
}

// eachRun is a running call that the front does outside this run: `frostline _each` or `frostline _review`, in its own process group.
type eachRun struct{ cmd *exec.Cmd }

// eachCall is fl.each: the Go front fans out (`frostline _each`: one `frostline run` per device, as this caller).
func (b *Broker) eachCall(ctx context.Context, raw any) (map[string]any, error) {
	args, ok := raw.(map[string]any)
	if b.opts.Token != nil || b.opts.Each || !ok {
		return nil, refuse("fl.each runs from a script of your own session: not inside fl.each or a run on several devices, and not under a token")
	}
	if !onlyKeys(args, "devices", "source", "args", "timeout") {
		return nil, refuse("fl.each takes devices, fn and {args, timeout}")
	}
	names, err := b.groupNames(args["devices"])
	if err != nil {
		return nil, err
	}
	lent := []any{} // a list, never null, as frostline_run.py sent it
	b.mu.Lock()
	for _, name := range names {
		if _, held := b.memberLocks[name]; name == b.opts.Device || held {
			lent = append(lent, name)
		}
	}
	callsEach := (b.opts.MaxCalls - b.calls) / len(names)
	b.mu.Unlock()
	var nonce [10]byte
	_, _ = rand.Read(nonce[:])
	timeout := 0.0
	if !b.opts.Deadline.IsZero() {
		timeout = time.Until(b.opts.Deadline).Seconds()
	}
	request := map[string]any{"devices": names, "source": args["source"], "args": args["args"], "timeout": args["timeout"], "lent": lent,
		"nonce": hex.EncodeToString(nonce[:]), "timeout_s": timeout, "calls_each": callsEach, "check": b.opts.Check, "begun": b.begunOn(names)}
	defer func() {
		for _, name := range lent {
			_ = os.Remove(filepath.Join(b.opts.State, "run-dev-"+DeviceKey(name.(string))+".lend")) //nolint:forcetypeassert // names are strings
		}
	}()
	for _, name := range lent {
		record := runjson.Encode(map[string]any{"run_id": request["nonce"], "pid": os.Getpid(), "started": float64(time.Now().UnixNano()) / 1e9})
		_ = writeRecord(filepath.Join(b.opts.State, "run-dev-"+DeviceKey(name.(string))+".lend"), record) //nolint:forcetypeassert // names are strings
	}
	reply, err := b.outside(ctx, "fl.each", "_each", "its rows", request, time.Duration((timeout+60)*float64(time.Second)))
	if err != nil {
		return nil, err
	}
	calls, _ := runjson.Int(reply["calls"])
	delete(reply, "calls")
	b.mu.Lock()
	b.calls += int(calls)
	b.mu.Unlock()
	begun, _ := reply["begun"].([]any)
	delete(reply, "begun")
	for _, name := range begun {
		b.begin(runjson.Text(name))
	}
	images, _ := reply["images"].([]any)
	delete(reply, "images")
	for _, raw := range images {
		image, _ := raw.(map[string]any)
		b.captureImage(nil, image["data"], "fl.each on "+pyStr(image["device"]), nativeImageBytes)
	}
	return reply, nil
}

// outside has the front answer one call outside this run, as this caller: the request on its stdin, the reply its last line.
func (b *Broker) outside(ctx context.Context, name, word, what string, request map[string]any, limit time.Duration) (map[string]any, error) {
	// its own process group, which stopEach kills whole; the deadline below bounds it, not this context
	command := exec.CommandContext(context.WithoutCancel(ctx), b.opts.Front, word) // #nosec G204 -- the kit's own front, one of its fixed words
	// the run's environment, never this process's: in `frostline mcp` that names no session or another, and each child run's
	// calls would reach the core as no session's or that one's, past custody
	command.Env = append([]string{}, b.opts.Environ...)
	command.Stdin = strings.NewReader(string(runjson.Encode(request)))
	var out strings.Builder
	command.Stdout = &out
	command.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	b.mu.Lock()
	if b.closed {
		b.mu.Unlock()
		return nil, refuse("the run is over")
	}
	if err := command.Start(); err != nil {
		b.mu.Unlock()
		return nil, refuse("%s ended without %s (%s)", name, what, "OSError")
	}
	b.each = &eachRun{cmd: command}
	b.mu.Unlock()
	done := make(chan error, 1)
	go func() { done <- command.Wait() }()
	bounded, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	select {
	case <-done:
	case <-bounded.Done():
		b.stopEach()
		<-done
		if ctx.Err() == nil {
			return nil, refuse("%s ended without %s (%s)", name, what, "TimeoutExpired")
		}
	}
	b.mu.Lock()
	b.each = nil
	b.mu.Unlock()
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	reply, ok := runjson.DecodeObject([]byte(lines[len(lines)-1]))
	if !ok {
		return nil, refuse("%s ended without %s (%s)", name, what, "IndexError")
	}
	return reply, nil
}

// reviewCall is review.compare and review.flow: the front reads the recordings, or plays the steps on a phone of the review's own as a
// job that outlives this run (cli/reviewflow).
func (b *Broker) reviewCall(ctx context.Context, raw any) (map[string]any, error) {
	args, ok := raw.(map[string]any)
	action, _ := args["action"].(string)
	name := "review." + action
	switch {
	case !ok || action != "compare" && action != "flow":
		return nil, malformed("expected compare or flow and its arguments")
	case b.opts.Token != nil || b.opts.Each:
		return nil, refuse("%s runs from a script of your own session: not inside fl.each or a run on several devices, and not under a token", name)
	case !onlyKeys(args, "action", "name", "source", "before_app", "after_app", "before", "after", "meant", "times", "wait", "dark", "large_text", "image", "still"):
		return nil, refuse("%s was given something it does not take", name)
	}
	left := 600.0
	if !b.opts.Deadline.IsZero() {
		left = time.Until(b.opts.Deadline).Seconds()
	}
	request := make(map[string]any, len(args))
	for key, value := range args {
		if value != nil {
			request[key] = value
		}
	}
	if asked, isNumber := runjson.Number(args["wait"]); isNumber && asked < left {
		left = asked
	}
	request["wait"] = left
	reply, err := b.outside(ctx, name, "_review", "an answer", request, time.Duration((left+30)*float64(time.Second)))
	if err != nil {
		return nil, err
	}
	images, _ := reply["images"].([]any)
	delete(reply, "images")
	for _, raw := range images {
		image, _ := raw.(map[string]any)
		b.captureImage(nil, image["data"], pyStr(image["label"]), nativeImageBytes)
	}
	return reply, nil
}

// stopEach kills the process group of a running call outside: `_each` and its child runs' launchers, or the `_review` that waits for a
// job. The job itself goes on.
func (b *Broker) stopEach() {
	b.mu.Lock()
	run := b.each
	b.each = nil
	b.mu.Unlock()
	if run != nil && run.cmd.Process != nil {
		_ = syscall.Kill(-run.cmd.Process.Pid, syscall.SIGKILL)
	}
}
