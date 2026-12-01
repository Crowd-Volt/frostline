package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/service"
	"os"
	"path"
	"regexp"
	"slices"
	"strings"

	"frostline/domain/logs"
	"frostline/domain/model"
	"frostline/domain/redact"
	"frostline/ports"
)

// internalRun says a run is one of the kit's own launches, which is no run of the caller's.
func internalRun(name string) bool {
	for _, prefix := range [...]string{"prewarm-", "bgcache-", "prewarm-order-", "lsprep-", "cache-"} {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	return false
}

// helperProbes is how many of a launch's helper logs one call opens to see which have bytes.
const helperProbes = 64

// serviceName is the shape of a service's name: notifyd, tccd.
var serviceName = regexp.MustCompile(`^[A-Za-z0-9_.+-]{1,120}$`)

// lookup is a refusal of a run read that names what there is instead: a LookupError of frostline_runs.
type lookup struct {
	extra   *object
	message string
	next    string
}

func (l *lookup) failure() *service.Failure {
	f := fail("not-found", l.message).With("next", encode(l.next))
	for _, key := range l.extra.keys {
		f.Set(key, encode(l.extra.values[key]))
	}
	return f
}

// runsDir is the folder of the box's run records.
func (l *logsCall) runsDir() string { return path.Join(l.Logs.StateDir(), "runs") }

// storedSessions are the stored session records by key, parsed; a record that is not an object is left out. With a needle, only the
// records whose text holds it are parsed: a record names its run in full, so the others cannot be the one asked for, and a box
// that has kept many sessions does not pay to read them all.
func (l *logsCall) storedSessions(ctx context.Context, needle string) (keys []string, records map[string]*record, f *service.Failure) {
	raw, err := l.Logs.Sessions(ctx)
	if err != nil {
		return nil, nil, fail("device-failed", "the session records could not be read; nothing was done")
	}
	records = map[string]*record{}
	for key, doc := range raw {
		if needle != "" && !bytes.Contains(doc, []byte(needle)) {
			continue
		}
		if rec := parseRecord(doc); rec != nil {
			records[key] = rec
			keys = append(keys, key)
		}
	}
	slices.Sort(keys)
	return keys, records, nil
}

// storedRecordOf is the stored session record that still names the run, nil when the store has none. The store is the only authority
// for which folders a run's logs are in: the session.json a run folder keeps is a copy, and no read goes by it.
func storedRecordOf(run string, keys []string, records map[string]*record) *record {
	for _, key := range keys {
		if candidate := records[key]; candidate != nil && strings.TrimRight(candidate.Run, "/") == run {
			return candidate
		}
	}
	return nil
}

// runSource is frostline_core._run_source: the session record the run belongs to, and the device it was on. The store keeps one
// session record per device, so for a run that is no longer its device's last it answers with the launch it recorded beside the
// run's owner: an ended session of that run alone, on the recorded device, with the app's logs and no live folders.
func (l *logsCall) runSource(ctx context.Context, name string, current *record) (saved *record, device string, f *service.Failure) {
	keys, records, f := l.storedSessions(ctx, name)
	if f != nil {
		return nil, "", f
	}
	actual := path.Join(l.runsDir(), name)
	if current != nil && path.Clean(current.Run) == actual {
		saved = current
	} else {
		saved = storedRecordOf(actual, keys, records)
	}
	if saved != nil && path.Clean(saved.Run) != actual {
		saved = nil
	}
	if saved == nil {
		kept, found, err := l.Logs.RunLaunch(ctx, name)
		if err != nil {
			return nil, "", fail("device-failed", "the run's launch record could not be read; nothing was done")
		}
		if found {
			saved = &record{Run: actual, AppRun: kept.AppRun, Device: kept.Device, State: "ended"}
		}
	}
	if saved != nil {
		device = saved.Device
	}
	if device == "" && saved != nil {
		for _, key := range keys {
			if rec := records[key]; key != ports.SoloSession && rec != nil && strings.TrimRight(rec.Run, "/") == actual {
				device = key
				break
			}
		}
	}
	if device == "" {
		device = "solo"
	}
	return saved, device, nil
}

// runIsDir says run, a path a session record names, is a folder of the box's runs.
func (l *logsCall) runIsDir(ctx context.Context, run string) bool {
	if run == "" || path.Dir(path.Clean(run)) != l.runsDir() {
		return false
	}
	ok, err := l.Logs.RunExists(ctx, path.Base(run))
	return err == nil && ok
}

// newestRun is the newest run record that is not the kit's own launch and that the caller may read: a member's implicit "last" never
// lands on a run that was only shared with them.
func (l *logsCall) newestRun(ctx context.Context, current *record) (string, *service.Failure) {
	runs, err := l.Logs.Runs(ctx)
	if err != nil {
		return "", fail("device-failed", "the run records could not be listed; nothing was done")
	}
	for _, r := range runs {
		if internalRun(r.Name) {
			continue
		}
		if l.who.Team && l.who.Account != "" {
			owner, ownerErr := l.runOwner(ctx, path.Join(l.runsDir(), r.Name))
			if ownerErr != nil {
				return "", fail("device-failed", "the run's owner record could not be read; nothing was done")
			}
			if owner != l.who.Account {
				continue
			}
			_, device, f := l.runSource(ctx, r.Name, current)
			if f != nil {
				return "", f
			}
			if f := l.gate(ctx, device, &record{Run: path.Join(l.runsDir(), r.Name)}); f != nil {
				if !f.Denied() {
					return "", f
				}
				continue
			}
		}
		return r.Name, nil
	}
	return "", nil
}

// runArg is frostline_core._run_arg: the run folder a --run means, and the session record it belongs to.
func (l *logsCall) runArg(ctx context.Context, name string) (run string, saved *record, f *service.Failure) {
	current, _, f := l.currentSession(ctx)
	if f != nil {
		return "", nil, f
	}
	named := name != "" && name != "last"
	how := "no run records yet"
	if !named && l.who.Team {
		how = "no run records of yours yet"
	}
	switch {
	case !named:
		if current != nil && l.runIsDir(ctx, current.Run) && !internalRun(path.Base(current.Run)) {
			if l.who.Team {
				_, device, sourceFailure := l.runSource(ctx, path.Base(current.Run), current)
				if sourceFailure != nil {
					return "", nil, sourceFailure
				}
				if gateFailure := l.gate(ctx, device, &record{Run: path.Clean(current.Run)}); gateFailure != nil {
					if !gateFailure.Denied() {
						return "", nil, gateFailure
					}
					break // the device's own last run is not the caller's to read: the newest of theirs is
				}
			}
			run, how = path.Base(current.Run), "this device's last session"
			break
		}
	default:
		how = "no run named " + name
		// a relative name is a name beneath the runs folder, an absolute one a path to a folder directly in it, either way as written
		// and cleaned: a name that leaves the folder, or is the folder itself, names no run
		target := name
		if !path.IsAbs(target) {
			target = path.Join(l.runsDir(), target)
		}
		target = path.Clean(target)
		if base := path.Base(target); path.Dir(target) == l.runsDir() && base != "." && base != ".." {
			if ok, err := l.Logs.RunExists(ctx, base); err == nil && ok {
				run, how = base, "named"
			}
		}
	}
	if run == "" && !named {
		newest, listFailure := l.newestRun(ctx, current)
		if listFailure != nil {
			return "", nil, listFailure
		}
		switch {
		case newest == "":
		case l.cmdDevice() != "":
			// another session's run is never read under "last": a named device's last run is its own, and with none the answer says
			// which run is the newest on the box and how to read it on purpose (a failed launch writes no session record, so the
			// device's last run can be older than the attempt)
			whose := "the newest run on this box is " + newest + ", which may belong to another session"
			if l.who.Team && l.who.Account != "" {
				whose = "your newest run is " + newest // a team member is only ever offered their own runs
			}
			return "", nil, fail("not-found", fmt.Sprintf("device %s has no run record of its own to read as its last run; %s", l.cmdDevice(), whose)).With("newest_run", encode(newest)).With("next", encode("frostline logs --run "+newest+"   (to read that run), or frostline run list"))
		default:
			run, how = newest, "the newest run record"
		}
	}
	if run == "" {
		return "", nil, fail("not-found", how).With("next", encode("frostline run list"))
	}
	saved, device, f := l.runSource(ctx, run, current)
	if f != nil {
		return "", nil, f
	}
	if gateFailure := l.gate(ctx, device, &record{Run: path.Join(l.runsDir(), run)}); gateFailure != nil {
		if !gateFailure.Denied() {
			return "", nil, gateFailure
		}
		if named && l.who.Team && l.who.Account != "" {
			// a run the caller cannot read answers exactly as a run that does not exist: a guessed name confirms nothing
			return "", nil, fail("not-found", "no run named "+name).With("next", encode("frostline run list"))
		}
		return "", nil, gateFailure
	}
	return run, saved, nil
}

// svcLog is where one service's log is.
type svcLog struct {
	dir  model.GuestPath
	name string
}

// services is frostline_runs.services: the device's service logs a run has. A live device's file wins (it is listed last), and a
// launch helper that failed has its log in the app run.
func (l *logsCall) services(ctx context.Context, framesLogs, frames, appRun model.GuestPath) map[string]svcLog {
	out := map[string]svcLog{}
	if !appRun.IsZero() {
		entries, _ := l.Logs.Entries(ctx, appRun)
		probes := 0
		for _, e := range entries {
			stem, ok := strings.CutSuffix(e.Name, ".stderr")
			if !ok || !e.Regular || e.Name == "stderr.log" || e.Name == "app.stderr" || !serviceName.MatchString(stem) {
				continue
			}
			if probes++; probes > helperProbes {
				break // a folder the guest filled with log names costs a bounded number of opens
			}
			if f, err := l.Logs.Open(ctx, appRun, e.Name); err == nil {
				if f.Size() != 0 {
					out[stem] = svcLog{appRun, e.Name}
				}
				_ = f.Close()
			}
		}
	}
	for _, dir := range []model.GuestPath{framesLogs, frames} {
		if dir.IsZero() {
			continue
		}
		entries, _ := l.Logs.Entries(ctx, dir)
		for _, e := range entries {
			if stem, ok := strings.CutSuffix(e.Name, ".stderr"); ok && e.Regular && serviceName.MatchString(stem) {
				out[stem] = svcLog{dir, e.Name}
			}
		}
	}
	return out
}

func sortedNames[V any](m map[string]V) []string {
	names := make([]string, 0, len(m))
	for name := range m {
		names = append(names, name)
	}
	slices.Sort(names)
	return names
}

// ofRun is `logs --run`: the logs of one run (the app's stderr or stdout, the launcher's, or a service's), read through the same
// grant check as the live logs.
func (l *logsCall) ofRun(ctx context.Context) (*object, *service.Failure) {
	a := l.args
	name := deref(a.Run)
	if name == "" {
		name = "last"
	}
	run, s, f := l.runArg(ctx, name)
	if f != nil {
		return nil, f
	}
	source := "native"
	switch {
	case flag(a.Launcher):
		source = "launcher"
	case flag(a.AppStdout):
		source = "app-stdout"
	}
	if flag(a.Js) {
		return nil, fail("usage", "the JS console lives on the running device: frostline logs --js (without --run)").With("next", encode("frostline logs --run "+run+" --native   (the app process stderr of that run)"))
	}
	out, miss, f := l.runLogs(ctx, run, s, source)
	if f != nil {
		return nil, f
	}
	if miss != nil {
		return nil, miss.failure()
	}
	id := ""
	if s != nil {
		id = s.ID
	}
	return out.set("read_source", logSource(path.Join(l.runsDir(), run), id)), nil
}

// runLogs is frostline_runs.logs.
func (l *logsCall) runLogs(ctx context.Context, run string, s *record, source string) (*object, *lookup, *service.Failure) {
	a := l.args
	runDir := path.Join(l.runsDir(), run)
	var frames, appRun model.GuestPath
	if s != nil {
		appRun = s.AppRun
		if s.State != "ended" && s.State != "failed" {
			frames = s.Frames
		}
	}
	var listed map[string]svcLog
	sv := func() map[string]svcLog { // only a service read and a refusal name the services: a read of the app's log does not list them
		if listed == nil {
			listed = l.services(ctx, model.NewGuestPath(path.Join(runDir, "frames-logs")), frames, appRun)
		}
		return listed
	}
	secrets := l.Logs.Secrets()
	scrub := func(b []byte) []byte { return redact.Scrub(b, secrets, false) }
	var drop func(string) bool
	if deref(a.Grep) == "" && !flag(a.All) {
		drop = logs.RuntimeLine
	}
	read := readOpts{tail: valueOf(a.Tail), head: valueOf(a.Head), grep: deref(a.Grep), scrub: scrub}
	if a.Service != nil {
		return l.serviceLog(ctx, run, *a.Service, sv(), &read)
	}
	table := map[string]svcLog{}
	if !appRun.IsZero() {
		table["native"], table["app-stdout"] = svcLog{appRun, "stderr.log"}, svcLog{appRun, "stdout.log"}
	}
	table["launcher"] = svcLog{model.NewGuestPath(runDir), "run-sh.log"}
	var have []string
	refused := false
	for _, key := range sortedNames(table) {
		f, err := l.Logs.Open(ctx, table[key].dir, table[key].name)
		switch {
		case err == nil:
			have = append(have, key)
			_ = f.Close()
		case key == source && !errors.Is(err, os.ErrNotExist):
			refused = true // there is a file, and it is not one to read
		}
	}
	if refused {
		return nil, nil, fail("permission", "could not safely open device log")
	}
	chosen, ok := table[source]
	if !ok || !slices.Contains(have, source) {
		why := fmt.Sprintf("run %s has no %s log", run, source)
		if s == nil && source != "launcher" {
			why = fmt.Sprintf("run %s has no session record, so its app log cannot be located", run)
		}
		next := fmt.Sprintf("frostline run show %s   (what this run kept)", run)
		if slices.Contains(have, "launcher") {
			next = fmt.Sprintf("frostline logs --run %s --launcher   (what the launcher wrote)", run)
		}
		extra := newObject().set("have", nonNil(have)).set("services", nonNil(sortedNames(sv())))
		return nil, &lookup{message: why, next: next, extra: extra}, nil
	}
	if source == "native" {
		read.drop = drop
	}
	out, _, f := l.readOne(ctx, chosen, &read)
	if f != nil {
		return nil, nil, f
	}
	if out == nil { // it was there a moment ago
		return nil, &lookup{message: fmt.Sprintf("run %s has no %s log", run, source), next: fmt.Sprintf("frostline run show %s   (what this run kept)", run),
			extra: newObject().set("have", nonNil(have)).set("services", nonNil(sortedNames(sv())))}, nil
	}
	return out.set("ok", true).set("run", run).set("source", source), nil, nil
}

func nonNil(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}

func valueOf(p *int64) int64 {
	if p == nil {
		return 0
	}
	return *p
}

// serviceLog reads one service's log of a run, or lists the services the run has.
func (l *logsCall) serviceLog(ctx context.Context, run, service string, sv map[string]svcLog, read *readOpts) (*object, *lookup, *service.Failure) {
	if service == "list" {
		out := newObject().set("ok", true).set("run", run).set("source", "services").set("services", nonNil(sortedNames(sv)))
		if len(sv) == 0 {
			out.set("note", "this run kept no service logs (the device is down and its kit does not copy frames/*.stderr into the run record)")
		}
		return out, nil, nil
	}
	list := fmt.Sprintf("frostline logs --run %s --service list", run)
	if !serviceName.MatchString(service) {
		return nil, &lookup{message: "service names are plain names like notifyd or tccd", next: list, extra: newObject()}, nil
	}
	svc, ok := sv[service]
	if !ok {
		return nil, &lookup{message: fmt.Sprintf("run %s has no log of service %s", run, service), next: list + "   (the services it has)",
			extra: newObject().set("services", nonNil(sortedNames(sv)))}, nil
	}
	out, lines, f := l.readOne(ctx, svc, read)
	if f != nil {
		return nil, nil, f
	}
	if out == nil {
		return nil, &lookup{message: fmt.Sprintf("run %s has no log of service %s", run, service), next: list + "   (the services it has)",
			extra: newObject().set("services", nonNil(sortedNames(sv)))}, nil
	}
	// the supervisor's copy keeps head and tail of a file that outgrew its cap
	more, moreLines, f := l.readOne(ctx, svcLog{svc.dir, svc.name + ".tail"}, &readOpts{tail: read.tail, grep: read.grep, scrub: read.scrub, optional: true})
	if f != nil {
		return nil, nil, f
	}
	if more != nil {
		keep := read.tail
		if keep == 0 {
			keep = logs.TailDefault
		}
		joined := append(slices.Clone(lines), moreLines...)
		if int64(len(joined)) > keep {
			joined = joined[int64(len(joined))-keep:]
		}
		out.set("lines", nonNil(joined)).set("count", len(joined)).set("truncated", true)
	}
	return out.set("ok", true).set("run", run).set("source", "service").set("service", service), nil, nil
}

// readOpts says how one log of a run is read.
type readOpts struct {
	scrub func([]byte) []byte
	drop  func(string) bool
	grep  string
	tail  int64
	head  int64
	// optional says a log that cannot be opened for any reason is no log (the supervisor's copy of a service's log).
	optional bool
}

// readOne is frostline_runs.read_log over one log: its lines scrubbed, newest last, and how it was read. A log that is not there is
// a nil answer with no failure (the .tail copy often is not).
func (l *logsCall) readOne(ctx context.Context, at svcLog, o *readOpts) (*object, []string, *service.Failure) {
	file, err := l.Logs.Open(ctx, at.dir, at.name)
	if errors.Is(err, os.ErrNotExist) || err != nil && o.optional {
		return nil, nil, nil
	}
	if err != nil {
		return nil, nil, fail("permission", "could not safely open device log")
	}
	defer func() { _ = file.Close() }()
	var rx *regexp.Regexp
	if o.grep != "" {
		if rx, err = logs.Compile(o.grep); err != nil {
			return nil, nil, patternFailure(err)
		}
	}
	got, err := logs.ReadRun(file, &logs.RunRead{Grep: rx, Scrub: o.scrub, Drop: o.drop, Over: l.over(ctx), Tail: o.tail, Head: o.head})
	if err != nil {
		return nil, nil, fail("device-failed", "the log could not be read")
	}
	out := newObject().set("path", l.Logs.Where(at.dir, at.name)).set("size", got.Size).set("count", len(got.Lines)).set("truncated", got.Cut).
		set("lines", nonNil(got.Lines))
	if rx != nil {
		// lab 5: "truncated: true" with 51 lines did not say whether 51 was all. matches = every matching line in the part that was
		// read; not_shown = the ones beyond --tail / --head; truncated now only means the file was not read whole.
		shown := int64(len(got.Lines))
		notShown := max(0, got.Matches-shown)
		order, flagName, otherName, cut, side := "last", "tail", "head", "first", "last"
		if o.head != 0 {
			order, flagName, otherName, cut, side = "first", "head", "tail", "last", "first"
		}
		out.set("matches", got.Matches).set("not_shown", notShown).set("order", order).set("pattern", logs.Dialect)
		if notShown != 0 {
			out.set("next", fmt.Sprintf("--%s %d shows them all; --%s N shows the %s ones", flagName, got.Matches, otherName, cut))
		}
		if shown == 0 && strings.Contains(o.grep, `\|`) {
			out.set("note", literalBarNote)
		}
		if got.Cut {
			note := ""
			if prior, ok := stringField(out, "note"); ok {
				note = prior + "; "
			}
			out.set("note", note+fmt.Sprintf("the file was not searched whole (%d MiB or %d s limit): the %s part was read", logs.GrepBytes>>20,
				int(logs.GrepSeconds), side))
		}
	}
	if got.Hidden != 0 {
		out.set("runtime_lines_hidden", got.Hidden).set("note", fmt.Sprintf(
			"%d runtime lines (frostline-*, linux-display, darling: and their dumps) were skipped: --all shows them, --grep RE searches them", got.Hidden))
	}
	return out, got.Lines, nil
}

// stringField is the string a key of an answer holds.
func stringField(o *object, key string) (string, bool) {
	if o == nil {
		return "", false
	}
	var s string
	if raw, ok := o.values[key]; ok && json.Unmarshal(raw, &s) == nil {
		return s, true
	}
	return "", false
}
