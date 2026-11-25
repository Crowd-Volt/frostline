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

	"frostline/adapters/guest"
	"frostline/domain/limits"
	"frostline/domain/model"
)

// The bounds of frostline_runs.limit_log_files, and the core's own (REVIEW-1595 B1-B5, r3 S2 S3).
const (
	limitScanFiles   = 96
	recordLimit      = 4 << 20 // launch.stdout and unit-cgroup.json, which the host writes
	guestRecordLimit = 1 << 20 // result.json, in the guest-writable app record (a real one is about 17 KiB)
	entryCost        = 256     // cache bytes counted for one log's or record's entry, besides its rows
	rowCost          = 256     // cache bytes counted for one row, besides its text: a Row, its four numbers, append slack
	cachedRecords    = 8       // records one run's cache keeps
	openTries        = 4       // files a side may try to open per slot, failed or not (r3 S3)
)

// limitBounds are the bounds of a read: every loop a guest can lengthen counts toward one of them, per call, and the
// cache's memory is bounded across all runs (the package's tests lower them).
type limitBounds struct {
	callBytes   int64 // new log bytes one call reads; the rest waits for the next call
	cacheBytes  int64 // rows and entries the cache holds across all runs; the least recently read runs go first
	rowsMax     int   // limit rows of one run, per side (frostline_runs.LIMIT_ROWS_MAX)
	triesMax    int   // mark lines one side of a run's logs may parse, valid or not
	callLines   int   // mark lines one side may parse in one call (the rest wait for the next call)
	callEntries int   // folder entries one call lists, across every folder it looks in
	subdirs     int   // generation and log subfolders one call opens
	cacheRuns   int   // runs the cache holds
}

func defaultLimitBounds() limitBounds {
	return limitBounds{callBytes: 64 << 20, cacheBytes: 64 << 20, rowsMax: 4000, triesMax: 8000, callLines: 4000,
		callEntries: 16384, subdirs: 64, cacheRuns: 256}
}

var errOutsideState = errors.New("path outside the state folder")

// RunLimitsResult is a run's limit rows, and whether the read was partial (more folder entries, subfolders or logs than
// one call looks at, more new log bytes than it reads, or the call's deadline): the next call goes on from there.
// Partial is about the run's own logs; GuestPartial about the guest's (REVIEW-1595 N11: a chatty guest does not make
// the host's answer look incomplete).
type RunLimitsResult struct {
	Rows         []limits.Row
	Partial      bool
	GuestPartial bool
}

// LimitCache keeps, per run, how far each of its logs has been read and the limit rows found so far: the in-memory
// equivalent of frostline_runs' limit-hits.json offsets, so a status call reads only what was written since the last
// one and status stays a pure reader on disk. A run stays while its bytes fit (an ended run's answer stays cheap and
// whole); the least recently read runs go first.
type LimitCache struct {
	afterPick func() // tests: runs between picking the guest's logs and reading them
	runs      map[string]*runCache
	order     []string
	bounds    limitBounds
	mu        sync.Mutex
}

type fileKey [3]uint64 // device, inode, birth time (ns; 0 where the filesystem keeps none)

func keyOf(m guest.Mark) fileKey { return fileKey{m.Device, m.Inode, m.Birth} }

type fileCache struct {
	rows    []limits.Row
	offset  int64
	tries   int      // mark lines parsed so far, valid or not
	tail    [16]byte // the bytes before offset, as guest.Follow's mark keeps them (a cut and regrown log)
	tailLen uint8    // how many of tail hold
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
// and the controller's unit-cgroup.json. Every log and folder is read through adapters/guest (ruling 36): pinned beneath
// the state folder with no link on the way, regular files with one link owned by uid, within one budget per call. The
// run's own logs (the files the host writes directly in the run folder) are listed, opened, read and parsed first, with
// the whole budget; the guest's (the app record, the run's subfolders, the service logs) get what is left. With a
// cache, each log is read from where the last call stopped.
func (h Host) RunLimits(ctx context.Context, run string, appRun, frames model.GuestPath, uid uint32,
	cache *LimitCache,
) (RunLimitsResult, error) {
	if !filepath.IsAbs(h.State) || filepath.Clean(h.State) != h.State || h.State == "/" {
		return RunLimitsResult{}, errOutsideState
	}
	stateDir := model.NewHostPath(h.State)
	root, err := openControlDirectory(ctx, stateDir)
	if err != nil {
		return RunLimitsResult{}, fmt.Errorf("pin state: %w", err)
	}
	state := os.NewFile(uintptr(root), h.State) //nolint:gosec // the pinned descriptor
	defer func() { _ = state.Close() }()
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
	bd := cache.bounds
	r := runRead{ctx: ctx, rc: rc, bounds: bd, held: map[bool]int{}, tried: map[bool]int{}}
	defer r.close()
	// the run's own logs, with the whole budget
	host := &guest.Budget{Bytes: bd.callBytes, Entries: bd.callEntries, Lines: bd.callLines, Logs: limitScanFiles,
		Files: openTries * limitScanFiles}
	var runDir *guest.Directory
	var runEntries []guest.Entry
	if run != "" {
		if runDir, err = r.open(state, stateDir, model.NewGuestPath(run), uid); err == nil {
			runEntries, _ = runDir.List(ctx, host)
		}
	}
	r.hostCandidates(runDir, runEntries, appRun.IsZero())
	r.pick(host, true)
	r.scan(host, true)
	// the guest's, with what is left
	gb := &guest.Budget{Bytes: host.Bytes, Entries: host.Entries, Lines: bd.callLines, Depth: bd.subdirs, Logs: limitScanFiles,
		Files: openTries * limitScanFiles}
	var appDir *guest.Directory
	if !appRun.IsZero() {
		if appDir, err = r.open(state, stateDir, appRun, uid); err != nil {
			appDir = nil
		}
	}
	var framesDir *guest.Directory
	if !frames.IsZero() {
		if framesDir, err = r.open(state, stateDir, frames, uid); err != nil {
			framesDir = nil
		}
	}
	var recordRows []limits.Row
	if appDir != nil { // before the guest's logs, so they cannot spend its file
		recordRows = r.guestRecord(gb, appDir)
	}
	r.guestCandidates(gb, appDir, runDir, runEntries, framesDir)
	r.pick(gb, false)
	if cache.afterPick != nil {
		cache.afterPick()
	}
	r.scan(gb, false)
	r.forget()
	rows := append(assemble(rc, r.files, bd.rowsMax), recordRows...)
	l := logList{root: root, state: h.State, run: run}
	if ctl := l.controllerCgroup(rc, run); ctl != "" {
		rows = append(rows, l.cgroupRows(rc, ctl, recordLimit)...)
	}
	rc.bytes.Store(rc.cost())
	cache.settle(run)
	return RunLimitsResult{Rows: rows, Partial: host.Short(), GuestPartial: host.Short() || gb.Short()}, nil
}

// runRead is one call's read of a run.
type runRead struct {
	ctx        context.Context //nolint:containedctx // one call's context, held for its helpers
	rc         *runCache
	held       map[bool]int // cached rows of the run's own logs (true) and the guest's (false)
	tried      map[bool]int // mark lines parsed, valid or not, per side (REVIEW-1595 B4, r3 S2)
	seen       map[fileKey]bool
	dirs       []*guest.Directory
	candidates []candidate
	files      []logFile
	bounds     limitBounds
}

// order is a log's place in limit_log_files: the named logs of each top folder, then each top folder's listing (a
// subfolder's logs at its name's place), then the service logs.
type order [4]int

func (o order) cmp(p order) int { return slices.Compare(o[:], p[:]) }

type candidate struct {
	dir   *guest.Directory
	name  string
	place order
	host  bool // directly in the run folder, which only the host writes (its subfolders hold copies of guest logs)
}

type logFile struct {
	dir   *guest.Directory
	name  string
	key   fileKey
	size  int64
	place order
	host  bool
}

func (r *runRead) open(state *os.File, stateDir model.HostPath, p model.GuestPath, uid uint32) (*guest.Directory, error) {
	d, err := guest.OpenPath(r.ctx, state, stateDir, p, uid)
	if err != nil {
		return nil, fmt.Errorf("pin run folder: %w", err)
	}
	r.dirs = append(r.dirs, d)
	return d, nil
}

func (r *runRead) close() {
	for _, d := range r.dirs {
		_ = d.Close()
	}
}

var namedLogs = [...]string{"stderr.log", "server.log", "stdout.log", "run-sh.log"} //nolint:gochecknoglobals // a fixed table

func logName(name string) bool { return hasAnySuffix(name, ".log", ".stderr", ".out") }

func buildStep(name string) bool {
	return hasAnySuffix(name, "-compile.stderr", "-link.stderr", "-compile.stdout", "-link.stdout")
}

// hostCandidates are the run folder's own logs: its named logs and the other logs directly in it. top is the run's
// place among limit_log_files' top folders (after the app record, when there is one).
func (r *runRead) hostCandidates(runDir *guest.Directory, entries []guest.Entry, alone bool) {
	if runDir == nil {
		return
	}
	top := 1
	if alone {
		top = 0
	}
	for i, n := range namedLogs {
		r.candidates = append(r.candidates, candidate{dir: runDir, name: n, place: order{0, top, i}, host: true})
	}
	for i, e := range entries {
		if !buildStep(e.Name) && logName(e.Name) && maybeFile(e) {
			r.candidates = append(r.candidates, candidate{dir: runDir, name: e.Name, place: order{1, top, i}, host: true})
		}
	}
}

// guestCandidates are the guest's logs: the app record's named and other logs, the generation and log subfolders of
// the app record and the run, and the service logs (run/frames-logs, then the device's frames folder: the last one
// seen of a name is read, at its first name's place).
func (r *runRead) guestCandidates(b *guest.Budget, appDir, runDir *guest.Directory, runEntries []guest.Entry,
	framesDir *guest.Directory,
) {
	subs := map[string]*guest.Directory{}
	listing := map[*guest.Directory][]guest.Entry{}
	if appDir != nil {
		for i, n := range namedLogs {
			r.candidates = append(r.candidates, candidate{dir: appDir, name: n, place: order{0, 0, i}})
		}
		entries, _ := appDir.List(r.ctx, b)
		r.topLogs(b, appDir, entries, 0, true, subs, listing)
	}
	if runDir != nil {
		top := 1
		if appDir == nil {
			top = 0
		}
		runSubs := map[string]*guest.Directory{}
		r.topLogs(b, runDir, runEntries, top, false, runSubs, listing)
		subs = runSubs
	}
	services := map[string]candidate{}
	var names []string
	var serviceDirs []*guest.Directory
	if d := subs["frames-logs"]; d != nil {
		serviceDirs = append(serviceDirs, d)
	} else if runDir != nil && slices.ContainsFunc(runEntries, func(e guest.Entry) bool { return e.Name == "frames-logs" && e.Type.IsDir() }) {
		if d, err := runDir.Sub(r.ctx, b, "frames-logs"); err == nil {
			r.dirs = append(r.dirs, d)
			serviceDirs = append(serviceDirs, d)
		}
	}
	if framesDir != nil {
		serviceDirs = append(serviceDirs, framesDir)
	}
	for _, d := range serviceDirs {
		entries, ok := listing[d]
		if !ok {
			entries, _ = d.List(r.ctx, b)
		}
		for _, e := range entries {
			if base, ok := strings.CutSuffix(e.Name, ".stderr"); ok && e.Type.IsRegular() {
				if _, seen := services[base]; !seen {
					names = append(names, base)
				}
				services[base] = candidate{dir: d, name: e.Name}
			}
		}
	}
	for i, base := range names {
		c := services[base]
		c.place = order{2, 0, i}
		r.candidates = append(r.candidates, c)
	}
}

// topLogs adds a top folder's guest-side logs: its own logs when they are the guest's (the app record's; the run's are
// the host's), and the logs of its generation and log subfolders.
func (r *runRead) topLogs(b *guest.Budget, dir *guest.Directory, entries []guest.Entry, top int, ownSide bool,
	subs map[string]*guest.Directory, listing map[*guest.Directory][]guest.Entry,
) {
	for i, e := range entries {
		switch {
		case buildStep(e.Name):
		case logName(e.Name) && maybeFile(e):
			if ownSide {
				r.candidates = append(r.candidates, candidate{dir: dir, name: e.Name, place: order{1, top, i}})
			}
		case hasAnyPrefix(e.Name, "server-g", "frames-logs", "gen-") && e.Type.IsDir():
			sub, err := dir.Sub(r.ctx, b, e.Name)
			if err != nil {
				continue
			}
			r.dirs = append(r.dirs, sub)
			subs[e.Name] = sub
			children, _ := sub.List(r.ctx, b)
			listing[sub] = children
			for j, c := range children {
				if logName(c.Name) && maybeFile(c) {
					r.candidates = append(r.candidates, candidate{dir: sub, name: c.Name, place: order{1, top, i, j + 1}})
				}
			}
		}
	}
}

// maybeFile leaves out entries the folder says are not regular files (a folder, a FIFO, a link): they would only cost
// an open (r3 S3). An entry of unknown type is tried.
func maybeFile(e guest.Entry) bool { return e.Type.IsRegular() || e.Type == fs.ModeIrregular }

// pick identifies up to limitScanFiles distinct logs of one side, in limit_log_files' order, within the side's file
// budget: every open tried counts, failed or not (r3 S3).
func (r *runRead) pick(b *guest.Budget, host bool) {
	if r.seen == nil {
		r.seen = map[fileKey]bool{}
	}
	slices.SortStableFunc(r.candidates, func(x, y candidate) int { return x.place.cmp(y.place) })
	for _, c := range r.candidates {
		if c.host != host {
			continue
		}
		if len(r.files) >= limitScanFiles {
			b.Cut() // more logs than the slots: the rows may be incomplete (REVIEW-1595 N10)
			return
		}
		m, size, err := c.dir.Identify(r.ctx, b, c.name)
		if errors.Is(err, guest.ErrSpent) {
			return
		}
		if err != nil || r.seen[keyOf(m)] {
			continue
		}
		r.seen[keyOf(m)] = true
		r.files = append(r.files, logFile{dir: c.dir, name: c.name, key: keyOf(m), size: size, place: c.place, host: host})
	}
}

// scan reads one side's picked logs from their cached offsets (from the start when a log is new, or was cut or
// replaced) within the side's budget, parsing each mark line that may hold a valid name, at most triesMax a side.
func (r *runRead) scan(b *guest.Budget, host bool) {
	for _, lf := range r.files { // the side's cached rows and tries first: the caps are the side's, not each log's
		if lf.host != host {
			continue
		}
		fc := r.rc.files[lf.key]
		switch {
		case fc == nil:
			fc = &fileCache{}
			r.rc.files[lf.key] = fc
		case lf.size < fc.offset: // cut since the last call: its rows cannot be told apart, start over
			*fc = fileCache{}
		}
		r.held[host] += len(fc.rows)
		r.tried[host] += fc.tries
	}
	for i := range r.files {
		lf := &r.files[i]
		if lf.host != host {
			continue
		}
		fc, ok := r.rc.files[lf.key]
		if !ok || fc == nil { // made in the first pass
			continue
		}
		from := guest.Mark{Device: lf.key[0], Inode: lf.key[1], Birth: lf.key[2], Offset: fc.offset, Tail: fc.tail,
			TailLen: fc.tailLen}
		before, triesBefore := len(fc.rows), fc.tries
		got, err := lf.dir.Follow(r.ctx, b, lf.name, from, func(data []byte) (int, bool) {
			return r.parse(b, fc, lf, data)
		})
		if err != nil {
			continue
		}
		if got.Restarted || !got.Mark.SameFile(from) { // replaced between pick and read: only this call's rows count
			r.held[host] -= before
			r.tried[host] -= triesBefore
			fc.rows, fc.tries = slices.Clone(fc.rows[before:]), fc.tries-triesBefore
			delete(r.rc.files, lf.key)
			lf.key = keyOf(got.Mark) // the rows go with the file read, so assemble finds them (REVIEW-1607)
			r.seen[lf.key] = true
			r.rc.files[lf.key] = fc
		}
		fc.offset, fc.tail, fc.tailLen = got.Mark.Offset, got.Mark.Tail, got.Mark.TailLen
	}
}

// parse finds the whole mark lines in data and parses those that may name a valid limit, each counting as a try for
// its side and a line of the call's budget; it returns how much of data to keep (a line not yet whole, or the start of
// a mark, as frostline_runs._scan_limit_file carries it), and stops at the first line the call's budget leaves for the
// next call.
func (r *runRead) parse(b *guest.Budget, fc *fileCache, lf *logFile, data []byte) (int, bool) {
	mark := []byte(limits.Mark)
	at := bytes.Index(data, mark)
	for at >= 0 {
		end := bytes.IndexByte(data[at:], '\n')
		if end < 0 {
			break // the line is not whole yet
		}
		end += at
		line := data[at:end]
		capped := r.held[lf.host] >= r.bounds.rowsMax || r.tried[lf.host] >= r.bounds.triesMax
		if capped && limits.MaybeValid(line) {
			b.Cut() // a line the side's caps leave unread: the rows may be incomplete (REVIEW-1607)
		}
		if !capped && limits.MaybeValid(line) {
			if !b.Line() {
				return len(data) - at, true // this line waits for the next call
			}
			r.tried[lf.host]++
			fc.tries++
			if row, ok := limits.ParseLine(line); ok {
				row.File = lf.name
				fc.rows = append(fc.rows, row)
				r.held[lf.host]++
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
		return len(data) - at, false
	case at >= 0:
		return 0, false
	default:
		return min(len(data), len(mark)-1), false
	}
}

// forget drops the cached logs this call did not see (a log gone from the run, or replaced under another inode).
func (r *runRead) forget() {
	kept := map[fileKey]bool{}
	for _, lf := range r.files {
		kept[lf.key] = true
	}
	for k := range r.rc.files {
		if !kept[k] {
			delete(r.rc.files, k)
		}
	}
}

// assemble is the rows in limit_log_files' order, at most rowsMax: when the cap binds, the run's own logs keep
// their rows first (REVIEW-1595 N1: a guest's mark lines cannot crowd them out).
func assemble(rc *runCache, files []logFile, rowsMax int) []limits.Row {
	files = slices.Clone(files)
	slices.SortStableFunc(files, func(x, y logFile) int { return x.place.cmp(y.place) })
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

// guestRecord is limits.CgroupRows of the app record's result.json, read through the door within the guest's budget
// (at most guestRecordLimit) and decoded again only when its bytes change.
func (r *runRead) guestRecord(b *guest.Budget, appDir *guest.Directory) []limits.Row {
	snap, err := appDir.ReadFileIn(r.ctx, b, "result.json", guestRecordLimit)
	if err != nil {
		return nil
	}
	data, err := io.ReadAll(snap.Reader())
	if err != nil {
		return nil
	}
	return r.rc.remember("app_run/result.json", data, func(b []byte) record {
		var rec map[string]json.RawMessage
		if json.Unmarshal(b, &rec) != nil {
			return record{rows: []limits.Row{}}
		}
		return record{rows: limits.CgroupRows(rec["cgroup"], "result.json")}
	}).rows
}

// remember is the run's record memo: bytes seen at the last call are not decoded again.
func (rc *runCache) remember(key string, data []byte, parse func([]byte) record) record {
	sum := sha256.Sum256(data)
	if m, ok := rc.records[key]; ok && m.sum == sum {
		return m
	}
	m := parse(data)
	m.sum = sum
	if len(rc.records) >= cachedRecords {
		clear(rc.records)
	}
	rc.records[key] = m
	return m
}

func hasAnySuffix(s string, suffixes ...string) bool {
	return slices.ContainsFunc(suffixes, func(x string) bool { return strings.HasSuffix(s, x) })
}

func hasAnyPrefix(s string, prefixes ...string) bool {
	return slices.ContainsFunc(prefixes, func(x string) bool { return strings.HasPrefix(s, x) })
}

// logList reads the host's own records of a run (the launcher's stdout and the controller's unit-cgroup.json) beneath
// the pinned state folder: host-written files, not guest data. It opens those records and nothing else (REVIEW-1607:
// a string path could reach a guest log in the run's subfolders).
type logList struct {
	state string
	run   string // the run folder
	ctl   string // the controller folder the launcher named, once read
	root  int
}

// allowed says whether p is one of the run's host records: its launcher stdout (run/launch.stdout or launch.stdout),
// its own unit-cgroup.json, or the named controller's.
func (l *logList) allowed(p string) bool {
	switch {
	case l.run == "":
		return false
	case p == filepath.Join(l.run, "run", "launch.stdout"), p == filepath.Join(l.run, "launch.stdout"),
		p == filepath.Join(l.run, "unit-cgroup.json"):
		return true
	default:
		return l.ctl != "" && p == filepath.Join(l.ctl, "unit-cgroup.json")
	}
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
	if !l.allowed(p) {
		return -1, errOutsideState
	}
	r, err := l.rel(p)
	if err != nil {
		return -1, err
	}
	if flags&unix.O_PATH == 0 { // openat2 refuses O_PATH with any other open flag
		flags |= unix.O_NOCTTY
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

func (l *logList) isFile(dir, name string) bool {
	fd, err := l.open(filepath.Join(dir, name), unix.O_PATH)
	if err != nil {
		return false
	}
	defer unix.Close(fd) //nolint:errcheck // a path descriptor
	var st unix.Stat_t
	return unix.Fstat(fd, &st) == nil && st.Mode&unix.S_IFMT == unix.S_IFREG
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
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Nlink != 1 {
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
		if ctl != "" {
			l.ctl = filepath.Clean(ctl)
		}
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
