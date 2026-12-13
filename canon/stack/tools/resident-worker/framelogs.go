package main

// The frame-log follower (canon/stack/tools/frostline_framelogs.py FrameLogs), continued from the Python supervisor's state:
// same names, caps, head/tail split, restart marker and index.json. The tail of a truncated file is kept on disk
// (RUN/frames-logs/NAME.tail, as Python writes it) plus the bytes since its last write, so a noisy device log costs no
// resident memory beyond one period's bytes.

import (
	"bytes"
	"errors"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"syscall"
)

var frameLogName = regexp.MustCompile(`^[A-Za-z0-9_.+-]{1,120}(\.stderr|-status\.txt)$`)

const (
	flChunk       = 64 << 10 // one reused buffer (Python reads 1 MiB at a time; the bytes copied are the same)
	flTailPeriodS = 10.0
	flIdlePeriodS = 10.0
	flRestart     = "\n--- frostline: the source file started again (relaunch or a new frames/) ---\n"
)

type flFile struct {
	Ino       uint64
	Pos       int64
	Seen      int64
	Kept      int64
	HeadUsed  int64
	Truncated bool
	Restarts  int64
	TailLen   int64  // len(tail) as Python counts it
	Pending   []byte // tail bytes not yet in NAME.tail (bounded by the budget)
	TailDirty bool
	TailNext  float64
}

type frameLogs struct {
	On       bool
	Frames   string
	Out      string
	FileCap  int64
	TotalCap int64
	Head     int64
	Period   float64
	Kept     int64
	Errors   []string
	Files    map[string]*flFile
	Next     float64
	Dirty    bool
	quiet    int
	waitS    float64
	buf      []byte
	clock    func() float64
}

func newFrameLogsFromRecord(m map[string]any, clock func() float64) *frameLogs {
	f := &frameLogs{Files: map[string]*flFile{}, clock: clock}
	if m == nil {
		return f
	}
	f.On = rBool(m, "on")
	f.Frames, f.Out = rStr(m, "frames"), rStr(m, "out")
	f.FileCap, f.TotalCap, f.Head = int64(rNum(m, "file_cap")), int64(rNum(m, "total_cap")), int64(rNum(m, "head"))
	f.Period = rNum(m, "period")
	if f.Period <= 0 {
		f.Period = 2.0
	}
	f.Kept = int64(rNum(m, "kept"))
	f.Errors = rStrs(m, "errors")
	f.waitS = f.Period
	for name, v := range rMap(m, "files") {
		x, _ := v.(map[string]any)
		if x == nil || !frameLogName.MatchString(name) {
			continue
		}
		f.Files[name] = &flFile{Ino: uint64(rNum(x, "ino")), Pos: int64(rNum(x, "pos")), Seen: int64(rNum(x, "seen")),
			Kept: int64(rNum(x, "kept")), HeadUsed: int64(rNum(x, "head_used")), Truncated: rBool(x, "truncated"),
			Restarts: int64(rNum(x, "restarts")), TailLen: int64(rNum(x, "tail_len")), TailNext: rNum(x, "tail_next")}
	}
	return f
}

// state is what the Python FrameLogs restores from (tails are flushed to disk first).
func (f *frameLogs) state() map[string]any {
	files := map[string]any{}
	for name, x := range f.Files {
		files[name] = map[string]any{"ino": x.Ino, "pos": x.Pos, "seen": x.Seen, "kept": x.Kept, "head_used": x.HeadUsed,
			"truncated": x.Truncated, "restarts": x.Restarts, "tail_len": x.TailLen, "tail_next": x.TailNext}
	}
	return map[string]any{"on": f.On, "frames": f.Frames, "out": f.Out, "file_cap": f.FileCap, "total_cap": f.TotalCap,
		"head": f.Head, "period": f.Period, "kept": f.Kept, "errors": f.Errors, "files": files}
}

func strerror(err error) string {
	if e, ok := err.(*os.PathError); ok { //nolint:errorlint // err is os's or syscall's own, never wrapped; only its top level is reworded
		err = e.Err
	}
	s := err.Error()
	if s == "" {
		return s
	}
	return strings.ToUpper(s[:1]) + s[1:]
}

func (f *frameLogs) addError(text string) {
	if len(text) > 200 {
		text = text[:200]
	}
	for _, e := range f.Errors {
		if e == text {
			return
		}
	}
	f.Errors = append(f.Errors, text)
	if len(f.Errors) > 20 {
		f.Errors = f.Errors[len(f.Errors)-20:]
	}
	f.Dirty = true
}

// tick is the Python thread's loop body: copy, then pick the next wait (period, or the idle period after 3 quiet rounds).
func (f *frameLogs) tick() {
	if !f.On {
		return
	}
	before := f.Kept
	f.sync(false)
	if f.Kept != before {
		f.quiet = 0
		f.waitS = f.Period
	} else {
		f.quiet++
		if f.quiet >= 3 {
			f.waitS = math.Max(f.Period, math.Min(flIdlePeriodS, f.Period*5.0))
		}
	}
	f.Next = f.clock() + f.waitS
}

func (f *frameLogs) sync(final bool) {
	var names []string
	dfd, err := openGuestFolder(f.Frames)
	if err == nil {
		defer func() { _ = syscall.Close(dfd) }()
		ents, _ := guestFolderNames(dfd)
		for _, n := range ents {
			if frameLogName.MatchString(n) {
				names = append(names, n)
			}
		}
	} else if !errors.Is(err, syscall.ENOENT) {
		f.addError("frames: " + strerror(err))
	}
	sort.Strings(names)
	for _, name := range names {
		if err := f.follow(dfd, name); err != nil {
			f.addError(name + ": " + strerror(err))
		}
	}
	now := f.clock()
	keys := make([]string, 0, len(f.Files))
	for k := range f.Files {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, name := range keys {
		x, ok := f.Files[name]
		if !ok {
			continue // a key listed above
		}
		if x.TailDirty && (final || now >= x.TailNext) {
			if err := f.flushTail(name, x); err != nil {
				f.addError(name + ".tail: " + strerror(err))
			} else {
				x.TailDirty, x.TailNext = false, now+flTailPeriodS
			}
		}
	}
	if f.Dirty || final {
		f.index()
	}
}

func (f *frameLogs) follow(dfd int, name string) error {
	fd, err := openRegularAt(dfd, name, syscall.O_RDONLY)
	if err != nil {
		return err
	}
	defer func() { _ = syscall.Close(fd) }()
	var st syscall.Stat_t
	if err := syscall.Fstat(fd, &st); err != nil {
		return err
	}
	x := f.Files[name]
	if x == nil {
		x = &flFile{Ino: st.Ino}
		f.Files[name] = x
		f.Dirty = true
	}
	if st.Ino != x.Ino || st.Size < x.Pos {
		x.Ino, x.Pos = st.Ino, 0
		x.Restarts++
		if err := f.take(name, x, []byte(flRestart)); err != nil {
			return err
		}
	}
	if st.Size == x.Pos {
		return nil
	}
	if f.buf == nil {
		f.buf = make([]byte, flChunk)
	}
	buf := f.buf
	// Only to the size the file had when opened: a file the app keeps growing is followed on the next pass, not here.
	for x.Pos < st.Size {
		if x.HeadUsed >= f.Head || f.Kept >= f.TotalCap {
			// Only the last budget bytes can be kept: a far larger file is not read through.
			budget := f.Head
			if b := f.TotalCap - (f.Kept - x.TailLen); b < budget {
				budget = b
			}
			if budget < 0 {
				budget = 0
			}
			if skip := st.Size - budget - x.Pos; skip > 0 {
				x.Pos += skip
				x.Seen += skip
				x.Truncated = true
				f.Dirty = true
			}
		}
		want := int64(len(buf))
		if r := st.Size - x.Pos; r < want {
			want = r
		}
		n, err := syscall.Pread(fd, buf[:want], x.Pos)
		if n <= 0 || err != nil {
			if err != nil && err != syscall.EAGAIN {
				return err
			}
			break
		}
		x.Pos += int64(n)
		x.Seen += int64(n)
		if err := f.take(name, x, buf[:n]); err != nil {
			return err
		}
	}
	return nil
}

func (f *frameLogs) take(name string, x *flFile, data []byte) error {
	f.Dirty = true
	room := f.Head - x.HeadUsed
	if r := f.TotalCap - f.Kept; r < room {
		room = r
	}
	if room > 0 {
		part := data
		if int64(len(part)) > room {
			part = part[:room]
		}
		if err := f.write(name, part, false); err != nil {
			return err
		}
		x.HeadUsed += int64(len(part))
		x.Kept += int64(len(part))
		f.Kept += int64(len(part))
		data = data[len(part):]
	}
	if len(data) == 0 {
		return nil
	}
	x.Truncated = true
	budget := f.Head
	if b := f.TotalCap - (f.Kept - x.TailLen); b < budget {
		budget = b
	}
	if budget <= 0 {
		return nil
	}
	before := x.TailLen
	x.Pending = append(x.Pending, data...)
	if int64(len(x.Pending)) > budget {
		x.Pending = append([]byte(nil), x.Pending[int64(len(x.Pending))-budget:]...)
	}
	x.TailLen += int64(len(data))
	if x.TailLen > budget {
		x.TailLen = budget
	}
	f.Kept += x.TailLen - before
	x.Kept = x.HeadUsed + x.TailLen
	x.TailDirty = true
	return nil
}

// flushTail writes NAME.tail = the last TailLen bytes of (the tail already on disk + the pending bytes).
func (f *frameLogs) flushTail(name string, x *flFile) error {
	need := x.TailLen - int64(len(x.Pending))
	var data []byte
	if need > 0 {
		old, _ := os.ReadFile(filepath.Join(f.Out, name+".tail"))
		if int64(len(old)) > need {
			old = old[int64(len(old))-need:]
		}
		data = append(append(data, old...), x.Pending...)
	} else {
		data = x.Pending[int64(len(x.Pending))-x.TailLen:]
	}
	if err := f.write(name+".tail", data, true); err != nil {
		return err
	}
	x.Pending = nil
	return nil
}

func (f *frameLogs) write(name string, data []byte, truncate bool) error {
	if err := os.MkdirAll(f.Out, 0o777); err != nil {
		return err
	}
	flags := syscall.O_WRONLY | syscall.O_CREAT | syscall.O_NOFOLLOW | syscall.O_CLOEXEC
	if truncate {
		flags |= syscall.O_TRUNC
	} else {
		flags |= syscall.O_APPEND
	}
	fd, err := syscall.Open(filepath.Join(f.Out, name), flags, 0o640)
	if err != nil {
		return err
	}
	defer func() { _ = syscall.Close(fd) }()
	for len(data) > 0 {
		n, err := syscall.Write(fd, data)
		if err != nil {
			return err
		}
		data = data[n:]
	}
	return nil
}

func pyFloat(v float64) string {
	s := strconv.FormatFloat(v, 'f', -1, 64)
	if !strings.ContainsAny(s, ".eE") {
		s += ".0"
	}
	return s
}

func (f *frameLogs) index() {
	var b bytes.Buffer
	q := jsonString
	b.WriteString("{\n \"source\": " + q(f.Frames) + ",\n")
	b.WriteString(" \"updated\": " + pyFloat(math.Round(f.clock()*10)/10) + ",\n")
	b.WriteString(" \"file_cap\": " + strconv.FormatInt(f.FileCap, 10) + ",\n")
	b.WriteString(" \"total_cap\": " + strconv.FormatInt(f.TotalCap, 10) + ",\n")
	b.WriteString(" \"kept\": " + strconv.FormatInt(f.Kept, 10) + ",\n")
	if len(f.Errors) == 0 {
		b.WriteString(" \"errors\": [],\n")
	} else {
		b.WriteString(" \"errors\": [\n")
		for i, e := range f.Errors {
			b.WriteString("  " + q(e))
			if i < len(f.Errors)-1 {
				b.WriteString(",")
			}
			b.WriteString("\n")
		}
		b.WriteString(" ],\n")
	}
	names := make([]string, 0, len(f.Files))
	for n := range f.Files {
		names = append(names, n)
	}
	sort.Strings(names)
	if len(names) == 0 {
		b.WriteString(" \"files\": {}\n}\n")
	} else {
		b.WriteString(" \"files\": {\n")
		for i, n := range names {
			x, ok := f.Files[n]
			if !ok {
				continue // a key listed above
			}
			b.WriteString("  " + q(n) + ": {\n   \"seen\": " + strconv.FormatInt(x.Seen, 10) + ",\n   \"kept\": " +
				strconv.FormatInt(x.Kept, 10) + ",\n   \"truncated\": " + strconv.FormatBool(x.Truncated) +
				",\n   \"restarts\": " + strconv.FormatInt(x.Restarts, 10) + "\n  }")
			if i < len(names)-1 {
				b.WriteString(",")
			}
			b.WriteString("\n")
		}
		b.WriteString(" }\n}\n")
	}
	if err := os.MkdirAll(f.Out, 0o777); err != nil {
		f.Errors = append(f.Errors, "index: "+strerror(err))
		return
	}
	tmp := filepath.Join(f.Out, ".index.json.tmp")
	if err := f.write(".index.json.tmp", b.Bytes(), true); err != nil {
		f.Errors = append(f.Errors, "index: "+strerror(err))
		return
	}
	if err := os.Rename(tmp, filepath.Join(f.Out, "index.json")); err != nil {
		f.Errors = append(f.Errors, "index: "+strerror(err))
		return
	}
	f.Dirty = false
}

// jsonString quotes like Python's json.dumps (ensure_ascii=True).
func jsonString(s string) string {
	var b strings.Builder
	b.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			b.WriteString(`\"`)
		case r == '\\':
			b.WriteString(`\\`)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r == '\b':
			b.WriteString(`\b`)
		case r == '\f':
			b.WriteString(`\f`)
		case r < 0x20 || (r >= 0x7f && r < 0x10000):
			if r < 0x7f && r >= 0x20 {
				b.WriteRune(r)
			} else {
				b.WriteString(`\u` + leftPad(strconv.FormatInt(int64(r), 16), 4))
			}
		case r >= 0x10000:
			r -= 0x10000
			b.WriteString(`\u` + leftPad(strconv.FormatInt(int64(0xd800+(r>>10)), 16), 4))
			b.WriteString(`\u` + leftPad(strconv.FormatInt(int64(0xdc00+(r&0x3ff)), 16), 4))
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte('"')
	return b.String()
}

func leftPad(s string, n int) string {
	for len(s) < n {
		s = "0" + s
	}
	return s
}
