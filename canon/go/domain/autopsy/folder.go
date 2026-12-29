package autopsy

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"path"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/domain/limits"
	"frostline/domain/observe"
	"frostline/domain/redact"
)

// readSlack is how much more than a file's size is made room for when it is read whole.
const readSlack = 4096

// File is an opened regular file of a run folder.
type File interface {
	io.ReaderAt
	io.Closer
	// Size is the file's length in bytes.
	Size() int64
	// ModTime is when the file was last written, in seconds since the epoch.
	ModTime() float64
}

// RefusalKind is why a path of a run folder was not read.
type RefusalKind int

// The reasons.
const (
	// NotRefused: the file was opened, or it is simply not there or not a regular file.
	NotRefused RefusalKind = iota
	// Symlink: a part of the path is a symbolic link; the folder never follows one.
	Symlink
	// Boundary: a hard-linked file or one on another filesystem than the folder's root.
	Boundary
	// Moved: the inode or mount the path leads to is not the one the folder holds.
	Moved
)

// Refusal is what Open says when it would not read a path.
type Refusal struct {
	// Path is the part of the path that was refused, relative to the folder.
	Path string
	Kind RefusalKind
}

// Entry is one name of a folder, as the folder's listing shows it without following links.
type Entry struct {
	Name string
	// ModTime is when the entry was last written, in seconds.
	ModTime float64
	Dir     bool
	Symlink bool
	Regular bool
	// Refused is a hard-linked regular file or an entry on another filesystem than the folder's root.
	Refused bool
}

// Folder is a run folder, or one of the folders a run's evidence is named in, read without following a link out of it. The adapter
// implements it with descriptors relative to the root; the analysis only asks.
type Folder interface {
	// Label is what the folder's paths are shown under: empty for the run itself, "app_run", "frames" or "controller" for the others.
	Label() string
	// Identity is the folder's real path: a folder given twice is read once.
	Identity() string
	// Dir lists a directory of the folder (rel "" is the root), sorted by name; ok is false when it cannot be read.
	Dir(rel string) (entries []Entry, ok bool)
	// Open opens a regular file of the folder. file is nil when it could not be read; the refusal says when that is a refusal.
	Open(rel string) (file File, refused Refusal)
}

// Budget bounds one analysis in time and in what it takes in, and keeps what it had to leave out.
type Budget struct {
	// Now is the clock; Deadline is when the analysis must stop reading.
	Now            func() time.Time
	errors         map[string]string
	Deadline       time.Time
	errorOrder     []string
	refused        []string
	cuts           []Cut
	sampled        []Sample
	TruncatedLines int
	entries        int
	cutsDropped    int
	sampledDropped int
	Truncated      bool
}

// Cut is a place where the scan for a death stopped reading what could hold its evidence: the file (empty when no one file), the line
// and byte it stopped at (0 when not known) and why. A run whose scan was cut is never called ok (density-5, REPRO cv-openlink-exit).
// What is left out by design is not a cut, and is said (Sample): the middle of a long log is read for every line a verdict is made from
// (deathLine), and a line too long to keep that holds no death mark is left out whole (counted in truncated_lines). A too-long line
// that holds one is a cut: it is never quoted, as a cut could show the front of a secret.
type Cut struct {
	File string
	Why  string
	Line int
	Byte int64
}

// Sample is a long log's middle, read only for its death lines: the file, the bytes from the first such line read to the end of the
// last, how many lines that was, and how many lines of the log were too long to keep and held no death mark (Long).
type Sample struct {
	File     string
	From, To int64
	Lines    int
	Long     int
}

// Cut notes where the scan stopped reading, once per file and reason, and at most cutsCap of them; the rest are counted. The file's
// name is the app's choice: its control and format characters show as '?'.
func (b *Budget) Cut(file string, line int, at int64, why string) {
	b.Truncated = true
	file = observe.MarkControls(file)
	for _, c := range b.cuts {
		if c.File == file && c.Why == why {
			return
		}
	}
	if len(b.cuts) >= cutsCap {
		b.cutsDropped++
		return
	}
	b.cuts = append(b.cuts, Cut{File: file, Line: line, Byte: at, Why: why})
}

// sample notes a long log's sampled middle, at most cutsCap of them; the rest are counted. stderr.log's is always kept: past the
// cap it takes the place of the last other log's.
func (b *Budget) sample(m Sample) {
	switch {
	case len(b.sampled) < cutsCap:
		b.sampled = append(b.sampled, m)
		return
	case baseName(m.File) == "stderr.log":
		for i := len(b.sampled) - 1; i >= 0; i-- {
			if baseName(b.sampled[i].File) != "stderr.log" {
				b.sampled[i] = m
				break
			}
		}
	}
	b.sampledDropped++
}

// Samples are the long logs' middles read for their death lines only, at most cutsCap of them, and how many more there were.
func (b *Budget) Samples() ([]Sample, int) {
	return append([]Sample(nil), b.sampled...), b.sampledDropped
}

// Cuts are the cuts noted so far, and how many more there were than are kept.
func (b *Budget) Cuts() ([]Cut, int) {
	return append([]Cut(nil), b.cuts...), b.cutsDropped
}

// Expired says the deadline has passed, without marking anything.
func (b *Budget) Expired() bool {
	return !b.Now().Before(b.Deadline)
}

// TimeLeft says whether the analysis may go on reading. The first time it may not, the answer is marked truncated.
func (b *Budget) TimeLeft() bool {
	if !b.Now().Before(b.Deadline) {
		b.Truncated = true
		return false
	}
	return true
}

// ArtifactError notes why a file was not read, as long as there is room for the note.
func (b *Budget) ArtifactError(file, reason string) {
	if len(b.errors) < notesCap {
		if _, ok := b.errors[file]; !ok {
			if b.errors == nil {
				b.errors = map[string]string{}
			}
			b.errors[file] = reason
			b.errorOrder = append(b.errorOrder, file)
		}
		return
	}
	b.Truncated = true
}

// Refuse notes a path the folder would not follow.
func (b *Budget) Refuse(rel string) {
	if len(b.refused) < refusedSymlinksCap {
		for _, r := range b.refused {
			if r == rel {
				return
			}
		}
		b.refused = append(b.refused, rel)
	}
}

// Root is a Folder with the budget it reads under.
type Root struct {
	Folder
	budget *Budget
}

// NewRoot reads folder under budget.
func NewRoot(folder Folder, budget *Budget) *Root { return &Root{Folder: folder, budget: budget} }

// Display is the path of a file as the answer shows it.
func (r *Root) Display(rel string) string {
	if r.Label() == "" {
		return rel
	}
	return r.Label() + "/" + rel
}

func (r *Root) open(rel string) File {
	if strings.Contains("/"+rel+"/", "//") || hasDotPart(rel) {
		return nil
	}
	f, refused := r.Open(rel)
	switch refused.Kind {
	case NotRefused:
	case Symlink:
		r.budget.Refuse(r.Display(refused.Path))
	case Boundary:
		r.budget.ArtifactError(r.Display(refused.Path), "refused hardlink or filesystem boundary")
	case Moved:
		r.budget.ArtifactError(r.Display(refused.Path), "refused inode or mount outside the run root")
	}
	if refused.Kind != NotRefused {
		return nil
	}
	return f
}

func hasDotPart(rel string) bool {
	for _, p := range strings.Split(rel, "/") {
		if p == "" || p == "." || p == ".." {
			return true
		}
	}
	return false
}

// Walk lists the regular files of the folder, breadth first, as the analysis discovers them. It stops when the budget does.
func (r *Root) Walk(visit func(rel string, modTime float64) bool) {
	type queued struct {
		rel   string
		depth int
	}
	queue := []queued{{"", 0}}
	for len(queue) > 0 && r.budget.TimeLeft() {
		q := queue[0]
		queue = queue[1:]
		entries, ok := r.Dir(q.rel)
		if !ok {
			continue
		}
		for _, e := range entries {
			r.budget.entries++
			if r.budget.entries > maxDiscovery {
				r.budget.Cut(r.Display(q.rel), 0, 0, fmt.Sprintf("the folder walk stops at %d entries: this folder and the ones after it were not all listed", maxDiscovery))
				return
			}
			if !r.budget.TimeLeft() {
				return
			}
			if e.Name == "__pycache__" {
				continue
			}
			rel := e.Name
			if q.rel != "" {
				rel = q.rel + "/" + e.Name
			}
			switch {
			case e.Symlink:
				r.budget.Refuse(r.Display(rel))
			case e.Refused:
				r.budget.ArtifactError(r.Display(rel), "refused hardlink or filesystem boundary")
			case e.Dir && !strings.HasPrefix(e.Name, ".") && q.depth < walkDepth:
				queue = append(queue, queued{rel, q.depth + 1})
			case e.Regular:
				if !visit(rel, e.ModTime) {
					return
				}
			}
		}
	}
}

// ReadJSONText reads one whole JSON artifact as text; ok is false when it is missing, too big or unreadable.
func (r *Root) ReadJSONText(rel string, limit int64) (string, bool) {
	if !r.budget.TimeLeft() {
		return "", false
	}
	f := r.open(rel)
	if f == nil {
		return "", false
	}
	defer f.Close() //nolint:errcheck // a read-only file
	if f.Size() > limit {
		r.budget.Cut(r.Display(rel), 0, limit, "JSON artifact exceeds byte limit")
		r.budget.ArtifactError(r.Display(rel), "JSON artifact exceeds byte limit")
		return "", false
	}
	raw := make([]byte, min(f.Size()+readSlack, limit+1)) // a little over the size seen: a file that grew since is noticed
	n, err := f.ReadAt(raw, 0)
	if err != nil && err != io.EOF { //nolint:errorlint // ReadAt returns io.EOF itself at the end
		r.budget.Cut(r.Display(rel), 0, 0, "read failed")
		r.budget.ArtifactError(r.Display(rel), "read failed")
		return "", false
	}
	if int64(n) > limit {
		r.budget.Cut(r.Display(rel), 0, limit, "JSON artifact exceeds byte limit")
		r.budget.ArtifactError(r.Display(rel), "JSON artifact exceeds byte limit")
		return "", false
	}
	return redact.DecodeReplace(raw[:n]), true
}

// ReadJSON reads and parses one JSON artifact: the value, and ok false when there is none.
func (r *Root) ReadJSON(rel string, limit int64) (value, bool) {
	text, ok := r.ReadJSONText(rel, limit)
	if !ok {
		return nil, false
	}
	return r.ParseJSON(rel, text, 0)
}

// ParseJSON parses text that was read from rel (line is its line of a JSONL file, 0 for a whole file). A failure is noted as the
// artifact's error and gives ok false.
func (r *Root) ParseJSON(rel, text string, line int) (value, bool) {
	reason := ""
	if err := checkJSONDepth(text, r.budget); err != "" {
		reason = err
	} else if v, err := parseJSON(text); err == nil {
		return v, true
	} else {
		reason = "invalid JSON"
	}
	if line > 0 {
		reason = "line " + itoa(line) + ": " + reason
	}
	r.budget.ArtifactError(r.Display(rel), reason)
	return nil, false
}

// checkJSONDepth is _check_json_depth: the reason text refuses a document that nests too deep or whose brackets do not pair.
func checkJSONDepth(text string, b *Budget) string {
	depth := 0
	quoted := false
	markers := 0
	for i := 0; i < len(text); i++ {
		c := text[i]
		switch c {
		case '\\':
			i++ // a backslash takes the next byte with it, inside a string or not
		case '"', '{', '[', '}', ']':
			if markers%1024 == 0 && !b.TimeLeft() {
				return "analysis deadline reached"
			}
			markers++
			switch {
			case c == '"':
				quoted = !quoted
			case quoted:
			case c == '{' || c == '[':
				depth++
				if depth > maxJSONDepth {
					return "JSON nesting exceeds limit"
				}
			default:
				depth--
				if depth < 0 {
					return "invalid JSON"
				}
			}
		}
	}
	return ""
}

// Row is one object of a JSONL file, with its line number.
type Row struct {
	Doc  *Obj
	Line int
}

// ReadJSONL reads the objects of a JSONL file; a line that is not one is noted and skipped.
func (r *Root) ReadJSONL(rel string) []Row {
	text, ok := r.ReadJSONText(rel, maxJSONBytes)
	if !ok {
		return nil
	}
	var rows []Row
	line := 0
	for len(text) > 0 {
		var row string
		row, text, _ = cutLine(text)
		line++
		if !r.budget.TimeLeft() {
			break
		}
		if pyStrip(row) == "" {
			continue
		}
		if doc, ok := r.ParseJSON(rel, row, line); ok {
			if o, isObj := doc.(*Obj); isObj {
				rows = append(rows, Row{Doc: o, Line: line})
			}
		}
	}
	return rows
}

// cutLine splits the first line, with its newline, from text.
func cutLine(text string) (line, rest string, ok bool) {
	i := strings.IndexByte(text, '\n')
	if i < 0 {
		return text, "", false
	}
	return text[:i+1], text[i+1:], true
}

// Line is a log line and where it was.
type Line struct {
	Text string
	N    int
}

// ReadLines returns the complete, bounded lines of a log with exact line numbers, a private key's lines left out. A log up to
// maxFileBytes is read whole. A longer one is read once, front to back, never past maxLogStreamBytes: every line of its head and tail
// windows, and between them only the lines that mark a process's start or end (deathLine), at most maxMiddleLines of them and maxMiddleBytes in all. An app
// process that aborted in the middle of a long run is still seen, and memory stays at the reader's buffer and the lines kept.
func (r *Root) ReadLines(rel string) []Line {
	if !r.budget.TimeLeft() {
		return nil
	}
	f := r.open(rel)
	if f == nil {
		return nil
	}
	defer f.Close() //nolint:errcheck // a read-only file
	size := f.Size()
	if size > maxFileBytes {
		return r.streamLines(f, rel, size)
	}
	buf := make([]byte, min(int64(maxFileBytes+1), size+readSlack))
	got, _ := f.ReadAt(buf, 0)
	raw := buf[:got]
	if looksBinary(rel, raw[:min(len(raw), 512)]) {
		return nil
	}
	if len(raw) > maxFileBytes {
		r.budget.Cut(r.Display(rel), 0, int64(maxFileBytes), "the log grew past its read bound while it was read")
		raw = beforeLastNewline(raw[:maxFileBytes])
	}
	k := &lineSink{b: r.budget, disp: r.Display(rel)}
	var off int64
	for n := 1; len(raw) > 0; n++ {
		var line []byte
		if i := bytes.IndexByte(raw, '\n'); i >= 0 {
			line, raw = raw[:i+1], raw[i+1:]
		} else {
			line, raw = raw, nil
		}
		if !r.budget.TimeLeft() {
			r.budget.Cut(r.Display(rel), n, off, "the time budget ran out")
			break
		}
		k.add(line, n, off, true)
		off += int64(len(line))
	}
	return k.pairs
}

// streamLines is ReadLines for a log longer than maxFileBytes: one linear pass through a bounded buffer.
func (r *Root) streamLines(f File, rel string, size int64) []Line {
	r.budget.Truncated = true // the middle is read for its process lines only
	disp := r.Display(rel)
	end := min(size, maxLogStreamBytes)
	tailStart := size - tailSliceBytes
	br := bufio.NewReaderSize(io.NewSectionReader(f, 0, end), streamBufBytes)
	if peek, _ := br.Peek(512); looksBinary(rel, peek) {
		return nil
	}
	k := &lineSink{b: r.budget, disp: disp}
	mid := Sample{File: observe.MarkControls(disp), From: -1}
	defer func() {
		if mid.Lines > 0 {
			mid.Long = k.long
			r.budget.sample(mid)
		}
	}()
	// The time budget is checked every 1024 lines and every longLineCheckBytes read, counted across lines, so neither many short
	// lines nor a few long ones (one line can be the whole log) outlast it.
	var off, checked int64
	n := 1
	timeLeft := func() bool {
		checked = off
		if r.budget.TimeLeft() {
			return true
		}
		r.budget.Cut(disp, n, off, "the time budget ran out")
		return false
	}
	for ; ; n++ {
		if (n%1024 == 0 || off-checked >= longLineCheckBytes) && !timeLeft() {
			break
		}
		start := off
		line, err := br.ReadSlice('\n')
		// A line longer than the buffer is left out whole; one that holds a death mark anywhere in it is a cut: every
		// chunk is checked, with the end of the one before it, so a mark across two chunks or after a long run of \r progress
		// frames is seen too
		long, marked := false, false
		carry := make([]byte, 0, markCarry)
		for errors.Is(err, bufio.ErrBufferFull) {
			if !marked && line != nil {
				marked = chunkMarked(carry, line, !long)
				carry = append(carry[:0], line[max(0, len(line)-markCarry):]...)
			}
			long = true
			off += int64(len(line))
			if off-checked >= longLineCheckBytes && !timeLeft() {
				return k.pairs
			}
			line, err = br.ReadSlice('\n')
		}
		off += int64(len(line))
		if long {
			marked = marked || chunkMarked(carry, line, false)
			line = nil
		}
		if err != nil && (off < size || len(line) == 0 && !long) {
			switch {
			case off >= end && off < size: // the stream's bound: what comes after it is not read at all
				r.budget.Cut(disp, n, off, fmt.Sprintf("a log is read up to %d MiB; %d bytes after that were not read", maxLogStreamBytes>>20, size-off))
			case off < size: // the app can truncate its own log while it is read
				r.budget.Cut(disp, n, off, fmt.Sprintf("the log shrank while it was read: it ended at byte %d of the %d it had", off, size))
			}
			break // the end of the file, or a line the stream's bound cut: left out
		}
		window := start < headSliceBytes || start >= tailStart
		if !window {
			if mid.From < 0 {
				mid.From = start
			}
			mid.To, mid.Lines = off, mid.Lines+1
		}
		switch {
		case long && marked:
			r.budget.TruncatedLines++
			r.budget.Cut(disp, n, start, fmt.Sprintf("a line over %d KiB that holds a death mark was left out", streamBufBytes>>10))
		case long:
			k.long++
			if window {
				r.budget.TruncatedLines++
			}
		case window:
			k.add(line, n, start, true)
		default:
			keep := deathLine(line)
			switch { // the middle's lines are bounded in number and in bytes; what is left out is counted, and where it starts is a cut
			case keep && len(line) > maxMiddleLineBytes:
				keep = false
				r.budget.TruncatedLines++
				r.budget.Cut(disp, n, start, fmt.Sprintf("a process line in the middle of a long log is over %d bytes and was left out", maxMiddleLineBytes))
			case keep && (k.middle >= maxMiddleLines || k.middleBytes+len(line) > maxMiddleBytes):
				keep = false
				r.budget.TruncatedLines++
				r.budget.Cut(disp, n, start, fmt.Sprintf("the middle of a long log keeps at most %d process lines and %d KiB: the ones from here on were left out",
					maxMiddleLines, maxMiddleBytes>>10))
			}
			if keep {
				k.middle++
				k.middleBytes += len(line)
			}
			k.add(line, n, start, keep)
		}
		if err != nil {
			break
		}
	}
	return k.pairs
}

// looksBinary says a file is not text: a NUL in its head, the first 512 bytes. A log the app writes into (stderr.log and the other .log,
// .stderr and .out files) is read whatever its bytes: one NUL the app wrote first would otherwise hide every launcher line after it,
// its crash receipt too.
func looksBinary(rel string, head []byte) bool {
	base := strings.ToLower(baseName(rel))
	if filePriority(rel) == 0 || hasSuffixAny(base, []string{".log", ".stderr", ".out"}) {
		return false
	}
	return bytes.IndexByte(head, 0) >= 0
}

// lineSink keeps the lines ReadLines returns, and the private-key state that runs across them: a key's body is never kept, even
// where only some of the lines around it are.
type lineSink struct {
	b           *Budget
	disp        string
	pairs       []Line
	middle      int
	middleBytes int
	long        int // lines too long to keep that held no death mark
	privateKey  bool
}

// add keeps line n, which starts at byte at, when keep says to and it is not too long.
func (k *lineSink) add(raw []byte, n int, at int64, keep bool) {
	raw = bytes.TrimRight(raw, "\r\n")
	if keep && len(raw) > maxLineBytes {
		// the whole line is left out: a cut could show the front of a secret. One that holds a death mark is a cut, so the verdict
		// is never ok past it
		k.b.Truncated = true
		k.b.TruncatedLines++
		if deathLine(raw) {
			k.b.Cut(k.disp, n, at, fmt.Sprintf("a line over %d KiB that holds a death mark was left out", maxLineBytes>>10))
		} else {
			k.long++
		}
	}
	opens, closes := hasKeyEdge(raw)
	switch {
	case opens:
		k.privateKey = !bytes.Contains(raw, []byte("-----END"))
		return
	case closes:
		k.privateKey = false
		for len(k.pairs) > 0 && isPEMBody(k.pairs[len(k.pairs)-1].Text) {
			k.pairs = k.pairs[:len(k.pairs)-1]
		}
		return
	}
	if k.privateKey && isPEMBody(asciiReplace(raw)) {
		return
	}
	k.privateKey = false
	if keep && len(raw) > 0 && len(raw) <= maxLineBytes {
		k.pairs = append(k.pairs, Line{Text: redact.DecodeReplace(raw), N: n})
	}
}

// lifecycleMarks are the texts of the lines that start or end an app process, or say why it ended: what the middle of a long log is
// read for. DisplayHost's image exit of each relaunch (bootstrap-stage image, exit 137) is not one; the tail window keeps the last.
var lifecycleMarks = [][]byte{
	[]byte("frostline-abort"), []byte("libc++abi:"), []byte("Terminating app due to uncaught exception"), []byte("Fatal error:"),
	[]byte("Assertion failed:"), []byte("Unhandled JS Exception"), []byte("EXC_BAD_"), []byte("EXC_CRASH"), []byte("EXC_BREAKPOINT"),
	[]byte("launched actual-child"), []byte("real-child"), []byte("linux-display fatal"),
	[]byte("native-fault"), []byte("abort-reason"), []byte("exit-trace"), []byte("frostline-server-died"), []byte("frostline-server-fatal"), []byte(limits.Mark),
	// the other single-line death evidence a verdict is made from (rxFatalText, rxJSFatal, the daemons' spawn and reap lines): a long
	// log's sampled middle is no cut only while every such line is read. A debugger's or crash report's multi-line trace is not one
	// (a separate file, read whole up to maxFileBytes).
	[]byte("BUG IN "), []byte("Disconnect with invalid receive port"), []byte("Invalid wlh state"), []byte("RCTRedBox"),
	[]byte("daemon-spawn"), []byte("daemon-reaped"),
	[]byte("service-joined"), []byte("job-demand-armed"), []byte("extension-spawn"), // whose crash is not the app's (asked.go)
}

// deathLine says whether a line can be death evidence: a line of the middle of a long log is kept when it is, and a line too long to
// keep that is one is a cut. It holds a lifecycle mark, or it is a sigtrace header (the render watchdog's SIG9 code=-2) or a plan's
// timeout.
func deathLine(line []byte) bool {
	if len(line) > 3 && line[0] == 'S' && line[1] == 'I' && line[2] == 'G' && (isDigitByte(line[3]) || isSpaceByte(line[3])) {
		return true // rxSigtraceHdr, rxSigtraceL3
	}
	return holdsMark(line)
}

// holdsMark says whether text holds a lifecycle mark or a plan's timeout anywhere in it.
func holdsMark(text []byte) bool {
	for _, m := range lifecycleMarks {
		if bytes.Contains(text, m) {
			return true
		}
	}
	return hasFoldPlan(text) && rxPlanTimeout.Match(text)
}

// markCarry is how much of a chunk's end is read again with the next chunk: more than the longest mark (41 bytes) and a plan
// timeout's usual words.
const markCarry = 96

// chunkMarked says whether one chunk of a line too long to keep holds death evidence: the line's first chunk as deathLine reads
// a line, any later one as holdsMark reads text, together with the carry (the end of the chunk before) for a mark across the two.
func chunkMarked(carry, chunk []byte, first bool) bool {
	if first {
		return deathLine(chunk)
	}
	var edge [2 * markCarry]byte
	n := copy(edge[:], carry)
	n += copy(edge[n:], chunk)
	return holdsMark(chunk) || holdsMark(edge[:n])
}

// hasFoldPlan says whether line holds "plan" in any case: rxPlanTimeout is tried only then (a regexp on every middle line is slow).
func hasFoldPlan(line []byte) bool {
	for i := 0; i+4 <= len(line); i++ {
		if line[i]|0x20 == 'p' && line[i+1]|0x20 == 'l' && line[i+2]|0x20 == 'a' && line[i+3]|0x20 == 'n' {
			return true
		}
	}
	return false
}

func beforeLastNewline(b []byte) []byte {
	if i := bytes.LastIndexByte(b, '\n'); i >= 0 {
		return b[:i]
	}
	return nil
}

// hasKeyEdge says whether a line opens a private key block (a BEGIN edge) or closes one (an END edge without a BEGIN).
func hasKeyEdge(raw []byte) (opens, closes bool) {
	if !bytes.Contains(raw, []byte("PRIVATE KEY-----")) {
		return false, false
	}
	if bytes.Contains(raw, []byte("-----BEGIN")) {
		return true, false
	}
	return false, bytes.Contains(raw, []byte("-----END"))
}

// isPEMBody is _is_pem_body: a base64 line of a key, or one of its headers.
func isPEMBody(line string) bool {
	line = pyStrip(line)
	if line == "" || strings.HasPrefix(line, "Proc-Type:") || strings.HasPrefix(line, "DEK-Info:") {
		return true
	}
	if chars(line) < 16 {
		return false
	}
	for _, c := range line {
		if (c < 'A' || c > 'Z') && (c < 'a' || c > 'z') && (c < '0' || c > '9') && c != '+' && c != '/' && c != '=' {
			return false
		}
	}
	return true
}

// asciiReplace is raw.decode("ascii", "replace"): a byte above 0x7f becomes U+FFFD.
func asciiReplace(raw []byte) string {
	var b strings.Builder
	for _, c := range raw {
		if c >= utf8.RuneSelf {
			b.WriteRune(utf8.RuneError)
		} else {
			b.WriteByte(c)
		}
	}
	return b.String()
}

// itoa is strconv.Itoa for the few places that need no more.
func itoa(n int) string {
	if n == 0 {
		return "0"
	}
	neg := n < 0
	if neg {
		n = -n
	}
	var d [20]byte
	i := len(d)
	for n > 0 {
		i--
		d[i] = byte('0' + n%10)
		n /= 10
	}
	if neg {
		i--
		d[i] = '-'
	}
	return string(d[i:])
}

// baseName is os.path.basename.
func baseName(p string) string {
	if i := strings.LastIndexByte(p, '/'); i >= 0 {
		return p[i+1:]
	}
	return p
}

// ext is os.path.splitext(s)[1] for a base name (a leading dot is not an extension).
func ext(base string) string {
	e := path.Ext(base)
	if e == base {
		return ""
	}
	return e
}
