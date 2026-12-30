package hostfacts

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

// The teardown's inspection of one session (frostline_shutdown: launch_record, nothing_to_release, private_root,
// mount_census, fs_root, release_dead_mounts and inspect), for `down` in the core. These are observations, not cache leases
// and not leave to evict a cache. The Python module stays the supervisor's.

const (
	mountInfoMax = 8 << 20
	receiptMax   = 4 << 20
	runShLogHead = 65536
	// unverifiedReceipt is the error a receipt or shared cache identity that could not be checked is reported by.
	unverifiedReceipt = "run-receipt-or-cache-identity-unverified"
)

var (
	errInspect   = errors.New("inspection refused")
	nsNameRE     = regexp.MustCompile(`^dn-[0-9a-f]{8}$`)
	stableNameRE = regexp.MustCompile(`^sr-[0-9a-f]{8}$`)
	hex64RE      = regexp.MustCompile(`^[0-9a-f]{64}$`)
	octalRE      = regexp.MustCompile(`\\([0-7]{3})`)
	// runShPrefixRE is run.sh's `prefix=PATH` line; \S as Python's bytes pattern has it (\v is space too).
	runShPrefixRE = regexp.MustCompile(`(?m)^prefix=([^ \t\n\r\f\v]+)`)
)

func refused(why string) error { return fmt.Errorf("%w: %s", errInspect, why) }

// mountRow is one line of the mount census: the mount's id, the root of its source it shows, and where it is.
type mountRow struct {
	ID, Root, Target string
}

// openPlain opens a file the teardown reads (a run's receipt or logs, the census): never through a link at its last part, never
// waiting on a FIFO or a device (the core's own goroutine could not be cancelled out of that open or read), and only a regular
// file.
func openPlain(path string) (*os.File, error) {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", path, err)
	}
	f := os.NewFile(uintptr(fd), path)
	if info, err := f.Stat(); err != nil || !info.Mode().IsRegular() {
		_ = f.Close()
		return nil, refused("not a regular file")
	}
	return f, nil
}

// tdReadBounded is a file's text, refused when it is longer than limit or not UTF-8, or when the file has another link
// (frostline_shutdown.read_bounded; SEC-2516 F2: the run's result.json is device-rewritable, so a hard link to a file elsewhere
// is not read as it).
func tdReadBounded(path string, limit int64) (string, error) {
	f, err := openPlain(path)
	if err != nil {
		return "", err
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return "", fmt.Errorf("read %s: %w", path, err)
	}
	if st, ok := info.Sys().(*syscall.Stat_t); !ok || st.Nlink != 1 {
		return "", refused("inspection path is not a plain file")
	}
	data, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return "", fmt.Errorf("read %s: %w", path, err)
	}
	if int64(len(data)) > limit {
		return "", refused("inspection limit exceeded")
	}
	if !utf8.Valid(data) {
		return "", refused("not UTF-8")
	}
	return string(data), nil
}

// plainPath refuses a path that is relative, names .., or has a link among itself and its parents; parts that do not exist are
// allowed (frostline_shutdown.plain_path). An observation of ancestry, not an atomic snapshot.
func plainPath(path string) (string, error) {
	if !filepath.IsAbs(path) || slices.Contains(strings.Split(path, "/"), "..") {
		return "", refused("invalid inspection path")
	}
	path = filepath.Clean(path)
	for part := path; ; part = filepath.Dir(part) {
		info, err := os.Lstat(part)
		if err == nil && info.Mode()&fs.ModeSymlink != 0 {
			return "", refused("aliased inspection path")
		}
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			return "", fmt.Errorf("inspect %s: %w", part, err)
		}
		if part == "/" {
			return path, nil
		}
	}
}

// mountCensus reads the mount namespace the core runs in (frostline_shutdown.mount_census), from mountinfo.
func mountCensus(mountinfo string) ([]mountRow, error) {
	text, err := tdReadBounded(mountinfo, mountInfoMax)
	if err != nil {
		return nil, err
	}
	var rows []mountRow
	for _, line := range splitLines(text) {
		fields := strings.Fields(line)
		split := -1
		for i, f := range fields {
			if f == "-" {
				split = i
				break
			}
		}
		if split < 6 || len(fields) < split+4 {
			return nil, refused("invalid mount census")
		}
		rows = append(rows, mountRow{ID: fields[0], Root: unescapeOctal(fields[3]), Target: unescapeOctal(fields[4])})
	}
	if len(rows) == 0 {
		return nil, refused("empty mount census")
	}
	return rows, nil
}

// splitLines is Python's str.splitlines for the line ends mountinfo can hold.
func splitLines(text string) []string {
	text = strings.NewReplacer("\r\n", "\n", "\r", "\n").Replace(text)
	lines := strings.Split(text, "\n")
	if len(lines) > 0 && lines[len(lines)-1] == "" {
		lines = lines[:len(lines)-1]
	}
	return lines
}

// unescapeOctal reads mountinfo's \ooo escapes as the code point they name, as the Python census does.
func unescapeOctal(s string) string {
	return octalRE.ReplaceAllStringFunc(s, func(m string) string {
		v, _ := strconv.ParseUint(m[1:], 8, 32)
		return string(rune(v)) //nolint:gosec // three octal digits
	})
}

// fsRoot is PATH as mountinfo's root field names it: the root of the mount PATH lives on, plus the rest of PATH
// (frostline_shutdown.fs_root). A bind mount's root is a path inside its source filesystem.
func fsRoot(rows []mountRow, path string) string {
	var best *mountRow
	for i := range rows {
		target := strings.TrimRight(rows[i].Target, "/")
		if (path == target || strings.HasPrefix(path, target+"/")) && (best == nil || len(target) >= len(strings.TrimRight(best.Target, "/"))) {
			best = &rows[i]
		}
	}
	if best == nil {
		return path
	}
	if out := strings.TrimRight(best.Root, "/") + path[len(strings.TrimRight(best.Target, "/")):]; out != "" {
		return out
	}
	return "/"
}

// privateRoot is the session's own private root STATE/dn-XXXXXXXX, whose p is the prefix (frostline_shutdown.private_root).
func privateRoot(state string, session map[string]any) (string, error) {
	state, err := plainPath(state)
	if err != nil {
		return "", err
	}
	raw, ok := session["prefix"].(string)
	if !ok {
		return "", refused("no prefix")
	}
	prefix, err := plainPath(raw)
	if err != nil {
		return "", err
	}
	ns := filepath.Dir(prefix)
	if filepath.Base(prefix) != "p" || filepath.Dir(ns) != state || !nsNameRE.MatchString(filepath.Base(ns)) {
		return "", refused("invalid private root")
	}
	return ns, nil
}

// releaseDeadMounts unmounts what a session whose runner died before it could left mounted (run.sh unmounts in its EXIT
// trap, which a SIGKILL skips), through the kit mount helper, each once (frostline_shutdown.release_dead_mounts). The caller has
// verified the launch unit is empty. Nothing is raised: the inspection then says what remains.
func releaseDeadMounts(state, mountinfo string, session map[string]any, unmount func(target string) error) {
	ns, err := privateRoot(state, session)
	if err != nil {
		return
	}
	rows, err := mountCensus(mountinfo)
	if err != nil {
		return
	}
	for _, target := range sessionMounts(ns, rows) {
		_ = unmount(target)
	}
}

// sessionMounts is what a session's launch mounted in its folder ns, outermost first (frostline_shutdown.session_mounts): the prefix,
// with which everything below it is detached, or the view alone of a launch with no tmpfs; and what the host shows the device's tree
// under v/ (frostline_mount.py show: v/apps/NAME and v/appdata/DEVICE/ENTRY).
func sessionMounts(ns string, rows []mountRow) []string {
	prefix, view := filepath.Join(ns, "p"), filepath.Join(ns, "v")
	resources := filepath.Join(prefix, "runtime-resources")
	mounted, shown := map[string]bool{}, []string(nil)
	for _, r := range rows {
		if in := filepath.Dir(filepath.Dir(r.Target)); !mounted[r.Target] && (in == view || in == filepath.Join(view, "appdata")) {
			shown = append(shown, r.Target)
		}
		mounted[r.Target] = true
	}
	slices.Sort(shown)
	switch {
	case mounted[prefix]:
		return append([]string{prefix}, shown...)
	case mounted[resources]:
		return append([]string{resources}, shown...)
	}
	return shown
}

// reachedReady says whether the launch showed its first screen.
func reachedReady(session map[string]any) bool {
	return truthy(session["ready_at"]) || truthy(session["first_ui"])
}

// launchRecord is SESSION with the prefix its run.sh named, for a launch stopped so early that the record has none yet: run.sh
// names its prefix in its log before it mounts on it (frostline_shutdown.launch_record). The log is read without a link.
func launchRecord(session map[string]any) map[string]any {
	run, _ := session["run"].(string)
	if truthy(session["prefix"]) || reachedReady(session) || run == "" {
		return session
	}
	f, err := openPlain(filepath.Join(run, "run-sh.log"))
	if err != nil {
		return session
	}
	defer func() { _ = f.Close() }()
	head := make([]byte, runShLogHead)
	n, _ := io.ReadFull(f, head)
	m := runShPrefixRE.FindSubmatch(head[:n])
	if m == nil {
		return session
	}
	out := make(map[string]any, len(session)+1)
	for k, v := range session {
		out[k] = v
	}
	out["prefix"] = string(m[1])
	return out
}

// nothingToRelease is the verdict for a launch stopped before it had anything: no prefix was ever named, and either nothing
// was spawned or all of it is verified gone (frostline_shutdown.nothing_to_release); nil when there may be something.
func nothingToRelease(session map[string]any, runtimeStopped *bool) map[string]any {
	spawned := truthy(session["unit"]) || truthy(session["runsh_pid"])
	if truthy(session["prefix"]) || reachedReady(session) || (spawned && (runtimeStopped == nil || !*runtimeStopped)) {
		return nil
	}
	return map[string]any{"runtime_stopped": true, "private_mounts": "clean", "retained_shared_caches": []any{}, "errors": []string{},
		"cleanup_verified": true, "shared_cache_identity": "none: the launch was stopped before it named a prefix"}
}

// runReceipt is the kind of the receipt that a launch's runner saves (runtime/app-runner/run.py).
const runReceipt = "linux-app-launch-diagnostic"

// noView says whether the launch never reached its first screen and its runner recorded no view (frostline_shutdown._no_view). The record
// of a phone that is kept ready names its run from the start: then the receipt that this run saves before it builds a view says so, and
// nothing else does, a missing one neither.
func noView(state string, session map[string]any, appRun string) bool {
	recorded := session["app_run"]
	named, _ := recorded.(string)
	isNamed := truthy(recorded)
	if reachedReady(session) || isNamed && (appRun == "" || filepath.Clean(named) != filepath.Clean(appRun)) {
		return false
	}
	if appRun == "" {
		return true
	}
	if filepath.Dir(appRun) != filepath.Join(state, "launch", "r") {
		return false
	}
	var written string
	for _, name := range []string{"result.compact.json", "result.json"} {
		if _, err := os.Lstat(filepath.Join(appRun, name)); err == nil {
			written = filepath.Join(appRun, name)
			break
		}
	}
	if written == "" {
		return !isNamed
	}
	receipt, err := tdReceipt(written)
	if err != nil {
		return false
	}
	_, view := receipt["resource_view"]
	_, cache := receipt["view_cache"]
	if isNamed {
		_, stable := receipt["stable_simulator_root"]
		_, steps := receipt["steps"].([]any)
		return tdIs(receipt["kind"], runReceipt) && steps && !view && !cache && !stable
	}
	return !view || !cache
}

func tdReceipt(path string) (map[string]any, error) {
	path, err := plainPath(path)
	if err != nil {
		return nil, err
	}
	text, err := tdReadBounded(path, receiptMax)
	if err != nil {
		return nil, err
	}
	dec := json.NewDecoder(strings.NewReader(text))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		return nil, fmt.Errorf("the run receipt: %w", err)
	}
	if dec.More() {
		return nil, refused("trailing data in the run receipt")
	}
	return tdMapping(v)
}

func tdMapping(v any) (map[string]any, error) {
	m, ok := v.(map[string]any)
	if !ok {
		return nil, refused("invalid receipt mapping")
	}
	return m, nil
}

// field is m[key], refused when absent (a Python KeyError).
func tdField(m map[string]any, key string) (any, error) {
	v, ok := m[key]
	if !ok {
		return nil, refused("no " + key)
	}
	return v, nil
}

func tdMapField(m map[string]any, key string) (map[string]any, error) {
	v, err := tdField(m, key)
	if err != nil {
		return nil, err
	}
	return tdMapping(v)
}

// is says whether v is the string want (a Python `v == want` against a str).
func tdIs(v any, want string) bool {
	s, ok := v.(string)
	return ok && s == want
}

// pyStr is str(v) of a JSON value as Python's json.loads gives it.
func pyStr(v any) string {
	switch x := v.(type) {
	case string:
		return x
	case json.Number:
		return x.String()
	case bool:
		if x {
			return "True"
		}
		return "False"
	case nil:
		return "None"
	default:
		b, _ := json.Marshal(x)
		return string(b)
	}
}

// isDigits is Python's str.isdigit.
func isDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if !unicode.IsDigit(r) {
			return false
		}
	}
	return true
}

func hex64(v any) bool {
	s, ok := v.(string)
	return ok && hex64RE.MatchString(s)
}

// inspectTeardown is frostline_shutdown.inspect: runtimeStopped is true or false only after the owned processes were inspected,
// else nil. private_mounts is clean, remaining or unknown; retained_shared_caches holds only receipt-backed identities; errors
// are bounded codes; cleanup_verified needs a stopped runtime, clean private mounts and no error. custody false is a state the
// kit does not hold in custody (the lab route): the receipt is not checked, and that is said.
func inspectTeardown(state, mountinfo string, session map[string]any, appRun string, runtimeStopped *bool, custody bool) map[string]any {
	out := map[string]any{"runtime_stopped": boolOrNil(runtimeStopped), "private_mounts": "unknown", "retained_shared_caches": []any{},
		"errors": []string{}, "cleanup_verified": false}
	stopped := runtimeStopped != nil && *runtimeStopped
	fail := func(code string) map[string]any {
		out["errors"] = append(out["errors"].([]string), code) //nolint:forcetypeassert // set above
		return out
	}
	ns, err := privateRoot(state, session)
	var rows []mountRow
	if err == nil {
		rows, err = mountCensus(mountinfo)
	}
	if err != nil {
		return fail("private-mount-inspection-unavailable")
	}
	state, prefix := filepath.Dir(ns), filepath.Join(ns, "p")
	private := []string{ns, filepath.Join(state, "arm-dnssd", "task7-"+filepath.Base(ns))}
	for _, p := range private {
		if _, perr := plainPath(p); perr != nil {
			return fail("private-mount-inspection-unavailable")
		}
	}
	out["private_mounts"] = "clean"
	for _, r := range rows {
		for _, p := range private {
			if r.Target == p || strings.HasPrefix(r.Target, p+"/") {
				out["private_mounts"] = "remaining"
			}
		}
	}
	clean := stopped && out["private_mounts"] == "clean"
	if !custody {
		out["shared_cache_identity"], out["cleanup_verified"] = "not-checked: no kit custody on this state", clean
		return out
	}
	if noView(state, session, appRun) {
		out["shared_cache_identity"], out["cleanup_verified"] = "none: the launch was stopped before its run receipt named a view", clean
		return out
	}
	identity, retained, err := receiptIdentity(state, prefix, rows, session, appRun)
	if err != nil {
		return fail(unverifiedReceipt)
	}
	if retained != nil {
		out["retained_shared_caches"] = []any{retained}
	}
	if identity != "" {
		out["shared_cache_identity"] = identity
	}
	out["cleanup_verified"] = clean
	return out
}

func boolOrNil(b *bool) any {
	if b == nil {
		return nil
	}
	return *b
}

// receiptIdentity checks the run receipt against the session and the mounts: the shared cache identity it names (when the
// receipt names one in words), and the retained stable view (nil when none is mounted). An error is an identity not verified.
func receiptIdentity(state, prefix string, rows []mountRow, session map[string]any, appRun string) (string, map[string]any, error) {
	if appRun == "" || filepath.Dir(appRun) != filepath.Join(state, "launch", "r") {
		return "", nil, refused("no authenticated run")
	}
	if recorded, _ := session["app_run"].(string); truthy(session["app_run"]) && filepath.Clean(recorded) != filepath.Clean(appRun) {
		return "", nil, refused("run mismatch")
	}
	name := filepath.Join(appRun, "result.compact.json") // a --full-record run's compact form; its result.json is over the cap
	if _, err := os.Lstat(name); err != nil {
		name = filepath.Join(appRun, "result.json")
	}
	receipt, rerr := tdReceipt(name)
	if rerr != nil {
		return "", nil, rerr
	}
	viewRoot := filepath.Join(prefix, "runtime-resources")
	views := filepath.Join(state, "protected", "views")
	privateView := func(states ...string) error {
		view, err := tdMapField(receipt, "resource_view")
		if err != nil {
			return err
		}
		gen, err := tdMapField(view, "view_generation")
		if err != nil {
			return err
		}
		cache, err := tdMapField(receipt, "view_cache")
		if err != nil {
			return err
		}
		key, err := tdField(gen, "key")
		if err != nil {
			return err
		}
		ckey, err := tdField(cache, "key")
		if err != nil {
			return err
		}
		cstate, err := tdField(cache, "state")
		if err != nil {
			return err
		}
		vroot, err := tdField(view, "view_root")
		if err != nil {
			return err
		}
		home, err := tdField(gen, "home")
		if err != nil {
			return err
		}
		k, _ := key.(string)
		if !hex64(key) || !reflect.DeepEqual(ckey, key) || !slices.Contains(states, pyStrIfString(cstate)) || !tdIs(vroot, viewRoot) ||
			!tdIs(home, filepath.Join(views, k)) {
			return refused("view receipt mismatch")
		}
		return nil
	}
	if overlay, has := session["dev_overlay"]; has && truthy(overlay) {
		om, err := tdMapping(overlay)
		if err != nil {
			return "", nil, err
		}
		requested, err := tdField(om, "requested")
		if err != nil {
			return "", nil, err
		}
		if err := verifyApplied(requested, overlay); err != nil {
			return "", nil, err
		}
		if err := verifyApplied(requested, receipt["dev_overlay"]); err != nil {
			return "", nil, err
		}
		if _, has := receipt["stable_simulator_root"]; has {
			return "", nil, refused("overlay retained a stable simulator root")
		}
		if err := privateView("reused"); err != nil {
			return "", nil, err
		}
		return "read-only view; no retained stable mount", nil, nil
	}
	if receipt["stable_simulator_root"] == nil {
		// A launch without the lsd services token (the XCTest runner path) keeps its private view alone and records no stable
		// root: the view generation and its view cache are then the whole identity.
		if err := privateView("reused", "mounted", "built", "built-concurrently"); err != nil {
			return "", nil, err
		}
		return "private view; this launch has no stable simulator root", nil, nil
	}
	stable, err := tdMapping(receipt["stable_simulator_root"])
	if err != nil {
		return "", nil, err
	}
	if tdIs(stable["state"], "fallback") {
		if _, ok := stable["reason"].(string); !ok {
			return "", nil, refused("fallback receipt without a reason")
		}
		return "private view; the shared stable view was held by another generation", nil, nil
	}
	return stableIdentity(state, views, viewRoot, rows, receipt, stable)
}

func pyStrIfString(v any) string {
	if s, ok := v.(string); ok {
		return s
	}
	return "\x00not a string"
}

// stableIdentity checks a receipt that names the shared stable simulator root, and finds its mount.
func stableIdentity(state, views, viewRoot string, rows []mountRow, receipt, stable map[string]any) (string, map[string]any, error) {
	genV, err := tdField(stable, "generation")
	if err != nil {
		return "", nil, err
	}
	generation, ok := genV.(string)
	if !ok || !hex64RE.MatchString(generation) {
		return "", nil, refused("generation")
	}
	pathV, err := tdField(stable, "path")
	if err != nil {
		return "", nil, err
	}
	rawTarget, ok := pathV.(string)
	if !ok {
		return "", nil, refused("stable target")
	}
	target, err := plainPath(rawTarget)
	if err != nil {
		return "", nil, err
	}
	p := filepath.Dir(target)
	sr := filepath.Dir(p)
	if filepath.Base(p) != "p" || filepath.Base(target) != "runtime-resources" || filepath.Dir(sr) != state || !stableNameRE.MatchString(filepath.Base(sr)) {
		return "", nil, refused("stable target")
	}
	source := filepath.Join(views, generation, "runtime-resources")
	if _, perr := plainPath(source); perr != nil {
		return "", nil, perr
	}
	sourceRoot := fsRoot(rows, source) // what a mount of source reports as its root
	view, err := tdMapField(receipt, "resource_view")
	if err != nil {
		return "", nil, err
	}
	vg, err := tdMapField(view, "view_generation")
	if err != nil {
		return "", nil, err
	}
	cache, err := tdMapField(receipt, "view_cache")
	if err != nil {
		return "", nil, err
	}
	key := receipt["ls_content_key"]
	namedBy := "ls_content_key"
	if !truthy(key) {
		key, namedBy = generation, "generation"
	}
	ks, _ := key.(string)
	vroot, err := tdField(view, "view_root")
	if err != nil {
		return "", nil, err
	}
	vgKey, err := tdField(vg, "key")
	if err != nil {
		return "", nil, err
	}
	vgHome, err := tdField(vg, "home")
	if err != nil {
		return "", nil, err
	}
	if !hex64(key) || filepath.Base(sr) != "sr-"+ks[:8] || !tdIs(vroot, viewRoot) || !tdIs(vgKey, generation) || !tdIs(vgHome, filepath.Join(views, generation)) {
		return "", nil, refused("run view mismatch")
	}
	recorded, err := tdMapField(stable, "mount")
	if err != nil {
		return "", nil, err
	}
	sstate, err := tdField(stable, "state")
	if err != nil {
		return "", nil, err
	}
	snamed, err := tdField(stable, "named_by")
	if err != nil {
		return "", nil, err
	}
	ckey, err := tdField(cache, "key")
	if err != nil {
		return "", nil, err
	}
	_, hasTarget := recorded["target"]
	_, hasRoot := recorded["root"]
	mountID, err := tdField(recorded, "mount_id")
	if !tdIs(sstate, "mounted") && !tdIs(sstate, "reused") || !tdIs(snamed, namedBy) || !tdIs(ckey, generation) ||
		(tdIs(sstate, "mounted") && (!hasTarget || !hasRoot)) || (hasTarget && !tdIs(recorded["target"], target)) ||
		(hasRoot && !wasView(recorded["root"], sourceRoot, generation)) {
		return "", nil, refused("receipt mismatch")
	}
	if err != nil {
		return "", nil, err
	}
	if !isDigits(pyStr(mountID)) {
		return "", nil, refused("receipt mismatch")
	}
	if m, has := cache["mount"]; has {
		private, merr := tdMapping(m)
		if merr != nil {
			return "", nil, merr
		}
		pid, perr := tdField(private, "mount_id")
		_, pRoot := private["root"]
		_, pTarget := private["target"]
		if (pRoot && !wasView(private["root"], sourceRoot, generation)) || (pTarget && !tdIs(private["target"], viewRoot)) {
			return "", nil, refused("private view receipt mismatch")
		}
		if perr != nil {
			return "", nil, perr
		}
		if !isDigits(pyStr(pid)) {
			return "", nil, refused("private view receipt mismatch")
		}
		// a historical private view, normally already unmounted: its old mount id is no evidence of a mount now
	}
	var matches []mountRow
	for _, r := range rows {
		if r.Target == target || strings.HasPrefix(r.Target, target+"/") {
			matches = append(matches, r)
		}
	}
	if len(matches) == 0 {
		return "", nil, nil
	}
	// canon4.37.7.1: the runner records the mount as its own mount namespace numbers it; the same mount has another id here.
	// It is identified by what it shows (root) and where (target); its id is reported, not compared.
	if len(matches) != 1 || !showsView(matches[0].Root, sourceRoot, generation) || matches[0].Target != target {
		return "", nil, refused("current mount differs from receipt")
	}
	return "", map[string]any{"path": target, "generation": generation, "mount_id": matches[0].ID, "source": source,
		"retention_policy": "runner retains stable simulator root across launches",
		"ownership":        "shared; receipt proves use, not an exclusive lease"}, nil
}

// showsView says whether a mount's root is the view sourceRoot (.../views/GENERATION/runtime-resources). A view that did not pass its
// check is renamed under its mounts (view_cache.py): the same folder stands there as .revoked-GENERATION-TIME from then on.
func showsView(root, sourceRoot, generation string) bool {
	if root == sourceRoot {
		return true
	}
	views, inside := filepath.Dir(filepath.Dir(sourceRoot)), filepath.Base(sourceRoot)
	stamp, revoked := strings.CutPrefix(filepath.Base(filepath.Dir(root)), ".revoked-"+generation+"-")
	return revoked && isDigits(stamp) && root == filepath.Join(views, filepath.Base(filepath.Dir(root)), inside)
}

// wasView says whether a receipt's recorded root was the view GENERATION: at sourceRoot, where the view stands now, or in the same place of
// another state folder. An install or an update moves an account's own views into the machine's store (frostline_store.py publish), so what
// the receipt recorded before names the account's folder and what the host reports now names the store's. The key names the content.
func wasView(recorded any, sourceRoot, generation string) bool {
	root, ok := recorded.(string)
	return ok && (root == sourceRoot || filepath.Clean(root) == root && strings.HasSuffix(root, "/protected/views/"+generation+"/"+filepath.Base(sourceRoot)))
}

// verifyApplied is frostline_overlay.verify_applied: the receipt's applied artifacts are exactly the ones requested.
func verifyApplied(expected, receipt any) error {
	r, _ := receipt.(map[string]any)
	e, ok := expected.(map[string]any)
	if !ok || len(e) == 0 || r == nil || !jsonEqual(r["applied"], e) {
		return refused("requested overlay artifacts were not all applied")
	}
	return nil
}

func jsonEqual(a, b any) bool {
	x, err1 := json.Marshal(a)
	y, err2 := json.Marshal(b)
	return err1 == nil && err2 == nil && bytes.Equal(x, y)
}
