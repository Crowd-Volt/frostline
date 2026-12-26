// Package limits reads Frostline's own bound reports, the `frostline-limit-hit` lines its layers write to a run's logs,
// into one entry per limit, as frostline_runs.parse_limit_line, limits_hit and limit_text do. It is pure: the caller
// finds the lines (a bounded, pinned scan of the run's logs) and hands them over.
package limits

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// The bounds frostline_runs uses.
const (
	// Mark starts every limit line.
	Mark = "frostline-limit-hit "
	// LineMax is how much of a line after the mark is read.
	LineMax = 600
	// NoteMax is how long status's limits_note may be, in characters.
	NoteMax = 1200
	near    = "high-water"
)

// Row is one parsed limit line.
type Row struct {
	Value  *int64
	Limit  *int64
	PID    *int64
	TUS    *int64
	Name   string
	Lane   string
	Proc   string
	Real   string
	Action string
	File   string // the log it was read from (base name)
	N      int64
}

// Entry is one limit, as limits_hit reports it.
type Entry struct {
	Value     *int64  `json:"value"`
	Limit     *int64  `json:"limit"`
	PID       *int64  `json:"pid"`
	FirstTUS  *int64  `json:"first_t_us"`
	Real      *string `json:"real"`
	Proc      *string `json:"proc"`
	Means     *string `json:"means"`
	Log       *string `json:"log"`
	Name      string  `json:"name"`
	Action    string  `json:"action"`
	Owner     string  `json:"owner"`
	What      string  `json:"what"`
	Count     int64   `json:"count"`
	Processes int     `json:"processes"`
	Hit       bool    `json:"hit"`
}

type known struct{ owner, what, means string }

// registry is frostline_runs.LIMITS: what each bound is, in words an app developer can act on.
var registry = map[string]known{
	"workqueue-threads": {"lab 3", "worker threads of one process (#1)",
		"the app queued more concurrent work than the core runs at once: work stalls, it is not lost"},
	"workqueue-request-queue": {"lab 3", "pending worker-thread requests of one process (#1)",
		"thread requests were held back: dispatch work starts late"},
	"workloop-table": {"lab 3", "workloop records of one process (#2)",
		"a serial queue with a source could not register: its events never arrive (a hang on that queue)"},
	"uis-daemon-clients": {"lab 3", "UIKit app-support clients served at once (#3)",
		"a system daemon or extension was refused UIKit start-up: its UI does not appear"},
	"ulock-waiter-table": {"lab 3", "addresses with a waiting thread (#4)",
		"a lock wait was refused: a thread spins or returns early"},
	"objc-thread-scan-snapshot": {"lab 3", "threads in one Objective-C scan (#5)",
		"a process has more threads than one scan holds: cache collection is skipped"},
	"scene-layers": {"lab 2", "layers composed for one scene (#13)",
		"a scene with more layers than the compositor takes was refused: that window stays blank"},
	"view-service-hid-slots": {"lab 2", "view services that receive touches at once (#18)",
		"one more view service got no input: taps in its sheet go nowhere"},
	"live-scenes": {"lab 2", "secondary scenes alive at once (#19)",
		"a new scene was refused: the sheet or second window does not open"},
	"metal-drawable-pool": {"lab 3", "drawable textures kept for reuse (Metal layer)",
		"a drawable was freed instead of reused: slower frames, nothing lost"},
	"metal-msl-compile-wait": {"lab 3", "wait for one shader compile (#14)",
		"a shader did not compile in time: what it draws is missing"},
	"metal-shader-untranslatable": {"lab 3",
		"shader functions Frostline cannot translate yet (Iridium; the line names function, stage, reason)",
		"that function was replaced by a stub that draws or computes nothing: what it draws is missing, the app keeps running " +
			"(FROSTLINE_INDIUM_STUB=0: nil, as before)"},
	"metal-shader-slow": {"lab 3",
		"seconds one shader function takes to translate (Iridium; the line names it and says wait or done)",
		"the app waits for that shader, and what it draws or computes comes that much later"},
	"metal-drawables-in-flight": {"lab 3", "drawables the app may hold at once (Metal layer)",
		"nextDrawable waited a second and gave up: a dropped frame"},
	"unit-pids":         {"canon", "threads and processes of the whole device (#9)", "the device hit its task budget: thread creation fails"},
	"unit-memory":       {"canon", "memory of the whole device (#12)", "the device hit its memory budget: something was killed"},
	"app-address-space": {"canon", "address space of the app (#10)", "a large mapping was refused"},
	"app-descriptors": {"canon", "open descriptors of the app (#20)",
		"open, socket or thread creation fails with \"too many open files\""},
	"mach-msg2-refused": {"lab 3", "kinds of Mach message calls the core refused, one per option word, not one per call (the native log line mach-msg2-refused has the word in hex)",
		"the caller got an error where iOS serves it: a message may be lost, and whoever waits for it waits on"},
	"guest-confinement-setup": {"lab 3",
		"confinement setup of a process DisplayHost starts (the nested Landlock domain; proc names the program, value the Linux error)",
		"that process was not started: the app stops the launch; a hosted job's services answer \"no such service\" for the rest " +
			"of the launch, so its callers get an error at once"},
}

// pySpace is Python's str.isspace.
func pySpace(r rune) bool {
	return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f
}

// head is s[:n] in Python characters.
func head(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	i := 0
	for j := range s {
		if i == n {
			return s[:j]
		}
		i++
	}
	return s
}

// decode is bytes.decode('utf-8', 'replace'): each maximal invalid subpart becomes one U+FFFD (a lead byte and the
// continuation bytes it may take, as Python and the Unicode substitution practice count them; REVIEW-1595 N4).
func decode(b []byte) string {
	var out strings.Builder
	for i := 0; i < len(b); {
		r, size := utf8.DecodeRune(b[i:])
		if r != utf8.RuneError || size != 1 {
			out.WriteRune(r)
			i += size
			continue
		}
		out.WriteRune(utf8.RuneError)
		i += invalidPrefix(b[i:])
	}
	return out.String()
}

// invalidPrefix is the length of the maximal subpart at the start of b that cannot begin a valid sequence: the lead
// byte plus the continuation bytes that would be valid in its place (at least 1).
func invalidPrefix(b []byte) int {
	need, lo, hi := 0, byte(0x80), byte(0xBF)
	switch c := b[0]; {
	case c >= 0xC2 && c <= 0xDF:
		need = 1
	case c == 0xE0:
		need, lo = 2, 0xA0
	case c >= 0xE1 && c <= 0xEC, c == 0xEE, c == 0xEF:
		need = 2
	case c == 0xED:
		need, hi = 2, 0x9F
	case c == 0xF0:
		need, lo = 3, 0x90
	case c >= 0xF1 && c <= 0xF3:
		need = 3
	case c == 0xF4:
		need, hi = 3, 0x8F
	default:
		return 1
	}
	n := 1
	for k := 0; k < need && n < len(b); k++ {
		c := b[n]
		if k == 0 && (c < lo || c > hi) || k > 0 && (c < 0x80 || c > 0xBF) {
			break
		}
		n++
	}
	return n
}

// fields is dict(re.findall(r'([a-z_]+)=(\S+)', text)): a later key wins.
func fields(text string) map[string]string {
	out := map[string]string{}
	runes := []rune(text)
	for i := 0; i < len(runes); {
		if (runes[i] < 'a' || runes[i] > 'z') && runes[i] != '_' {
			i++
			continue
		}
		j := i
		for j < len(runes) && (runes[j] >= 'a' && runes[j] <= 'z' || runes[j] == '_') {
			j++
		}
		if j >= len(runes) || runes[j] != '=' || j+1 >= len(runes) || pySpace(runes[j+1]) {
			// the regex retries from each later letter of the run and fails there the same way: skip the run
			// (one step per character, REVIEW-1595 r2: a long run of letters cost its length squared)
			i = j
			continue
		}
		k := j + 1
		for k < len(runes) && !pySpace(runes[k]) {
			k++
		}
		out[string(runes[i:j])] = string(runes[j+1 : k])
		i = k
	}
	return out
}

// pyInt is Python's int(s) for a token without whitespace: an optional sign, then decimal digits (any script) with
// single underscores between them. A value beyond 64 bits is not read (Python would keep it).
func pyInt(s string) (int64, bool) {
	runes := []rune(s)
	neg := false
	if len(runes) > 0 && (runes[0] == '+' || runes[0] == '-') {
		neg = runes[0] == '-'
		runes = runes[1:]
	}
	if len(runes) == 0 {
		return 0, false
	}
	var v int64
	prevDigit := false
	for _, r := range runes {
		if r == '_' {
			if !prevDigit {
				return 0, false
			}
			prevDigit = false
			continue
		}
		d, ok := digit(r)
		if !ok {
			return 0, false
		}
		if v > (1<<63-1-int64(d))/10 {
			return 0, false
		}
		v = v*10 + int64(d)
		prevDigit = true
	}
	if !prevDigit {
		return 0, false
	}
	if neg {
		v = -v
	}
	return v, true
}

// digit is unicodedata.decimal: Unicode decimal digits come in whole runs of ten that start at a zero, some runs next
// to each other, so the value is the offset from the start of the unbroken run, modulo ten.
func digit(r rune) (int, bool) {
	if r >= '0' && r <= '9' {
		return int(r - '0'), true
	}
	if !unicode.Is(unicode.Nd, r) {
		return 0, false
	}
	z := r
	for unicode.Is(unicode.Nd, z-1) {
		z--
	}
	return int(r-z) % 10, true
}

func validName(n string) bool {
	if n == "" || len(n) > 64 {
		return false
	}
	for i, r := range n {
		alnum := r >= 'a' && r <= 'z' || r >= '0' && r <= '9'
		if !alnum && (i == 0 || r != '-') {
			return false
		}
	}
	return true
}

// MaybeValid is a cheap test on the raw bytes of a mark line, run before ParseLine: false when no `name=` key in the
// line can carry a valid limit name, so ParseLine would refuse it. It allocates nothing and reads each byte a bounded
// number of times; true only means ParseLine decides (REVIEW-1595 r3 S2: an invalid line costs a scan, not a parse).
func MaybeValid(raw []byte) bool {
	if len(raw) > LineMax {
		raw = raw[:LineMax]
	}
	for i := 0; i < len(raw); {
		j := bytes.Index(raw[i:], []byte("name="))
		if j < 0 {
			return false
		}
		at := i + j
		i = at + 1
		if at > 0 && (raw[at-1] >= 'a' && raw[at-1] <= 'z' || raw[at-1] == '_') {
			continue // the end of a longer key, which the key pattern takes whole
		}
		v := raw[at+len("name="):]
		n := 0
		for n < len(v) && n <= 64 && (v[n] >= 'a' && v[n] <= 'z' || v[n] >= '0' && v[n] <= '9' || v[n] == '-') {
			n++
		}
		if n == 0 || n > 64 || v[0] == '-' {
			continue
		}
		// the value ends at a space (an ASCII one, or one ParseLine may decode from a multi-byte sequence) or the line
		if n == len(v) || v[n] >= 0x80 || v[n] == ' ' || v[n] >= '\t' && v[n] <= '\r' || v[n] >= 0x1c && v[n] <= 0x1f {
			return true
		}
	}
	return false
}

// ParseLine is frostline_runs.parse_limit_line: one line from the mark on. ok is false when it is not a limit line.
func ParseLine(raw []byte) (Row, bool) {
	if len(raw) > LineMax {
		raw = raw[:LineMax]
	}
	f := fields(decode(raw))
	name := f["name"]
	if !validName(name) {
		return Row{}, false
	}
	num := func(k string) *int64 {
		v, ok := pyInt(f[k])
		if _, present := f[k]; !present || !ok {
			return nil
		}
		return &v
	}
	// the cut fields are copied: a row holds its own text, not the whole decoded field (REVIEW-1595 B5)
	r := Row{Name: strings.Clone(name), Lane: strings.Clone(head(f["lane"], 16)), PID: num("pid"),
		Proc: strings.Clone(head(f["proc"], 64)), Value: num("value"), Limit: num("limit"),
		Real: strings.Clone(head(f["real"], 24)), Action: strings.Clone(head(f["action"], 24)), TUS: num("t_us"), N: 1}
	if r.Action == "" {
		r.Action = "hit"
	}
	if n := num("n"); n != nil && *n != 0 {
		r.N = *n
	}
	return r, true
}

type procKey struct {
	pid  string
	proc string
}

func keyOf(r *Row) procKey {
	pid := "None"
	if r.PID != nil {
		pid = fmt.Sprint(*r.PID)
	}
	return procKey{pid, r.Proc}
}

// side keeps, per (pid, proc), the index of the row with the largest count, in first-seen order.
type side struct {
	at    map[procKey]int
	order []procKey
}

func (s *side) put(rows []Row, i int) {
	k := keyOf(&rows[i])
	cur, ok := s.at[k]
	if !ok {
		s.at[k] = i
		s.order = append(s.order, k)
		return
	}
	if rows[i].N >= rows[cur].N {
		s.at[k] = i
	}
}

func (s *side) list() []int {
	out := make([]int, 0, len(s.order))
	for _, k := range s.order {
		if i, ok := s.at[k]; ok {
			out = append(out, i)
		}
	}
	return out
}

func or0(p *int64) int64 {
	if p == nil {
		return 0
	}
	return *p
}

func strPtr(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

// Aggregate is frostline_runs.limits_hit: one entry per limit, hits first (most first), then limits only came near.
func Aggregate(rows []Row) []Entry {
	if len(rows) == 0 {
		return []Entry{}
	}
	type agg struct {
		name             string
		perPID, nearRows side
		first            int // index of the earliest hit row, -1 for none
	}
	aggs := make([]agg, 0, len(rows))
	idx := map[string]int{}
	for i := range rows {
		r := &rows[i]
		a, ok := idx[r.Name]
		if !ok {
			a = len(aggs)
			idx[r.Name] = a
			aggs = append(aggs, agg{name: r.Name, first: -1, perPID: side{at: map[procKey]int{}}, nearRows: side{at: map[procKey]int{}}})
		}
		e := &aggs[a]
		if r.Action == near {
			e.nearRows.put(rows, i)
		} else {
			e.perPID.put(rows, i)
		}
		if r.Action != near && (e.first < 0 || r.TUS != nil && (rows[e.first].TUS == nil || *r.TUS < *rows[e.first].TUS)) {
			e.first = i
		}
	}
	out := make([]Entry, 0, len(aggs))
	for k := range aggs {
		out = append(out, entry(rows, &aggs[k].perPID, &aggs[k].nearRows, aggs[k].name, aggs[k].first))
	}
	slices.SortStableFunc(out, func(a, b Entry) int {
		switch {
		case a.Hit != b.Hit:
			if a.Hit {
				return -1
			}
			return 1
		case a.Count != b.Count:
			if a.Count > b.Count {
				return -1
			}
			return 1
		default:
			return strings.Compare(a.Name, b.Name)
		}
	})
	return out
}

func entry(rows []Row, perPID, nearRows *side, name string, firstAt int) Entry {
	hit := len(perPID.order) > 0
	rs := nearRows.list()
	if hit {
		rs = perPID.list()
	}
	if len(rs) == 0 { // every limit has a row: unreachable
		return Entry{Name: name}
	}
	top := rs[0]
	for _, i := range rs[1:] {
		if rows[i].N > rows[top].N || rows[i].N == rows[top].N && or0(rows[i].Value) > or0(rows[top].Value) {
			top = i
		}
	}
	t := &rows[top]
	k, ok := registry[name]
	owner, what, means := k.owner, k.what, strPtr(k.means)
	if !ok {
		owner = t.Lane
		if owner == "" {
			owner = "unknown"
		}
		what, means = "a fixed bound of the Frostline layer (not in this kit's registry)", nil
	}
	first := t
	if firstAt >= 0 {
		first = &rows[firstAt]
	}
	var count int64
	var value *int64
	for _, i := range rs {
		if hit {
			count = saturatingAdd(count, rows[i].N) // guest-chosen counts never wrap (REVIEW-1595 N5)
		}
		if v := rows[i].Value; v != nil && (value == nil || *v > *value) {
			c := *v
			value = &c
		}
	}
	return Entry{Name: name, Hit: hit, Action: t.Action, Count: count, Value: value, Limit: t.Limit, Real: strPtr(t.Real),
		Proc: strPtr(t.Proc), PID: t.PID, Processes: len(rs), FirstTUS: first.TUS, Owner: owner, What: what, Means: means,
		Log: strPtr(t.File)}
}

func saturatingAdd(a, b int64) int64 {
	switch {
	case b > 0 && a > math.MaxInt64-b:
		return math.MaxInt64
	case b < 0 && a < math.MinInt64-b:
		return math.MinInt64
	}
	return a + b
}

func pyStr(p *int64) string {
	if p == nil {
		return "None"
	}
	return fmt.Sprint(*p)
}

func procText(e *Entry) string {
	if e.Proc != nil {
		return *e.Proc
	}
	return "pid " + pyStr(e.PID)
}

// Text is frostline_runs.limit_text: one plain line for an entry.
func Text(e *Entry) string {
	means := "None"
	if e.Means != nil {
		means = *e.Means
	}
	if e.Name == "guest-confinement-setup" {
		return fmt.Sprintf("NOT STARTED %s: guest-confinement-setup failed (Linux error %s); %s", procText(e), pyStr(e.Value), means)
	}
	if e.Hit {
		system := "not stated"
		if e.Real != nil {
			system = *e.Real
		}
		plural := "s"
		if e.Count == 1 {
			plural = ""
		}
		tail := ""
		if e.Means != nil {
			tail = "; " + *e.Means
		}
		return fmt.Sprintf("LIMIT HIT %s: %s %s at %s of %s (real system: %s), %d time%s in %s%s", e.Name, e.What, e.Action,
			pyStr(e.Value), pyStr(e.Limit), system, e.Count, plural, procText(e), tail)
	}
	return fmt.Sprintf("near a limit %s: %s reached %s of %s in %s (75 %% mark, nothing refused)", e.Name, e.What,
		pyStr(e.Value), pyStr(e.Limit), procText(e))
}

// Status is what status reports from the entries: limits_hit (the number of limits hit) and limits_note (their lines,
// at most NoteMax characters; nil when no limit was hit). present is false when the run has no limit entry at all, and
// status then reports no limits_note.
func Status(entries []Entry) (hits int, note *string, present bool) {
	var lines []string
	for i := range entries {
		if entries[i].Hit {
			hits++
			lines = append(lines, Text(&entries[i]))
		}
	}
	if joined := head(strings.Join(lines, "; "), NoteMax); joined != "" {
		note = &joined
	}
	return hits, note, len(entries) > 0
}

// The unit cgroup bounds frostline_cgroup reports (rows 9 and 12).
const (
	unitMemory = "unit-memory"
	unitPIDs   = "unit-pids"
	cgroupNear = 0.75
)

// cgroupNum is frostline_cgroup._num: the leading (signed) integer of a field, or absent. A record value that is not a
// string or a number (the writers never emit one) is absent.
func cgroupNum(raw json.RawMessage) *int64 {
	var text string
	if json.Unmarshal(raw, &text) != nil {
		var n json.Number
		dec := json.NewDecoder(strings.NewReader(string(raw)))
		dec.UseNumber()
		if dec.Decode(&n) != nil {
			return nil
		}
		text = n.String()
	}
	return leadingInt(strings.TrimFunc(text, pySpace))
}

func leadingInt(s string) *int64 {
	runes := []rune(s)
	i := 0
	if i < len(runes) && runes[i] == '-' {
		i++
	}
	j := i
	for j < len(runes) && unicode.Is(unicode.Nd, runes[j]) {
		j++
	}
	if j == i {
		return nil
	}
	v, ok := pyInt(string(runes[:j]))
	if !ok {
		return nil
	}
	return &v
}

// pyLines is str.splitlines.
func pyLines(s string) []string {
	var out []string
	start := 0
	runes := []rune(s)
	for i := 0; i < len(runes); i++ {
		switch runes[i] {
		case '\n', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
		case '\r':
			if i+1 < len(runes) && runes[i+1] == '\n' {
				out = append(out, string(runes[start:i]))
				i++
				start = i + 1
				continue
			}
		default:
			continue
		}
		out = append(out, string(runes[start:i]))
		start = i + 1
	}
	if start < len(runes) {
		out = append(out, string(runes[start:]))
	}
	return out
}

// cgroupEvents is frostline_cgroup._events: one `<key> <count>` per line.
func cgroupEvents(raw json.RawMessage) map[string]int64 {
	out := map[string]int64{}
	var text string
	if json.Unmarshal(raw, &text) != nil {
		return out
	}
	for _, l := range pyLines(text) {
		key, value, _ := strings.Cut(l, " ")
		if v := leadingInt(strings.TrimFunc(value, pySpace)); key != "" && v != nil {
			out[key] = *v
		}
	}
	return out
}

func cgroupRow(name, action string, value, limit *int64, n int64, source string) Row {
	return Row{Name: name, Lane: "canon", Proc: "unit", Value: value, Limit: limit, Real: "unbounded", Action: action, N: n,
		File: source}
}

func nearMax(peak, limit *int64) bool {
	return peak != nil && limit != nil && *limit != 0 && float64(*peak) >= cgroupNear*float64(*limit)
}

// CgroupRows is frostline_cgroup.rows on the `cgroup` record of a run's result.json or unit-cgroup.json: a row for a
// bound the device's unit hit (an OOM kill, a refused task) or came near (75 %). A record that is not an object gives
// none.
func CgroupRows(record json.RawMessage, source string) []Row {
	var rec struct {
		Files map[string]json.RawMessage `json:"files"`
	}
	if json.Unmarshal(record, &rec) != nil {
		return []Row{}
	}
	f := rec.Files
	memEv, pidsEv := cgroupEvents(f["memory.events"]), cgroupEvents(f["pids.events"])
	memPeak, memMax := cgroupNum(f["memory.peak"]), cgroupNum(f["memory.max"])
	pidsPeak, pidsMax := cgroupNum(f["pids.peak"]), cgroupNum(f["pids.max"])
	out := []Row{}
	switch {
	case memEv["oom_kill"] != 0:
		out = append(out, cgroupRow(unitMemory, "killed", memPeak, memMax, memEv["oom_kill"], source))
	case nearMax(memPeak, memMax):
		out = append(out, cgroupRow(unitMemory, near, memPeak, memMax, 1, source))
	}
	switch {
	case pidsEv["max"] != 0:
		out = append(out, cgroupRow(unitPIDs, "refused", pidsPeak, pidsMax, pidsEv["max"], source))
	case nearMax(pidsPeak, pidsMax):
		out = append(out, cgroupRow(unitPIDs, near, pidsPeak, pidsMax, 1, source))
	}
	return out
}

// Lookup is frostline_runs.LIMITS.get(name): who owns a bound and what it is. ok is false for a name the registry does not know.
func Lookup(name string) (owner, what string, ok bool) {
	k, ok := registry[name]
	return k.owner, k.what, ok
}
