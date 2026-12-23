package hostfacts

import (
	"bytes"
	"cmp"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"frostline/domain/lifecycle"
	"frostline/domain/observe"
	"frostline/internal/kithome"
	"frostline/internal/statelayout"
	"frostline/internal/teambox"
	"frostline/ports"
)

// What follows a stop's finish, in the core (frostline_commands.lifecycle._tail before L3b): the learned services, the
// first-touch tracer's abort and the warm pool's refill request; then the runtime's job that follows a clean stop (the
// order-record kick and the retention pass, `_cache-kick --after-down`), started and never waited for. All of it is advisory:
// what fails is said in its field.

const (
	lsDevice = "bgls" // frostline_core.LS_DEVICE: the LaunchServices prep's reserved device
	// deviceMax is frostline_core.DEVICE_MAX: the pool never holds more standbys than a host has devices.
	deviceMax = 16
	// warmPoolSizeDefault standbys of warmPoolIdleDefault idle minutes is the pool with no policy, on a box with
	// warmPoolMinMemGB of MemTotal (root 12-13: a standby takes 1.1 GB; an 8 GiB box, MemTotal ~7.7, fits 3 devices, where it is
	// a third of one). warmPoolIdleMax keeps a refill's --minutes (idle + the 60 a claim serves) within up's 1440.
	warmPoolSizeDefault = 1
	warmPoolIdleDefault = 10.0
	warmPoolMinMemGB    = 12.0
	warmPoolIdleMax     = 1440 - 60
	// WarmPoolFile is root's pool policy, in the one folder the namespace service binds read-only into the core's namespace
	// (frostline_nsd.POOL_DIR): the core reads it at each down, so a change needs no restart of the core.
	WarmPoolFile     = "/etc/frostline/pool/warm-pool"
	learnedStdoutMax = 16 << 20
	// jobStartTimeout is the start's context (checked before the fork and exec, the only part the core's stop waits for).
	jobStartTimeout = 5 * time.Second
	// jobHoldMax bounds how long one job holds the next back; the job itself runs on.
	jobHoldMax = 10 * time.Minute
)

var (
	// policyIdleRE is the idle minutes of the pool policy as Python's int() and float() read the plain ASCII ones (no hex, no inf).
	policyIdleRE = regexp.MustCompile(`^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?$`)
)

var servicesLaunchRE = regexp.MustCompile(`canon4\.19 launch: services=(True|False) auto=(True|False)`)

// tailIn is what the tail is told of its finish: whether it ended clean, whether the app was alive
// when the stop was asked, whether an earlier stop of the session was asked before it, and the pool epoch the begin read.
type tailIn struct {
	PoolEpoch   *int
	OK          bool
	AliveAtDown bool
	Again       bool
}

// tail adds what follows the finish of rec to out.
func (s *Stopper) tail(ctx context.Context, as ports.RunAs, w ports.StopSpec, rec map[string]any, in tailIn, out map[string]any) {
	// A second stop finds the app the first one ended, not an app that exited: it teaches nothing. MEASURED lab 5 12-17: 3 of 66
	// prepared devices were stopped twice within 0.75 s, and those 3 turned the services on for every later launch of the app.
	if !in.Again {
		if row := s.learnServices(ctx, as.Device, rec, in.AliveAtDown); row != nil { // canon4.19 goal 4
			out["services_learned"] = row
		}
	}
	traceAbort(rec) // lab 4 L4-0143
	if !in.OK || truthy(rec["dev_overlay"]) {
		return
	}
	if s.Jobs != nil { // lab 4 L4-0122 + round 8: an order-record pass that left apps pending starts again, the retention pass runs
		s.StartJob(ctx, as, ports.JobAfterDown)
	}
	if !w.NoRefill { // lab 3 v197: the warm pool boots this device's next standby
		if pool := s.requestRefill(ctx, as, rec, in.OK, in.PoolEpoch); pool != nil {
			out["warm_pool"] = pool
		}
	}
}

// readRunStdout is RUN/run/launch.stdout of a session's run, which must be a direct child of the runs folder (STATE/runs, or a lab
// tree's), read by readDeviceFile's rules from the runs folder's parent: at most limit bytes, a larger file refused.
func (s *Stopper) readRunStdout(ctx context.Context, run string, limit int64) ([]byte, error) {
	runs := filepath.Clean(s.runs())
	if run == "" || !filepath.IsAbs(run) || filepath.Clean(run) != run || filepath.Dir(run) != runs {
		return nil, fmt.Errorf("%w: %s is not a run folder", errDeviceFile, run)
	}
	return readDeviceFile(ctx, filepath.Dir(runs), s.uid(), filepath.Join(run, "run", "launch.stdout"), limit)
}

// learnServices is the deleted frostline_core._learn_services_at_down (testdata/stop_learn_golden.jsonl): an app launched without
// its services whose app was gone by its down is marked pending (its next launch gets them); a pending app keeps them when its app
// lived to its down, else goes back to off for good. It answers the row it wrote, nil when it wrote none, or {"error": why} when
// the rows could not be read.
func (s *Stopper) learnServices(ctx context.Context, device string, rec map[string]any, alive bool) map[string]any {
	if truthy(rec["dev_overlay"]) || device == bgDevice || device == lsDevice || !truthy(rec["app"]) || truthy(rec["xct"]) {
		return nil
	}
	app, _ := rec["app"].(map[string]any)
	bid, _ := app["bundle_id"].(string)
	variant, _ := rec["variant"].(string)
	for _, tok := range regexp.MustCompile(`[,+ ]+`).Split(variant, -1) {
		if tok == "services" || tok == "noservices" || tok == "noautoservices" {
			return nil
		}
	}
	run, _ := rec["run"].(string)
	if bid == "" || run == "" {
		return nil
	}
	raw, err := s.readRunStdout(ctx, run, learnedStdoutMax)
	if err != nil {
		return nil // a launch with no readable output (or one over the cap) taught nothing
	}
	// Python read it with read_text(errors='replace'): bytes that are not UTF-8 become U+FFFD and the rest still teaches. The 16 MiB
	// cap is kept on purpose (Python read any size): a launch's one line is far shorter, and a file that large is no launch output.
	stdout := strings.ToValidUTF8(string(raw), "\uFFFD")
	m := servicesLaunchRE.FindStringSubmatch(stdout)
	if m == nil || !truthy(rec["ready_at"]) {
		return nil
	}
	// lab 3 v197: a launch that never ran its app teaches nothing, nor does an unclaimed standby's
	standby, _ := rec["standby"].(map[string]any)
	if truthy(rec["runner_error"]) || truthy(rec["standby"]) && !truthy(standby["claimed_at"]) {
		return nil
	}
	s.learnedMu.Lock()
	defer s.learnedMu.Unlock()
	all, err := s.learnedAll()
	if err != nil {
		return map[string]any{"error": truncRunes(err.Error(), 200)}
	}
	cur, _ := all[bid].(map[string]any)
	var row map[string]any
	switch on := m[1] == "True"; {
	case rec["services_learned"] == "pending":
		row = map[string]any{}
		for k, v := range cur {
			row[k] = v
		}
		row["state"], row["checked"] = "off", rec["id"]
		if alive {
			row["state"] = "on"
		}
	case !on && !alive && len(cur) == 0:
		row = map[string]any{"state": "pending", "why": "the app exited without the services (session " + pyStr(rec["id"]) + ")"}
	default:
		return nil
	}
	put := map[string]any{"t": observe.PyFloat(epochS(s.now()))}
	for k, v := range row {
		if k != "t" {
			put[k] = v
		}
	}
	all[bid] = put
	if !s.learnedWrite(all, bid) {
		return nil // a row that is not in the file was not learned
	}
	return row
}

// learnedFile is the learned rows' file. Its "-2" began with the stop that reads the app's launch unit: before it, every live app
// read as gone at its down, so the rows of an older file are not kept (frostline_core.SERVICES_LEARNED names the same file).
const learnedFile = "services-learned-2.json"

func (s *Stopper) learnedPath() string { return filepath.Join(s.agent(), learnedFile) }

// learnedAll is frostline_core._learned_all: the learned rows, none when the file is missing or not JSON. A file that is JSON but
// not an object is an error (Python's row lookup raised on it), and nothing is written over it.
func (s *Stopper) learnedAll() (map[string]any, error) {
	raw, err := os.ReadFile(s.learnedPath())
	if err != nil {
		return map[string]any{}, nil //nolint:nilerr // no file is no rows
	}
	var v any
	dec := json.NewDecoder(bytes.NewReader(nonFiniteAsOverflow(raw)))
	dec.UseNumber()
	if dec.Decode(&v) != nil {
		return map[string]any{}, nil //nolint:nilerr // a file that is not JSON is no rows
	}
	all, ok := v.(map[string]any)
	if !ok {
		return nil, errors.New(learnedFile + " is not an object")
	}
	for k, row := range all { // a row that cannot be written back (an overflowing number, a NaN) is dropped alone, never the file
		if pyDumpsIndent(&bytes.Buffer{}, row, " ") != nil {
			delete(all, k)
		}
	}
	return all, nil
}

// nonFiniteAsOverflow reads the NaN, Infinity and -Infinity that Python's json.loads accepts (and Go's decoder refuses outright, which
// would lose every row of the file) as 1e999, a number pyDumpsIndent cannot write: learnedAll then drops that row and keeps the rest.
func nonFiniteAsOverflow(raw []byte) []byte {
	var out []byte
	inString := false
	for i := 0; i < len(raw); i++ {
		c := raw[i]
		switch {
		case inString:
			out = append(out, c)
			if c == '\\' && i+1 < len(raw) {
				i++
				out = append(out, raw[i])
			} else if c == '"' {
				inString = false
			}
		case c == '"':
			inString = true
			out = append(out, c)
		default:
			skip := 0
			for _, word := range []string{"NaN", "Infinity"} {
				if bytes.HasPrefix(raw[i:], []byte(word)) {
					skip = len(word)
				}
			}
			if skip == 0 {
				out = append(out, c)
				continue
			}
			out = append(out, "1e999"...) // a leading '-' already in out makes -Infinity the overflow too
			i += skip - 1
		}
	}
	return out
}

// learnedWrite is the deleted frostline_core._learned_put's write: the whole file as json.dumps(indent=1, sort_keys=True), replaced
// whole. A row that cannot be written is left out alone. It answers whether the file now holds bid's row: a write that fails is
// dropped, as Python drops it, but the stop must not then say it learned.
func (s *Stopper) learnedWrite(all map[string]any, bid string) bool {
	for k, row := range all {
		if pyDumpsIndent(&bytes.Buffer{}, row, " ") != nil {
			delete(all, k)
		}
	}
	if _, ok := all[bid]; !ok {
		return false
	}
	var b bytes.Buffer
	if pyDumpsIndent(&b, all, "") != nil {
		return false
	}
	b.WriteByte('\n')
	if os.MkdirAll(s.agent(), 0o755) != nil { //nolint:gosec // AGENT_ROOT, the launch reads it
		return false
	}
	// every stop of the core writes here; launch.py reads it
	return replace(s.learnedPath(), ".services-learned-2.*", b.Bytes()) == nil
}

// pyDumpsIndent writes v as Python's json.dumps(v, indent=1, sort_keys=True) writes what json.loads read (ensure_ascii; a
// number keeps the text it had unless Python would write its float otherwise).
func pyDumpsIndent(b *bytes.Buffer, v any, indent string) error {
	inner := indent + " "
	switch x := v.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		b.WriteString(map[bool]string{true: "true", false: "false"}[x])
	case string:
		observe.WritePyString(b, x)
	case observe.PyFloat:
		text, err := x.MarshalJSON()
		if err != nil {
			return fmt.Errorf("a float: %w", err)
		}
		b.Write(text)
	case json.Number:
		if !strings.ContainsAny(x.String(), ".eE") {
			b.WriteString(x.String())
			return nil
		}
		f, err := x.Float64()
		if err != nil {
			return fmt.Errorf("a number: %w", err)
		}
		return pyDumpsIndent(b, observe.PyFloat(f), indent)
	case []any:
		if len(x) == 0 {
			b.WriteString("[]")
			return nil
		}
		b.WriteString("[\n")
		for i, e := range x {
			if i > 0 {
				b.WriteString(",\n")
			}
			b.WriteString(inner)
			if err := pyDumpsIndent(b, e, inner); err != nil {
				return err
			}
		}
		b.WriteString("\n" + indent + "]")
	case map[string]any:
		if len(x) == 0 {
			b.WriteString("{}")
			return nil
		}
		keys := make([]string, 0, len(x))
		for k := range x {
			keys = append(keys, k)
		}
		sort.Slice(keys, func(i, j int) bool { return slices.Compare([]rune(keys[i]), []rune(keys[j])) < 0 })
		b.WriteString("{\n")
		for i, k := range keys {
			if i > 0 {
				b.WriteString(",\n")
			}
			b.WriteString(inner)
			observe.WritePyString(b, k)
			b.WriteString(": ")
			if err := pyDumpsIndent(b, x[k], inner); err != nil {
				return err
			}
		}
		b.WriteString("\n" + indent + "}")
	default:
		return fmt.Errorf("no JSON form for %T", v)
	}
	return nil
}

// traceAbort is the deleted frostline_core._trace_abort: a session that started a first-touch tracer and ends with no first UI and
// no stop file tells the tracer to quit without a record (readahead.trace polls STOP.abort). "No stop file" is os.path.exists, as
// the tracer reads it: a dangling link at the stop path is none (Stat follows it). The path is in the box's readahead folder
// under a name with a random token, in the record the core wrote; only the core's own uid (and root) can create entries there, the
// guest kept out by its sandbox, and planting a link at the stop path can then only make the abort fire. The marker itself is never made through a link: O_NOFOLLOW refuses a link at STOP.abort.
func traceAbort(rec map[string]any) {
	stop, _ := rec["readahead_trace_stop"].(string)
	if stop == "" || truthy(rec["first_ui"]) {
		return
	}
	if _, err := os.Stat(stop); err == nil {
		return
	}
	fd, err := syscall.Open(stop+".abort", syscall.O_WRONLY|syscall.O_CREAT|syscall.O_NOFOLLOW|syscall.O_CLOEXEC|syscall.O_NONBLOCK, 0o666)
	if err == nil {
		_ = syscall.Close(fd)
	}
}

// poolConfig is the warm pool's one decision, made at a down: the pool's size per host and an unclaimed standby's idle minutes,
// and `from`, the source that won. The refill step is handed it in its request (requestRefill) and reads no policy of its own.
//
// The box's policy is the ceiling: root's WarmPoolFile, else the default (poolDefault: off on a team box or a small one). A policy
// file that is there but unusable or untrusted turns the pool off and says why. The caller's FROSTLINE_WARM_POOL (verbs.json
// env_keep: it reaches the core with each call) may only lower the ceiling for that caller's own refills: a smaller size, fewer
// idle minutes, or 0 for off. A value above the ceiling is clamped to it and `from` says so, so one member of a team box cannot
// pool standbys the box's administrator did not allow. An unusable caller value turns that caller's refills off. The core's own
// service environment (systemctl --user set-environment) is never read: only the call's environment and root's file count.
func (s *Stopper) poolConfig(env map[string]string) map[string]any {
	box := s.boxPool()
	raw, asked := env["FROSTLINE_WARM_POOL"]
	if !asked || box["error"] != nil {
		return box
	}
	const src = "FROSTLINE_WARM_POOL"
	size, idle, given, why := parsePool(raw)
	if why != "" {
		return poolOff(src, why)
	}
	ceil, _ := box["size"].(int)
	ceilIdle, _ := box["idle_min"].(observe.PyFloat)
	if !given {
		idle = float64(ceilIdle)
	}
	if size <= ceil && idle <= float64(ceilIdle) {
		return map[string]any{"size": size, "idle_min": observe.PyFloat(idle), "from": src}
	}
	size, idle = min(size, ceil), min(idle, float64(ceilIdle))
	return map[string]any{"size": size, "idle_min": observe.PyFloat(idle),
		"from": fmt.Sprintf("%s %s, clamped to %d standby(s) of %s min by %s", src, observe.PyRepr(strings.TrimFunc(raw, pySpace)),
			ceil, strconv.FormatFloat(float64(ceilIdle), 'g', -1, 64), box["from"])}
}

// PoolDecision is poolConfig for a caller's environment, as `doctor` shows it without a down.
func (s *Stopper) PoolDecision(env map[string]string) lifecycle.PoolDecision {
	cfg := s.poolConfig(env)
	d := lifecycle.PoolDecision{}
	d.Size, _ = cfg["size"].(int)
	idle, _ := cfg["idle_min"].(observe.PyFloat)
	d.IdleMin = float64(idle)
	d.From, _ = cfg["from"].(string)
	d.Error, _ = cfg["error"].(string)
	return d
}

// boxPool is the box's own pool policy, the ceiling of every caller's: root's file, else the default.
func (s *Stopper) boxPool() map[string]any {
	src := s.poolFile()
	text, err := readPoolPolicy(src)
	if err != "" {
		return poolOff(src, err+": the pool is off")
	}
	if text == nil {
		return s.poolDefault()
	}
	size, idle, _, why := parsePool(*text)
	if why != "" {
		return poolOff(src, why)
	}
	return map[string]any{"size": size, "idle_min": observe.PyFloat(idle), "from": src}
}

func poolOff(from, why string) map[string]any {
	return map[string]any{"size": 0, "idle_min": observe.PyFloat(warmPoolIdleDefault), "from": from, "error": why}
}

// parsePool reads a policy "N [IDLE_MIN]" (a comma is a space): the size (at most deviceMax), the idle minutes (the default when
// none is given) and whether they were given, or why the text is unusable.
func parsePool(raw string) (size int, idle float64, idleGiven bool, why string) {
	bits := strings.FieldsFunc(strings.ReplaceAll(raw, ",", " "), pySpace)
	idle, good := warmPoolIdleDefault, len(bits) >= 1 && len(bits) <= 2
	if good {
		n, err := strconv.Atoi(bits[0])
		size, good = n, err == nil && n >= 0
	}
	if good && len(bits) > 1 {
		f, err := strconv.ParseFloat(bits[1], 64)
		good = policyIdleRE.MatchString(bits[1])
		idle, good = f, good && err == nil && !math.IsInf(f, 0) && !math.IsNaN(f) && f > 0 && f <= warmPoolIdleMax
		idleGiven = true
	}
	if !good {
		shown := []rune(strings.TrimFunc(raw, pySpace))
		shown = shown[:min(len(shown), 40)]
		return 0, 0, false, fmt.Sprintf(`unusable %s (want "N [IDLE_MIN]", N >= 0, 0 < IDLE_MIN <= %d): the pool is off`,
			observe.PyRepr(string(shown)), warmPoolIdleMax)
	}
	return min(size, deviceMax), idle, idleGiven, ""
}

// poolDefault is the pool with no policy file, on what s.PoolHost reads of the host.
func (s *Stopper) poolDefault() map[string]any {
	host := s.PoolHost
	if host == nil {
		host = hostPoolFacts
	}
	gib, team := host()
	why := ""
	switch {
	case team:
		why = "a team box: each member keeps its own pool and another member's up cannot evict it"
	case gib < warmPoolMinMemGB:
		why = fmt.Sprintf("MemTotal %.1f GiB < %g GiB: a standby would take memory a device needs", gib, warmPoolMinMemGB)
	}
	if why != "" {
		return map[string]any{"size": 0, "idle_min": observe.PyFloat(warmPoolIdleDefault), "from": "default (" + why + ")"}
	}
	return map[string]any{"size": warmPoolSizeDefault, "idle_min": observe.PyFloat(warmPoolIdleDefault),
		"from": fmt.Sprintf("default (MemTotal %.1f GiB >= %g GiB)", gib, warmPoolMinMemGB)}
}

// TeamBox is whether this is a box of several accounts (teambox.Is on its own records).
func TeamBox() bool { return teambox.Is(teambox.NamespaceRecord, teambox.File) }

// Team is TeamBox for a rule that is tested with either answer: what Says says, else what the box's records say.
type Team struct{ Says func() bool }

// Is answers for this box.
func (t Team) Is() bool {
	if t.Says != nil {
		return t.Says()
	}
	return TeamBox()
}

// hostPoolFacts is frostline_core._mem_total_gb (physical memory in GiB) and frostline_config.team_box() (an unreadable
// record says team).
func hostPoolFacts() (float64, bool) {
	var info unix.Sysinfo_t
	gib := 0.0
	if unix.Sysinfo(&info) == nil {
		gib = float64(info.Totalram) * float64(info.Unit) / (1 << 30)
	}
	return gib, TeamBox()
}

func pySpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }

func (s *Stopper) poolFile() string {
	if s.PoolPolicy != "" {
		return s.PoolPolicy
	}
	return WarmPoolFile
}

// readPoolPolicy is the policy's text, nil when there is none, or why it cannot be trusted or read: a regular file owned by root
// or this account, writable by no one else, in a folder that is the same (the bind shows the host's own owner and mode) and is
// still linked (a folder replaced on the host is not the one bound).
func readPoolPolicy(path string) (*string, string) {
	var st syscall.Stat_t
	dir := filepath.Dir(path)
	if err := syscall.Lstat(dir, &st); err != nil {
		if errors.Is(err, syscall.ENOENT) {
			return nil, ""
		}
		return nil, fmt.Sprintf("cannot read %s (%s)", dir, strerror(err))
	}
	switch {
	case st.Mode&syscall.S_IFMT != syscall.S_IFDIR:
		return nil, dir + " is not a folder"
	case st.Nlink == 0: // a bind follows the inode: an admin's rm -r and mkdir left the namespace the deleted folder
		return nil, dir + " was replaced after the core's namespace was made, which still shows the old, deleted one: " +
			"restart the core (" + kithome.RestartCore + ")"
	case st.Mode&0o022 != 0:
		return nil, fmt.Sprintf("%s is writable by group or others (mode %03o)", dir, st.Mode&0o777)
	case st.Uid != 0 && st.Uid != uint32(os.Geteuid()): //nolint:gosec // a uid
		return nil, fmt.Sprintf("%s belongs to uid %d, not root or this service", dir, st.Uid)
	}
	if err := syscall.Lstat(path, &st); err != nil {
		if errors.Is(err, syscall.ENOENT) {
			return nil, ""
		}
		return nil, fmt.Sprintf("cannot read %s (%s)", path, strerror(err))
	}
	switch {
	case st.Mode&syscall.S_IFMT != syscall.S_IFREG:
		return nil, path + " is not a regular file"
	case st.Mode&0o022 != 0:
		return nil, fmt.Sprintf("%s is writable by group or others (mode %03o)", path, st.Mode&0o777)
	case st.Uid != 0 && st.Uid != uint32(os.Geteuid()): //nolint:gosec // a uid
		return nil, fmt.Sprintf("%s belongs to uid %d, not root or this service", path, st.Uid)
	}
	b, err := os.ReadFile(path) //nolint:gosec // the box's pool policy, checked above
	if err != nil {
		return nil, fmt.Sprintf("cannot read %s (%s)", path, strerror(err))
	}
	text := strings.ToValidUTF8(string(b), "�")
	return &text, ""
}

// strerror is what Python's OSError.strerror says of an error: the C library's words for its errno.
func strerror(err error) string {
	var errno syscall.Errno
	if !errors.As(err, &errno) {
		return err.Error()
	}
	text := errno.Error()
	r, size := utf8.DecodeRuneInString(text)
	return string(unicode.ToUpper(r)) + text[size:]
}

// refillApp is the staged app a down after which the device gets a standby boots (a
// named device's app session that reached its UI and was stopped cleanly), "" for any other.
func (s *Stopper) refillApp(device string, rec map[string]any, ok bool) string {
	if device == "" || device == bgDevice || device == lsDevice || !ok {
		return ""
	}
	standby, _ := rec["standby"].(map[string]any)
	if truthy(rec["standby"]) && !truthy(standby["claimed_at"]) {
		return "" // a standby (stopped by its user, expiry, pressure or the pool) never refills itself
	}
	if !truthy(rec["app"]) || rec["ui"] == false || truthy(rec["runner_error"]) || !truthy(rec["ready_at"]) {
		return ""
	}
	if truthy(rec["xct"]) || truthy(rec["exec_host"]) || truthy(rec["time_scale"]) {
		return ""
	}
	app, _ := rec["app"].(map[string]any)
	dir, _ := app["dir"].(string)
	name, _ := app["app_name"].(string)
	if !truthy(app["dir"]) || !truthy(app["app_name"]) || dir == "" || name == "" {
		return ""
	}
	staged := filepath.Join(dir, "expanded", name)
	if !s.stagedApp(staged) {
		return ""
	}
	return staged
}

// stagedApp is frostline_warm_pool._pool_staged_app: PATH is an app this host staged (under STATE/frostline-apps, no link and no
// .. on the way) with its Info.plist.
func (s *Stopper) stagedApp(path string) bool {
	if !filepath.IsAbs(path) || slices.Contains(strings.Split(path, "/"), "..") {
		return false
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil || resolved != filepath.Clean(path) {
		return false
	}
	root, err := filepath.EvalSymlinks(filepath.Join(s.State, "frostline-apps"))
	if err != nil || !strings.HasPrefix(resolved, root+"/") {
		return false
	}
	info, err := os.Stat(filepath.Join(resolved, "Info.plist"))
	if err != nil || info == nil {
		return false
	}
	return info.Mode().IsRegular()
}

// requestRefill: after a down that ended an eligible session, a standby is asked for on this device (the request written under
// the device's pool lock, unless an up began on it during the down), and the refill the core runs as its own step reads it back,
// with this down's pool decision (poolConfig) in it as `pool`. Advisory: nil when there is nothing to say.
func (s *Stopper) requestRefill(ctx context.Context, as ports.RunAs, rec map[string]any, ok bool, epoch *int) map[string]any {
	cfg := s.poolConfig(as.Env)
	if why, bad := cfg["error"]; bad {
		return map[string]any{"skipped": "pool off", "error": why}
	}
	if cfg["size"].(int) <= 0 { //nolint:forcetypeassert // poolConfig's own
		return map[string]any{"skipped": "pool off (" + cfg["from"].(string) + ")"} //nolint:forcetypeassert // poolConfig's own
	}
	app := s.refillApp(as.Device, rec, ok)
	if app == "" || s.Kit == nil { // a state with no kit custody (the lab route) starts no refill
		return nil
	}
	dir := statelayout.DeviceRoot(s.State, as.Device)
	unlock, err := s.lock(ctx, filepath.Join(dir, "pool.lock"), as.Device)
	if err != nil {
		return map[string]any{"skipped": "the device pool lock stayed held"}
	}
	var rnd [4]byte
	src := s.random
	if src == nil {
		src = rand.Reader
	}
	_, _ = io.ReadFull(src, rnd[:])
	token := strconv.FormatInt(int64(epochS(s.now())*1000), 16) + "-" + hex.EncodeToString(rnd[:]) // int(time.time() * 1000): the float, truncated
	written, werr := func() (bool, error) {
		defer unlock()
		if epoch == nil || readEpoch(dir) != *epoch {
			return false, nil
		}
		var req bytes.Buffer
		req.WriteString(`{"token": `)
		observe.WritePyString(&req, token)
		req.WriteString(`, "app": `)
		observe.WritePyString(&req, app)
		req.WriteString(`, "kit": `)
		observe.WritePyString(&req, s.warmKitID())
		t, _ := observe.PyFloat(epochS(s.now())).MarshalJSON()
		req.WriteString(`, "t": ` + string(t) + `, "after_session": `)
		if id, isStr := rec["id"].(string); isStr {
			observe.WritePyString(&req, id)
		} else {
			req.WriteString("null")
		}
		req.WriteString(`, "boot_id": `)
		observe.WritePyOptional(&req, s.bootID())
		pool, perr := json.Marshal(cfg) // size, idle_min and from: what the refill boots (frostline_warm_pool._pool_refill)
		if perr != nil {
			return false, fmt.Errorf("the refill's pool decision: %w", perr)
		}
		req.WriteString(`, "pool": `)
		req.Write(pool)
		req.WriteString("}")
		// written through a temporary file of its own, never through a link at a pid-named one
		return true, replace(filepath.Join(dir, "pool-refill.json"), ".pool-refill.*", req.Bytes())
	}()
	if werr != nil {
		return map[string]any{"error": truncRunes(werr.Error(), 200)}
	}
	if !written {
		return map[string]any{"skipped": "an up began on this device during the down"}
	}
	// one way to start a supervisor: the core runs the refill as its own step, so the standby's supervisor gets a control channel
	// like any other (#2603)
	s.Kit.StartRefill(ctx, as, token)
	return map[string]any{"requested": token, "pool": cfg}
}

// readEpoch is frostline_warm_pool._pool_epoch: how many ups began on the device (0 when unreadable).
func readEpoch(dir string) int {
	b, err := os.ReadFile(filepath.Join(dir, "pool-epoch")) //nolint:gosec // the device's own epoch file
	if err != nil {
		return 0
	}
	text := strings.TrimFunc(string(b), pySpace)
	if text == "" {
		return 0
	}
	n, err := strconv.Atoi(text)
	if err != nil {
		return 0
	}
	return n
}

// warmKitID is frostline_warm_pool._warm_kit_id: the kit a standby boots from (its manifest, recipe, the launch's sources, and the
// box's machine.json), hashed.
func (s *Stopper) warmKitID() string {
	h := sha256.New()
	kit := ""
	if s.Kit != nil {
		kit = s.Kit.KitHome()
	}
	stack := filepath.Join(kit, "stack")
	for _, f := range []string{
		filepath.Join(kit, "KIT-MANIFEST.sha256"), filepath.Join(stack, "core.json"),
		filepath.Join(stack, "runner", "launch.py"), filepath.Join(stack, "runner", "run.py"), filepath.Join(stack, "runner", "run.sh"),
		filepath.Join(stack, "tools", "frostline.py"), filepath.Join(s.State, "machine.json"),
	} {
		if b, err := os.ReadFile(f); err == nil { //nolint:gosec // the kit's own files
			h.Write(b)
		} else {
			h.Write([]byte("-"))
		}
		h.Write([]byte{0})
	}
	return hex.EncodeToString(h.Sum(nil))[:20]
}

// AfterUp implements ports.AfterLaunch: the records' retention pass, when its stamp says one is due (retentionDue). It needs no
// device: the job runs as the caller, with the caller's environment.
func (s *Stopper) AfterUp(ctx context.Context, as ports.RunAs) {
	if s.Jobs != nil && retentionDue(s.State, as.Env, s.now()) {
		s.StartJob(ctx, ports.RunAs{Env: as.Env}, ports.JobRetention)
	}
}

// orderDueMax is the latest a recording is ever noted ahead (frostline_core.REORDER_QUIET_S is 300 s); past it the clock went back.
const orderDueMax = time.Hour

// StartDue implements ports.DueStarter: it reads the noted time (AGENT/bgcache.due, frostline_core.BG_DUE). While a device is up it
// moves that time itself, by the pause the note asks for: the job would start a Python process only to do the same.
func (s *Stopper) StartDue(ctx context.Context) {
	if s.Jobs == nil {
		return
	}
	path := filepath.Join(s.agent(), "bgcache.due")
	due := readJSON(path)
	if due == nil || due["at"] == nil {
		return
	}
	now := float64(s.now().UnixNano()) / 1e9
	if ahead := num(due["at"]) - now; ahead > 0 && ahead <= orderDueMax.Seconds() {
		return
	}
	up, err := s.Records.DeviceUp(ctx)
	if err != nil { // no answer from the store is never a quiet host: the next minute asks again
		return
	}
	if quiet := num(due["quiet_s"]); up && quiet > 0 {
		later := map[string]any{"at": math.Round((now+quiet)*10) / 10, "why": "a device is up", "quiet_s": due["quiet_s"]}
		if b, err := json.Marshal(later); err == nil {
			_ = replace(path, ".bgcache.due.*", b) // not written: the next minute does it
		}
		return
	}
	s.StartJob(ctx, ports.RunAs{}, ports.JobOrderDue)
}

// StartJob starts a runtime job (the one after a clean stop, ports.JobAfterDown, or a due retention pass, ports.JobRetention), one
// at a time: while one runs, a second would find the same work (both run the retention pass), so it is skipped (the next stop or
// launch asks again). The start is a task of the core's drain (Background): a stop of the core waits for a start in flight,
// bounded by jobStartTimeout, never for the job, and starts none once it is stopping.
func (s *Stopper) StartJob(ctx context.Context, as ports.RunAs, job ports.Job) {
	if !s.kicking.CompareAndSwap(false, true) {
		return
	}
	start := func() {
		sctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), jobStartTimeout)
		defer cancel()
		started, err := s.Jobs.Start(sctx, as, job)
		if err != nil || started.Exited == nil {
			s.kicking.Store(false)
			return
		}
		hold := cmp.Or(s.JobHold, jobHoldMax)
		go func() { // not a drain task: the job outlives a core that stops
			select {
			case <-started.Exited:
			case <-time.After(hold): // a job that hangs holds back the next stop's for this long at most, and is left running
			}
			s.kicking.Store(false)
		}()
	}
	if s.Background == nil {
		go start()
	} else if !s.Background(start) {
		s.kicking.Store(false)
	}
}
