package autopsy

import (
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"
)

// A session outlives its app: an app that ended is started again in it (`relaunch`, each launchApp of a flow), so one run can hold
// several deaths. The verdict is about the last of them. What the logs say of the others is taken out of its way before it is made,
// and they are named as earlier: a crash that wrote nothing (a stack that ran out) was told with the place of the crash before it.

// earlierCap bounds the earlier deaths a verdict lists, the latest kept; `processes` has them all.
const earlierCap = 8

// appDeath is one end of the app in a session: what the logs hold of the process, and the supervisor's record of its exit.
type appDeath struct {
	proc   *appProc // nil when no log that was read names the process
	record *Obj     // the session's app_exit when it is of this process
	pid    int64
}

// lastDeath is the death a verdict is about in a session that started its app more than once.
type lastDeath struct {
	appDeath
	later   *appProc // the app's last start, when it came after this death
	earlier []appDeath
	bootAt  float64 // when the clock of the logs' stamps read zero, in seconds since 1970; 0 when nothing says it
}

// lastDeathOf finds the last death of the app, or nil: a session with one start of its app says it all without this. The logs are the
// app's to write; the supervisor's record is not, and it can name a process that no log which was read holds.
func (e *evidence) lastDeathOf(sess *Obj) *lastDeath {
	launched := 0
	for _, p := range e.procs {
		if p.launched {
			launched++
		}
	}
	record, recorded := recordedExit(sess)
	if launched == 0 || launched == 1 && (recorded == 0 || e.procByPID[recorded] != nil) {
		return nil
	}
	next := startedAfter(sess, recorded)
	var ends []appDeath
	placed := recorded == 0
	for _, p := range e.procs {
		if !placed && next != 0 && p.pid == next && e.procByPID[recorded] == nil { // the record's process came before this one
			ends, placed = append(ends, appDeath{pid: recorded, record: record}), true
		}
		d := appDeath{pid: p.pid, proc: p}
		if p.pid == recorded {
			d.record, placed = record, true
		}
		if p.failed() || d.record != nil && (recordFailed(record) || next == 0 && p.end == "" && !recordSays(record)) {
			ends = append(ends, d)
		}
	}
	if !placed && (recordFailed(record) || !recordSays(record)) {
		ends = append(ends, appDeath{pid: recorded, record: record})
	}
	// a SIGKILL right before the next start is most likely that relaunch's own when no record says so: told only when there is no other
	if other := slices.DeleteFunc(slices.Clone(ends), func(d appDeath) bool { return d.proc != nil && d.proc.unsure }); len(other) != 0 {
		ends = other
	}
	if len(ends) == 0 {
		return nil
	}
	l := &lastDeath{appDeath: ends[len(ends)-1], bootAt: e.bootTime(sess, record, recorded)}
	for _, d := range ends[:len(ends)-1] {
		if d.proc == nil || !d.proc.unsure {
			l.earlier = append(l.earlier, d)
		}
	}
	if newest := e.procs[len(e.procs)-1]; l.proc != nil && newest != l.proc {
		l.later = newest
	}
	return l
}

// recordedExit is the session's app_exit and the process it names, 0 when there is none that the supervisor verified.
func recordedExit(sess *Obj) (*Obj, int64) {
	record, ok := sess.Get("app_exit").(*Obj)
	if !ok || record.Get("verified") != true {
		return nil, 0
	}
	pid, _ := record.Get("pid").(int64)
	return record, pid
}

// recordFailed and recordSays are whether a record of an exit says that the app ended badly, and whether it says how it ended at all.
func recordFailed(record *Obj) bool {
	return record != nil && (truthy(record.Get("exit_signal")) || !isNoneOrZero(record.Get("exit_status")))
}

func recordSays(record *Obj) bool {
	return record != nil && (truthy(record.Get("exit_signal")) || record.Get("exit_status") != nil)
}

// startedAfter is the process a relaunch started in the place of pid, 0 when pid was the session's last.
func startedAfter(sess *Obj, pid int64) int64 {
	if pid == 0 {
		return 0
	}
	rows, _ := sess.Get("relaunches").([]value)
	for _, row := range rows {
		from, _ := asObj(row).Get("from_pid").(int64)
		if next, _ := asObj(row).Get("pid").(int64); from == pid && next != pid {
			return next
		}
	}
	return 0
}

// bootTime reads the stamps of the logs (microseconds of the host's clock since its start) as times of day: the supervisor saw the
// recorded process gone at a time it wrote down, within a second of the stamp of its end. 0 on a device whose clock runs slower.
func (e *evidence) bootTime(sess, record *Obj, pid int64) float64 {
	p := e.procByPID[pid]
	seen, ok := seenAt(record)
	if p == nil || p.endStamp == 0 || !ok || truthy(asObj(sess.Get("time_scale")).Get("n")) && asObj(sess.Get("time_scale")).Get("n") != int64(1) {
		return 0
	}
	return seen - float64(p.endStamp)/1e6
}

func seenAt(record *Obj) (float64, bool) {
	if record == nil {
		return 0, false
	}
	text, _ := record.Get("observed_at").(string)
	at, err := time.Parse("2006-01-02T15:04:05Z", text)
	return float64(at.Unix()), err == nil
}

// at is when a death was, as the answer shows it: nil when nothing says it.
func (l *lastDeath) at(d *appDeath) value {
	if seen, ok := seenAt(d.record); ok {
		return isoTime(seen)
	}
	if d.proc == nil || d.proc.endStamp == 0 || l.bootAt == 0 {
		return nil
	}
	return isoTime(math.Round(l.bootAt + float64(d.proc.endStamp)/1e6))
}

// only leaves the verdict what the logs say of this death. A line belongs to the process it names, when that is one of the app's, and
// else to the start of the app that came last before it in the same log; a line that neither tells is not said to be this death's.
func (e *evidence) only(l *lastDeath) {
	if l == nil {
		return
	}
	mine := func(pid int64, file string, line int) bool {
		if pid == 0 || e.procByPID[pid] == nil {
			pid = 0
			at := -1
			for _, p := range e.procs {
				if p.launched && p.file == file && p.line <= line && p.line > at {
					pid, at = p.pid, p.line
				}
			}
		}
		return pid == l.pid
	}
	keep(&e.nativeFaults, func(x *nativeFault) bool {
		return mine(x.pid, x.file, x.line) || !x.hasPID && x.tid == strconv.FormatInt(l.pid, 10) // the main thread's number is its process's
	})
	keep(&e.aborts, func(x *abortEvent) bool { return mine(x.pid, x.file, x.line) })
	keep(&e.abortReasons, func(x *abortReason) bool { return mine(0, x.file, x.line) })
	keep(&e.exits, func(x *exitEvent) bool { return mine(x.pid, x.file, x.line) })
	keep(&e.stageExits, func(x *exitEvent) bool { return mine(0, x.file, x.line) })
	keep(&e.fatals, func(x *fatalLine) bool { return mine(0, x.file, x.line) })
	keep(&e.traces, func(x *traceCrash) bool {
		pid, _ := x.process.Get("pid").(int64)
		return mine(pid, x.file, x.line)
	})
}

func keep[T any](list *[]T, wanted func(T) bool) {
	*list = slices.DeleteFunc(*list, func(x T) bool { return !wanted(x) })
}

// tell adds to a verdict about the last death when it was, what was not found of it, and the deaths before it. A verdict about something
// else (the device's memory, a daemon) stays as it is. A death that nothing explains is said to be just that.
func (l *lastDeath) tell(v *verdictState) {
	if l == nil {
		return
	}
	switch kind := v.verdict.Str("kind"); {
	case asObj(v.verdict.Get("faulting_process")).Get("pid") == l.pid:
	case (l.proc == nil || !l.proc.failed()) && !recordFailed(l.record) && (kind == "ok" || kind == "unknown" || kind == "timeout"):
		v.cite("session.json", 1, "app_exit="+marshalPy(l.record))
		v.update("kind", "unknown", "severity", "unknown", "abort_reason", nil, "signature", nil, "faulting_process", processObj("app", l.pid, "app"),
			"summary", fmt.Sprintf("The app (pid %d) ended, and nothing that was read says how: neither the logs nor the supervisor's record has its exit status or signal.", l.pid))
	default:
		return
	}
	said := []string{v.verdict.Str("summary")}
	at := l.at(&l.appDeath)
	if at != nil {
		v.verdict.Set("at", at)
		said = append(said, "That was at "+clock(at)+".")
	}
	if v.verdict.Str("kind") != "unknown" && len(v.verdict.List("stack_frames")) == 0 {
		where := "The logs hold no line that says where in the app."
		if l.proc == nil {
			where = "The logs that were read hold nothing of this start of the app, so where it ended is not known."
		}
		said = append(said, where)
	}
	if l.later != nil {
		again := fmt.Sprintf("The app was started again after that (pid %d)", l.later.pid)
		if code := l.later.exitCode; code != nil { // it is the one that a call names when the device was put away after it
			again += fmt.Sprintf(", and that one ended with exit status %d", *code)
		}
		said = append(said, again+".")
	}
	if n := len(l.earlier); n != 0 {
		newest := l.earlier[n-1]
		text := fmt.Sprintf("Not to be mixed up with an earlier end in this session: pid %d%s", newest.pid, l.how(&newest))
		if n > 1 {
			text += fmt.Sprintf(", and %d before it", n-1)
		}
		said = append(said, text+".")
		list := []value{}
		for _, d := range l.earlier[max(0, n-earlierCap):] {
			list = append(list, l.row(&d))
		}
		v.verdict.Set("earlier", list)
	}
	v.verdict.Set("summary", strings.Join(said, " "))
}

// how is the end of an earlier death in a sentence: its signal or exit status, when it was and the line of the log.
func (l *lastDeath) how(d *appDeath) string {
	row, text := l.row(d), ""
	if sig := row.Get("signal"); sig != nil {
		text = " with " + pyStr(sig)
	} else if code := row.Get("exit_code"); code != nil {
		text = " with exit status " + pyStr(code)
	}
	if at := row.Get("at"); at != nil {
		text += " at " + clock(at)
	}
	if file := row.Get("file"); file != nil {
		text += fmt.Sprintf(" (%s:%s)", pyStr(file), pyStr(row.Get("line")))
	}
	return text
}

// row is an earlier death in the answer.
func (l *lastDeath) row(d *appDeath) *Obj {
	var signal, code, file, line value
	if d.record != nil {
		if sig := d.record.Get("exit_signal"); truthy(sig) {
			signal = sig
		}
		code = d.record.Get("exit_status")
	}
	if p := d.proc; p != nil {
		if p.signal != "" {
			signal = p.signal
		}
		if p.exitCode != nil {
			code = *p.exitCode
		}
		if p.endFile != "" {
			file, line = p.endFile, int64(p.endLine)
		}
	}
	return NewObj("pid", d.pid, "signal", signal, "exit_code", code, "at", l.at(d), "file", file, "line", line)
}

// clock is the time of day of a time the answer shows.
func clock(at value) string {
	text, _ := at.(string)
	if _, day, ok := strings.Cut(strings.TrimSuffix(text, "Z"), "T"); ok {
		return day + " UTC"
	}
	return text
}

// stampOf is the stamp at the end of a line the launcher or the core wrote, in microseconds; 0 for a line without one.
func stampOf(line string) int64 {
	i := strings.LastIndex(line, " mono_us=")
	if i < 0 {
		return 0
	}
	n, err := strconv.ParseInt(strings.TrimRight(line[i+len(" mono_us="):], "\r\n "), 10, 64)
	if err != nil {
		return 0
	}
	return n
}
