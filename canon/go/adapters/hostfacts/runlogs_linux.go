package hostfacts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"

	"golang.org/x/sys/unix"

	"frostline/domain/limits"
	"frostline/domain/model"
)

// The bounds of frostline_runs.limit_log_files, and the core's own (REVIEW-1595 B1-B5).
const (
	limitScanFiles   = 96
	limitBlock       = 1 << 20
	recordLimit      = 4 << 20 // launch.stdout and unit-cgroup.json, which the host writes
	guestRecordLimit = 1 << 20 // result.json, in the guest-writable app record (a real one is about 17 KiB)
	dirBatch         = 256
	entryCost        = 256 // cache bytes counted for one log's or record's entry, besides its rows
	rowCost          = 192 // cache bytes counted for one row, besides its text (a Row and its four numbers)
	cachedRecords    = 8   // records one run's cache keeps
)

// limitBounds are the bounds of a read: every loop a guest can lengthen counts toward one of them, per call, and the
// cache's memory is bounded across all runs (the package's tests lower them).
type limitBounds struct {
	callBytes   int64 // new log bytes one call reads; the rest waits for the next call
	cacheBytes  int64 // rows and entries the cache holds across all runs; the least recently read runs go first
	rowsMax     int   // limit rows of one run, per side (frostline_runs.LIMIT_ROWS_MAX)
	triesMax    int   // mark lines one side of a run's logs may parse, valid or not
	callEntries int   // folder entries one call lists, across every folder it looks in
	subdirs     int   // generation and log subfolders one call visits
	cacheRuns   int   // runs the cache holds
}

func defaultLimitBounds() limitBounds {
	return limitBounds{callBytes: 64 << 20, cacheBytes: 64 << 20, rowsMax: 4000, triesMax: 8000, callEntries: 16384,
		subdirs: 64, cacheRuns: 256}
}

var errOutsideState = errors.New("path outside the state folder")

// RunLimitsResult is a run's limit rows, and whether the read was partial (more folder entries, subfolders or logs than
// one call looks at, more new log bytes than it reads, or the call's deadline): the next call goes on from there.
type RunLimitsResult struct {
	Rows    []limits.Row
	Partial bool
}

// LimitCache keeps, per run, how far each of its logs has been read and the limit rows found so far: the in-memory
// equivalent of frostline_runs' limit-hits.json offsets, so a status call reads only what was written since the last
// one and status stays a pure reader on disk. A run stays while its bytes fit (an ended run's answer stays cheap and
// whole); the least recently read runs go first.
type LimitCache struct {
	runs   map[string]*runCache
	order  []string
	bounds limitBounds
	mu     sync.Mutex
}

type fileKey [3]uint64 // device, inode, birth time (ns; 0 where the filesystem keeps none)

type fileCache struct {
	rows   []limits.Row
	offset int64
	tries  int // mark lines parsed so far, valid or not
}

type record struct {
	ctl  string
	rows []limits.Row
	sum  [sha256.Size]byte // of the bytes it was decoded from
}

type runCache struct {
	files   map[fileKey]*fileCache
	records map[string]record
	lock    chan struct{} // one reader of a run at a time; a call waits for it only until its deadline
	bytes   atomic.Int64
}

// NewLimitCache makes an empty cache.
func NewLimitCache() *LimitCache {
	return &LimitCache{runs: map[string]*runCache{}, bounds: defaultLimitBounds()}
}

func (c *LimitCache) run(run string) *runCache {
	c.mu.Lock()
	defer c.mu.Unlock()
	if rc, ok := c.runs[run]; ok {
		c.order = append(slices.DeleteFunc(c.order, func(r string) bool { return r == run }), run)
		return rc
	}
	rc := &runCache{files: map[fileKey]*fileCache{}, records: map[string]record{}, lock: make(chan struct{}, 1)}
	c.runs[run] = rc
	c.order = append(c.order, run)
	c.evict(run)
	return rc
}

// settle evicts runs other than keep, least recently read first, while the cache holds more than its bounds.
func (c *LimitCache) settle(keep string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.evict(keep)
}

func (c *LimitCache) evict(keep string) {
	var total int64
	for _, rc := range c.runs {
		total += rc.bytes.Load()
	}
	for i := 0; i < len(c.order) && (len(c.order) > c.bounds.cacheRuns || total > c.bounds.cacheBytes); {
		if c.order[i] == keep {
			i++
			continue
		}
		if rc, ok := c.runs[c.order[i]]; ok && rc != nil {
			total -= rc.bytes.Load()
		}
		delete(c.runs, c.order[i])
		c.order = slices.Delete(c.order, i, i+1)
	}
}

// cost is the cache bytes a run holds: its entries, and its rows with their text (cut and copied by ParseLine).
func (rc *runCache) cost() int64 {
	n := int64(len(rc.records)) * entryCost
	for _, fc := range rc.files {
		n += entryCost
		for i := range fc.rows {
			r := &fc.rows[i]
			n += rowCost + int64(len(r.Name)+len(r.Lane)+len(r.Proc)+len(r.Real)+len(r.Action))
		}
	}
	for _, m := range rc.records {
		n += int64(len(m.rows))*rowCost + int64(len(m.ctl))
	}
	return n
}

// RunLimits reads the limit rows of a run as frostline_runs.run_limits does: the limit lines of the run's logs (the app
// record, the launcher's log and the device's service logs), then the unit cgroup rows of the app record's result.json
// and the controller's unit-cgroup.json. Every file and folder is opened beneath the pinned state folder with no link on
// the way and no controlling terminal; a guest's log also with one link only (the app record and the frames folder are
// guest-writable); anything else is not read. The run's own logs (the files the host writes in the run folder) take
// their listing, file slots, bytes and rows first. With a cache, each log is read from where the last call stopped.
func (h Host) RunLimits(ctx context.Context, run string, appRunPath, framesPath model.GuestPath, cache *LimitCache) (RunLimitsResult, error) {
	// ruling 36 open (archtest): the in-core fallback still reads the guest's folders itself; P2 moves it onto the door
	appRun, frames := appRunPath.UnsafeGuestPath(), framesPath.UnsafeGuestPath()
	if !filepath.IsAbs(h.State) || filepath.Clean(h.State) != h.State || h.State == "/" {
		return RunLimitsResult{}, errOutsideState
	}
	root, err := openControlDirectory(ctx, model.NewHostPath(h.State))
	if err != nil {
		return RunLimitsResult{}, fmt.Errorf("pin state: %w", err)
	}
	defer unix.Close(root) //nolint:errcheck // release pinned root
	if cache == nil {
		cache = NewLimitCache()
	}
	rc := cache.run(run)
	select {
	case rc.lock <- struct{}{}:
	case <-ctx.Done():
		return RunLimitsResult{}, fmt.Errorf("wait for the run's reader: %w", ctx.Err())
	}
	defer func() { <-rc.lock }()
	l := logList{root: root, state: h.State, bounds: cache.bounds, entries: cache.bounds.callEntries}
	files := l.pick(l.candidates(run, appRun, frames))
	defer func() {
		for _, f := range files {
			_ = f.f.Close()
		}
	}()
	scanned := l.scan(ctx, rc, files) // always: a partial listing still scans what it found
	partial := l.partial || scanned
	rows := assemble(rc, files, l.bounds.rowsMax)
	if appRun != "" {
		rows = append(rows, l.cgroupRows(rc, filepath.Join(appRun, "result.json"), guestRecordLimit)...)
	}
	if ctl := l.controllerCgroup(rc, run); ctl != "" {
		rows = append(rows, l.cgroupRows(rc, ctl, recordLimit)...)
	}
	rc.bytes.Store(rc.cost())
	cache.settle(run)
	return RunLimitsResult{Rows: rows, Partial: partial}, nil
}

type candidate struct {
	dir, name string
	host      bool // directly in the run folder, which only the host writes (its subfolders hold copies of guest logs)
}

type logFile struct {
	f     *os.File
	name  string
	key   fileKey
	size  int64
	order int
	host  bool
}

type logList struct {
	state   string
	bounds  limitBounds
	root    int
	entries int // folder entries this call may still list
	subdirs int // subfolders this call visited
	partial bool
}

// candidates is limit_log_files' order: the app record's and the run's named logs, their other logs and generation
// folders, then the service logs (a live device's own copy last), each marked when it is directly in the run folder.
// The run folder is listed first, so a guest's folders cannot use up the call's listing budget before it.
func (l *logList) candidates(run, appRun, frames string) []candidate {
	var out []candidate
	var tops []string
	for _, p := range []string{appRun, run} {
		if p != "" {
			tops = append(tops, p)
		}
	}
	listed := map[string][]entry{}
	if run != "" {
		listed[run] = l.names(run)
	}
	for _, top := range tops {
		for _, name := range []string{"stderr.log", "server.log", "stdout.log", "run-sh.log"} {
			out = append(out, candidate{dir: top, name: name, host: top == run})
		}
	}
	for _, top := range tops {
		names, ok := listed[top]
		if !ok {
			names = l.names(top)
		}
		for _, e := range names {
			name := e.name
			switch {
			case hasAnySuffix(name, "-compile.stderr", "-link.stderr", "-compile.stdout", "-link.stdout"):
			case hasAnySuffix(name, ".log", ".stderr", ".out"):
				out = append(out, candidate{dir: top, name: name, host: top == run})
			case hasAnyPrefix(name, "server-g", "frames-logs", "gen-") && e.typ.IsDir() && l.subdir():
				sub := filepath.Join(top, name) // a guest side: frames-logs holds copies of the guest's logs (REVIEW-1595 S1)
				for _, child := range l.names(sub) {
					if hasAnySuffix(child.name, ".log", ".stderr", ".out") {
						out = append(out, candidate{dir: sub, name: child.name})
					}
				}
			}
		}
	}
	services := map[string]candidate{}
	var order []string
	for _, d := range []string{filepath.Join(run, "frames-logs"), frames} {
		if d == "" || d == "frames-logs" {
			continue
		}
		for _, e := range l.names(d) {
			if base, ok := strings.CutSuffix(e.name, ".stderr"); ok && e.typ.IsRegular() {
				if _, seen := services[base]; !seen {
					order = append(order, base)
				}
				services[base] = candidate{dir: d, name: e.name}
			}
		}
	}
	for _, base := range order {
		out = append(out, services[base]) // copies of the guest's service logs, or the guest's own: a guest side
	}
	return out
}

// subdir says whether another subfolder may be looked in, at most bounds.subdirs a call.
func (l *logList) subdir() bool {
	if l.subdirs >= l.bounds.subdirs {
		l.partial = true
		return false
	}
	l.subdirs++
	return true
}

// pick opens up to limitScanFiles distinct regular files, the run folder's first, then the others (REVIEW-1595 N1: a
// guest cannot push the host's logs out of the slots), and returns them in limit_log_files' order.
func (l *logList) pick(cs []candidate) []logFile {
	seen := map[fileKey]bool{}
	var picked []logFile
	for _, wantHost := range []bool{true, false} {
		for i, c := range cs {
			if c.host != wantHost || l.partial && len(picked) >= limitScanFiles {
				continue
			}
			f, ok := l.openLog(c, seen)
			switch {
			case !ok:
			case len(picked) >= limitScanFiles: // one more log than the slots: the rows may be incomplete (REVIEW-1595 N10)
				_ = f.f.Close()
				l.partial = true
			default:
				f.order = i
				picked = append(picked, f)
			}
		}
	}
	slices.SortFunc(picked, func(a, b logFile) int { return a.order - b.order })
	return picked
}

func (l *logList) openLog(c candidate, seen map[fileKey]bool) (logFile, bool) {
	fd, err := l.open(filepath.Join(c.dir, c.name), unix.O_RDONLY|unix.O_NONBLOCK)
	if err != nil {
		return logFile{}, false
	}
	st, ok := statFD(fd)
	key := fileKey{st[0], st[1], st[2]}
	// a guest's log has one link only (REVIEW-1595 N3); a name in the run folder can only be the host's (r2 Q4)
	if !ok || st[6]&unix.S_IFMT != unix.S_IFREG || st[7] != 1 && !c.host || seen[key] {
		_ = unix.Close(fd)
		return logFile{}, false
	}
	seen[key] = true
	f := os.NewFile(uintptr(fd), c.name) //nolint:gosec // the pinned descriptor
	if f == nil {
		_ = unix.Close(fd)
		return logFile{}, false
	}
	return logFile{f: f, name: c.name, key: key, size: int64(st[3]), host: c.host}, true //nolint:gosec // a file size
}

// statFD is a descriptor's device, inode, birth time (0 where the filesystem keeps none), size, modification and change
// times (ns), mode and link count.
func statFD(fd int) ([8]uint64, bool) {
	var x unix.Statx_t
	if unix.Statx(fd, "", unix.AT_EMPTY_PATH, unix.STATX_BASIC_STATS|unix.STATX_BTIME, &x) != nil {
		return [8]uint64{}, false
	}
	ns := func(t unix.StatxTimestamp) uint64 { return uint64(t.Sec)*1e9 + uint64(t.Nsec) } //nolint:gosec // a timestamp
	birth := uint64(0)
	if x.Mask&unix.STATX_BTIME != 0 {
		birth = ns(x.Btime)
	}
	return [8]uint64{unix.Mkdev(x.Dev_major, x.Dev_minor), x.Ino, birth, x.Size, ns(x.Mtime), ns(x.Ctime), uint64(x.Mode),
		uint64(x.Nlink)}, true
}

func hasAnySuffix(s string, suffixes ...string) bool {
	return slices.ContainsFunc(suffixes, func(x string) bool { return strings.HasSuffix(s, x) })
}

func hasAnyPrefix(s string, prefixes ...string) bool {
	return slices.ContainsFunc(prefixes, func(x string) bool { return strings.HasPrefix(s, x) })
}

// rel is p relative to the state folder, or an error when p is not beneath it.
func (l *logList) rel(p string) (string, error) {
	if !filepath.IsAbs(p) || filepath.Clean(p) != p {
		return "", errOutsideState
	}
	r, ok := strings.CutPrefix(p, l.state+"/")
	if !ok || r == "" {
		return "", errOutsideState
	}
	return r, nil
}

func (l *logList) open(p string, flags uint64) (int, error) {
	r, err := l.rel(p)
	if err != nil {
		return -1, err
	}
	if flags&unix.O_PATH == 0 { // openat2 refuses O_PATH with any other open flag
		flags |= unix.O_NOCTTY // REVIEW-1595 N2: a device node never becomes the core's terminal
	}
	fd, err := unix.Openat2(l.root, r, &unix.OpenHow{
		Flags:   flags | unix.O_CLOEXEC | unix.O_NOFOLLOW,
		Resolve: unix.RESOLVE_BENEATH | unix.RESOLVE_NO_SYMLINKS | unix.RESOLVE_NO_MAGICLINKS,
	})
	if err != nil {
		return -1, fmt.Errorf("open %s: %w", r, err)
	}
	return fd, nil
}

// entry is a folder entry: its name, and its type as the folder reports it (no call per entry; a file is opened
// beneath the pinned root before it is read, whatever its entry said).
type entry struct {
	name string
	typ  fs.FileMode
}

// names lists a folder in batches (sorted), from the call's listing budget; a folder left unlisted marks the read partial.
func (l *logList) names(dir string) []entry {
	if l.entries <= 0 {
		l.partial = true
		return nil
	}
	fd, err := l.open(dir, unix.O_RDONLY|unix.O_DIRECTORY)
	if err != nil {
		return nil
	}
	f := os.NewFile(uintptr(fd), dir) //nolint:gosec // the pinned descriptor
	if f == nil {
		_ = unix.Close(fd)
		return nil
	}
	defer func() { _ = f.Close() }()
	var names []entry
	for {
		if l.entries <= 0 {
			if more, _ := f.ReadDir(1); len(more) > 0 {
				l.partial = true
			}
			break
		}
		batch, err := f.ReadDir(min(dirBatch, l.entries))
		l.entries -= len(batch)
		for _, e := range batch {
			names = append(names, entry{name: e.Name(), typ: e.Type()})
		}
		if err != nil || len(batch) == 0 {
			break
		}
	}
	slices.SortFunc(names, func(a, b entry) int { return strings.Compare(a.name, b.name) })
	return names
}

func (l *logList) statMode(dir, name string) uint32 {
	fd, err := l.open(filepath.Join(dir, name), unix.O_PATH)
	if err != nil {
		return 0
	}
	defer unix.Close(fd) //nolint:errcheck // a path descriptor
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil {
		return 0
	}
	return st.Mode & unix.S_IFMT
}

func (l *logList) isFile(dir, name string) bool { return l.statMode(dir, name) == unix.S_IFREG }

// scan reads each picked log from its cached offset (from the start when it is new, or was cut or replaced), at most
// bounds.callBytes in all, the run's own logs first; it reports whether any log was left unread.
func (l *logList) scan(ctx context.Context, rc *runCache, files []logFile) bool {
	kept := map[fileKey]bool{}
	held := map[bool]int{}  // cached rows of the run's own logs (true) and of the guest's (false)
	tried := map[bool]int{} // mark lines parsed, valid or not, per side (REVIEW-1595 B4)
	for _, lf := range files {
		kept[lf.key] = true
		if fc := rc.files[lf.key]; fc != nil {
			held[lf.host] += len(fc.rows)
			tried[lf.host] += fc.tries
		}
	}
	for k := range rc.files { // a log gone from the run, or replaced under another inode, is forgotten
		if !kept[k] {
			delete(rc.files, k)
		}
	}
	budget := l.bounds.callBytes
	buf := make([]byte, limits.LineMax+limitBlock) // one buffer a call: a carried line start, then the block read after it
	mark := []byte(limits.Mark)
	partial := false
	// the run's own logs first, so they have the budget before a guest's (REVIEW-1595 N1); the rows keep
	// limit_log_files' order when they are put together
	byHost := slices.Clone(files)
	slices.SortStableFunc(byHost, func(a, b logFile) int {
		switch {
		case a.host == b.host:
			return 0
		case a.host:
			return -1
		default:
			return 1
		}
	})
	for _, lf := range byHost {
		fc := rc.files[lf.key]
		if fc == nil || lf.size < fc.offset {
			if fc != nil {
				held[lf.host] -= len(fc.rows)
				tried[lf.host] -= fc.tries
			}
			fc = &fileCache{}
			rc.files[lf.key] = fc
		}
		if lf.size <= fc.offset {
			continue
		}
		if budget <= 0 || ctx.Err() != nil {
			partial = true
			continue
		}
		if _, err := lf.f.Seek(fc.offset, io.SeekStart); err != nil {
			continue
		}
		keep := 0 // carried bytes at the front of buf
		pos := fc.offset
		for budget > 0 && ctx.Err() == nil {
			n, err := lf.f.Read(buf[keep : keep+int(min(limitBlock, budget))])
			if n == 0 {
				break
			}
			budget -= int64(n)
			pos += int64(n)
			data := buf[:keep+n]
			at := bytes.Index(data, mark)
			for at >= 0 {
				end := bytes.IndexByte(data[at:], '\n')
				if end < 0 {
					break // the line is not whole yet
				}
				end += at
				line := data[at:end]
				// each side holds at most the row cap and parses at most triesMax lines, valid or not: the run's own
				// lines are parsed however many a guest wrote before them, in this call or an earlier one, and
				// assemble keeps them first
				if held[lf.host] < l.bounds.rowsMax && tried[lf.host] < l.bounds.triesMax &&
					bytes.Contains(line, []byte("name=")) {
					tried[lf.host]++
					fc.tries++
					if row, ok := limits.ParseLine(line); ok {
						row.File = lf.name
						fc.rows = append(fc.rows, row)
						held[lf.host]++
					}
				}
				next := bytes.Index(data[end:], mark)
				if next < 0 {
					at = -1
				} else {
					at = end + next
				}
			}
			switch {
			case at >= 0 && len(data)-at <= limits.LineMax:
				keep = copy(buf, data[at:])
			case at >= 0:
				keep = 0
			case len(data) >= len(mark):
				keep = copy(buf, data[len(data)-len(mark):])
			default:
				keep = len(data)
			}
			if err != nil {
				break
			}
		}
		fc.offset = pos - int64(keep) // a started line or a cut mark is read again next time, as Python's offset
		if pos < lf.size {            // stopped by the budget or the deadline, not at the end of the log
			partial = true
		}
	}
	return partial
}

// assemble is the rows in limit_log_files' order, at most rowsMax: when the cap binds, the run's own logs keep
// their rows first (REVIEW-1595 N1: a guest's mark lines cannot crowd them out).
func assemble(rc *runCache, files []logFile, rowsMax int) []limits.Row {
	n := 0
	for _, lf := range files {
		if fc := rc.files[lf.key]; fc != nil {
			n += len(fc.rows)
		}
	}
	rows := make([]limits.Row, 0, min(n, rowsMax))
	if n <= rowsMax {
		for _, lf := range files {
			if fc := rc.files[lf.key]; fc != nil {
				rows = append(rows, fc.rows...)
			}
		}
		return rows
	}
	room := map[fileKey]int{}
	left := rowsMax
	for _, wantHost := range []bool{true, false} {
		for _, lf := range files {
			if fc := rc.files[lf.key]; fc != nil && lf.host == wantHost {
				k := min(len(fc.rows), left)
				room[lf.key], left = k, left-k
			}
		}
	}
	for _, lf := range files {
		if fc := rc.files[lf.key]; fc != nil {
			rows = append(rows, fc.rows[:room[lf.key]]...)
		}
	}
	return rows
}

// record reads a record beneath the state folder (a regular file with one link, at most limit bytes) through the run's
// memo: a record with the same bytes as at the last call is not decoded again (the bytes, not the times: a rewrite in
// the same clock tick keeps those).
func (l *logList) record(rc *runCache, p string, limit int64, parse func([]byte) record) record {
	fd, err := l.open(p, unix.O_RDONLY|unix.O_NONBLOCK)
	if err != nil {
		return record{}
	}
	f := os.NewFile(uintptr(fd), p) //nolint:gosec // the pinned descriptor
	if f == nil {
		_ = unix.Close(fd)
		return record{}
	}
	defer func() { _ = f.Close() }()
	st, ok := statFD(fd)
	if !ok || st[6]&unix.S_IFMT != unix.S_IFREG || st[7] != 1 {
		return record{}
	}
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil || int64(len(b)) > limit {
		return record{}
	}
	sum := sha256.Sum256(b)
	if m, ok := rc.records[p]; ok && m.sum == sum {
		return m
	}
	m := parse(b)
	m.sum = sum
	if len(rc.records) >= cachedRecords {
		clear(rc.records)
	}
	rc.records[p] = m
	return m
}

// cgroupRows is limits.CgroupRows of frostline_runs.recorded_cgroup: the `cgroup` member of a JSON object.
func (l *logList) cgroupRows(rc *runCache, p string, limit int64) []limits.Row {
	return l.record(rc, p, limit, func(b []byte) record {
		var rec map[string]json.RawMessage
		if json.Unmarshal(b, &rec) != nil {
			return record{rows: []limits.Row{}}
		}
		return record{rows: limits.CgroupRows(rec["cgroup"], filepath.Base(p))}
	}).rows
}

// controllerCgroup is frostline_runs.controller_cgroup_path: the installed controller's unit-cgroup.json the launcher
// named (the last {"controller": ...} line of its stdout), else the run's own; "" when neither is a regular file.
func (l *logList) controllerCgroup(rc *runCache, run string) string {
	if run == "" {
		return ""
	}
	for _, rel := range []string{filepath.Join("run", "launch.stdout"), "launch.stdout"} {
		ctl := l.record(rc, filepath.Join(run, rel), recordLimit, launcherController).ctl
		if ctl != "" && l.isFile(ctl, "unit-cgroup.json") {
			return filepath.Join(ctl, "unit-cgroup.json")
		}
	}
	if l.isFile(run, "unit-cgroup.json") {
		return filepath.Join(run, "unit-cgroup.json")
	}
	return ""
}

// launcherController is the controller the last {"controller": ...} line of a launcher's stdout names; "" when any
// such line is not JSON (Python reads every such line or none).
func launcherController(b []byte) record {
	var ctl string
	for line := range strings.SplitSeq(string(b), "\n") {
		if !strings.HasPrefix(line, `{"controller"`) {
			continue
		}
		var row map[string]json.RawMessage
		if json.Unmarshal([]byte(line), &row) != nil {
			return record{}
		}
		ctl = ""
		_ = json.Unmarshal(row["controller"], &ctl)
	}
	return record{ctl: ctl}
}
