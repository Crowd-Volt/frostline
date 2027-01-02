package lifecycleverbs

import (
	"archive/tar"
	"cmp"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// testDeviceMax is frostline_core.DEVICE_MAX: the devices `test` may take a name from (t1..t16).
const testDeviceMax = 16

// maxProductsBytes is the most a test's products may weigh once archived (the front's own limit of a tree).
const maxProductsBytes = 4 << 30

var testNameRE = regexp.MustCompile(`^[0-9A-Za-z.-]+$`)

// Test serves `frostline test` (frostline_commands.lifecycle._cmd_test, frostline_exec.test_dispatch): it stages the caller's
// products as a private copy, chooses the device, asks the XCTest runner of the device runtime (the `_test-step` phases) for
// the run, reads the summary the runner wrote, hands the evidence and the JUnit file back to the caller, and answers. The
// runner's own work (the iterations, the watch, the aggregate) is the host's.
type Test struct {
	// Budget is the per-account room for what a call stages (the caller's archives and their copies), as `add` holds it.
	Budget   Budget
	Runner   ports.TestRunner
	Sessions DownSessions
	Extract  ports.TreeExtractor
	// Work makes the folders a call stages in: the core's private one, and the one the guarded worker and the device read.
	Work ports.Workspace
	// Save answers `test save` (observeverbs.TestSave); nil: this core cannot.
	Save service.Handler
	// Flow answers `test flow`: the same verb, the same gate.
	Flow *Flow
	// Store is the app registry: a flow's --app names one of its apps, which the flow launches (unused.go); nil: none is stamped.
	Store ports.AppStore
	Reads
}

// Native is `test`, ready to register: a late write like `up` (the device check decides late), and its calls share their device
// with the ones that stop it (the runner ends each iteration with a `down` through the front). A repeated call names the same
// run folder, which the runner refuses unless --replace says otherwise.
func (h *Test) Native() service.Native {
	return service.Native{Name: "test", Handle: h.Handle, Repeat: service.Converges, Concurrent: true}
}

// Handle answers one test call.
func (h *Test) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	switch args := service.TypedArguments(c.Args).(type) {
	case *schema.TestXctestArgs:
		if args != nil {
			return h.run(ctx, c, started, args)
		}
	case *schema.TestXctestHeadlessArgs:
		if args != nil {
			return h.headless(ctx, c, started, args)
		}
	case *schema.TestSaveArgs:
		if args != nil && h.Save != nil {
			return h.Save(ctx, c)
		}
	case *schema.TestFlowArgs:
		if args != nil && h.Flow != nil {
			if args.App != nil && c.InputApp == nil { // an added app the flow launches: kept as an up keeps it, before the engine runs
				h.stampLaunch(ctx, h.Store, "", *args.App, "")
			}
			flow := *h.Flow
			flow.launches = func(ctx context.Context, bundle string) { h.stampLaunch(ctx, h.Store, "", bundle, "") }
			return flow.Handle(ctx, c)
		}
	}
	return service.Reply{}, failure(wire.CodeUsage, "test takes xctest PROJECT or flow FILE")
}

// stage is one call's folders: what the device reads (the products copy and the --same-path folders) and the core's own, where
// what goes back to the caller is collected.
type stage struct {
	writable ports.Written     // the --same-path copies the test may write (--same-path-rw), nil when it may write none
	release  func()            // gives back the staging room the call held, once the folders are gone
	shown    map[string]string // the stage's folders by the caller's own names for them
	root     string            // the folder of the call's kind: the evidence, and the archives made of it
	seen     string            // the folder the device reads: root itself for a headless run, which stages everything there
	products string
	evidence string
	skipped  []string // the written files that did not go back, each with why
	written  int      // how many did
}

// hostHint is the way on from a refusal of the box's own setup (ports.HostRefusal), whose message names the fix.
const hostHint = "ask the box's administrator to make the fix the message names, then retry"

// stageFailure is the answer of a call whose folders could not be staged (newStage's err): the box's own refusal in its own words
// when it is one (ports.HostRefusal: the cause and the administrator's fix), else what.
func stageFailure(err error, what string) *service.Failure {
	var host *ports.HostRefusal
	if !errors.As(err, &host) {
		return failure(wire.CodeDeviceFailure, what)
	}
	f := failure(wire.CodeDeviceFailure, host.Message)
	f.Step = nextstep.Words(hostHint)
	return f
}

// newStage makes a call's folders: the one of kind, and the one the device reads. tree is the prefix of the up device whose launch
// tree the call runs in (Runner.Tree), beside which that folder is staged; the zero value for a call whose devices start after it is staged
// (a run's launches), which stage it in the root those launches read. A headless run (ScratchDevice) stages everything there.
func (h *Test) newStage(kind ports.ScratchKind, tree model.GuestPath) (*stage, error) {
	seen, err := h.seenFolder(tree)
	if err != nil {
		return nil, fmt.Errorf("make the folder the device reads: %w", err)
	}
	root := seen
	if kind != ports.ScratchDevice {
		// The launch tree's namespace guard hides the private root, so what the device reads cannot be staged in it: the
		// products at their own paths and every --same-path folder would be empty inside the device.
		if root, err = h.Work.Scratch(kind); err != nil {
			_ = os.RemoveAll(seen)
			return nil, fmt.Errorf("make the call's folder: %w", err)
		}
	}
	s := &stage{root: root, seen: seen, evidence: filepath.Join(root, "evidence")}
	s.products = filepath.Join(s.seen, "products")
	if err := os.Mkdir(s.evidence, 0o700); err != nil {
		s.remove()
		return nil, fmt.Errorf("make the evidence folder: %w", err)
	}
	return s, nil
}

// seenFolder makes the folder the device reads: beside tree, the up device's prefix, else in the root a run's launches read.
func (h *Test) seenFolder(tree model.GuestPath) (string, error) {
	if !tree.IsZero() {
		return h.Work.Staging(tree) //nolint:wrapcheck // newStage says what it was for
	}
	return h.Work.Scratch(ports.ScratchDevice) //nolint:wrapcheck // newStage says what it was for
}

// view names the stage's own folders in text by the caller's folders they are copies of: the caller never sees the service's.
func (s *stage) view(text string) string {
	for tree, original := range s.shown {
		if !strings.Contains(text, tree) {
			continue
		}
		lines := strings.SplitAfter(text, "\n")
		for i, line := range lines { // a command gets the name in its words, each quoted anew
			lines[i] = string(nextstep.InAnswer([]byte(line), func(command string) string { return nextstep.Renamed(command, tree, original) }))
		}
		text = strings.ReplaceAll(strings.Join(lines, ""), tree, original)
	}
	return text
}

func (s *stage) remove() {
	for _, dir := range []string{s.seen, s.root} {
		_ = os.RemoveAll(dir)
	}
	if s.release != nil {
		s.release()
		s.release = nil
	}
}

func stageRefusal(why string) *service.Failure {
	return cliFail("stage", why, map[string]any{"next": throughCommand()})
}

// stagingFailure is why an archive could not be staged: when the budget refused, what is using the room and how to free it.
func stagingFailure(what string, err error) *service.Failure {
	var full *ports.RoomError
	if errors.As(err, &full) {
		return cliFail("stage", what+": no room: "+full.What, map[string]any{"next": full.Step})
	}
	return stageRefusal(what + ": " + err.Error())
}

// products is the caller's products folder expanded into the stage, and where its original lives: base is the original
// directory the archive was made of, tree its private copy, target the products path the caller named, in the copy.
type products struct {
	base, tree, target string
}

// resolveProducts finds what the archive is a copy of. The front archives the directory the caller named when it holds an
// .xctestrun, else the directory beside the file or bundle it named: the archive then
// has the named entry at its top, else the archive is the named directory itself.
func resolveProducts(tree, named string) products {
	entry := filepath.Join(tree, filepath.Base(named))
	if _, err := os.Lstat(entry); err == nil && named != "/" {
		return products{base: filepath.Dir(named), tree: tree, target: entry}
	}
	return products{base: named, tree: tree, target: tree}
}

// within is path below dir, as a relative path ("" and false when it is not below it).
func within(dir, path string) (string, bool) {
	rel, err := filepath.Rel(dir, filepath.Clean(path))
	if err != nil || rel == "." || rel == ".." || strings.HasPrefix(rel, "../") || filepath.IsAbs(rel) {
		return "", false
	}
	return rel, true
}

// xctestrunOf is the .xctestrun file of the products (frostline_commands.lifecycle._cmd_test): the one the caller named inside
// them, or the only one beside the target.
func (p products) xctestrunOf(named, explicit string) (string, *service.Failure) {
	if explicit != "" {
		rel, ok := within(p.base, explicit)
		if !ok {
			return "", cliFail("usage", "--xctestrun "+explicit+" must be inside the test products folder "+p.base, nil)
		}
		file := filepath.Join(p.tree, rel)
		if info, err := os.Lstat(file); err != nil || !info.Mode().IsRegular() {
			return "", cliFail("usage", "--xctestrun "+explicit+" is not in the test products", nil)
		}
		return file, nil
	}
	dir := p.target
	if info, err := os.Stat(p.target); err != nil || !info.IsDir() {
		dir = filepath.Dir(p.target)
	}
	found := globRuns(dir)
	if len(found) != 1 {
		return "", cliFail("usage", fmt.Sprintf("pass --xctestrun FILE (found %d .xctestrun files next to %s)", len(found), named), nil)
	}
	return found[0], nil
}

// extract expands one attached tar into dst: its descriptor is checked, then copied once and only the copy is read.
func (h *Test) extract(ctx context.Context, src *os.File, dst string, admit func(entries int) error) error {
	if err := wire.CheckFD(wire.FDInDir, src); err != nil {
		return fmt.Errorf("the archive: %w", err)
	}
	return h.Extract(ctx, func(w io.Writer, limit int64) (int64, error) { return wire.Quarantine(w, src, limit) }, maxProductsBytes, dst, admit)
}

// globRuns is the .xctestrun files of one folder (the AppleDouble ones, which the Mac leaves, are not).
func globRuns(dir string) []string {
	found, _ := filepath.Glob(filepath.Join(dir, "*.xctestrun"))
	return slices.DeleteFunc(found, func(f string) bool { return strings.HasPrefix(filepath.Base(f), "._") })
}

// readSummary is the summary.json the runner published.
func (s *stage) readSummary() (*testSummary, error) {
	file, _, err := openPlain(filepath.Join(s.evidence, "summary.json"))
	if err != nil {
		return nil, fmt.Errorf("read the summary: %w", err)
	}
	defer func() { _ = file.Close() }()
	raw, err := io.ReadAll(io.LimitReader(file, maxSummaryBytes))
	if err != nil {
		return nil, fmt.Errorf("read the summary: %w", err)
	}
	var sum testSummary
	if err := json.Unmarshal(raw, &sum); err != nil {
		return nil, fmt.Errorf("read the summary: %w", err)
	}
	return &sum, nil
}

// maxSummaryBytes and maxEvidenceBytes bound what the core reads from, and hands back out of, the runner's folder.
const (
	maxSummaryBytes  = 16 << 20
	maxEvidenceBytes = 256 << 20
)

var errNotPlain = errors.New("not a plain file of the call's own")

// openPlain opens one file of the call's private folder: no link followed, a regular file, one name.
func openPlain(path string) (*os.File, os.FileInfo, error) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // a fixed name below a private call folder
	if err != nil {
		return nil, nil, fmt.Errorf("open %s: %w", filepath.Base(path), err)
	}
	info, err := file.Stat()
	if err != nil || info == nil {
		_ = file.Close()
		return nil, nil, errNotPlain
	}
	if st, ok := info.Sys().(*syscall.Stat_t); !ok || st == nil || !info.Mode().IsRegular() || st.Nlink != 1 {
		_ = file.Close()
		return nil, nil, errNotPlain
	}
	return file, info, nil
}

// sendJunit hands the caller the JUnit file the runner published, where --junit asked for it.
func (s *stage) sendJunit(c *service.Request) {
	if c.Artifact == nil {
		return
	}
	file, info, err := openPlain(filepath.Join(s.evidence, "junit.xml"))
	if err != nil {
		return
	}
	defer func() { _ = file.Close() }()
	_ = c.Artifact(wire.Artifact{Name: "junit", Kind: wire.ArtifactFile, Size: info.Size()}, file)
}

func inputFiles(c *service.Request) []*os.File {
	files := make([]*os.File, 0, len(c.Inputs))
	for _, in := range c.Inputs {
		files = append(files, in.File)
	}
	return files
}

// extractInputs expands the call's archives: the products, then each directory --same-path names, in the order the caller
// named them. It answers where each went.
func (h *Test) extractInputs(ctx context.Context, c *service.Request, s *stage, named string, samePaths []string) (products, []string, *service.Failure) {
	if c.InputFile == nil {
		return products{}, nil, stageRefusal("could not stage the test products: no folder came with the call")
	}
	if !filepath.IsAbs(named) || filepath.Clean(named) != named || named == "/" || strings.ContainsAny(named, "=\x00") {
		return products{}, nil, cliFail("usage", "the test products must be named by an absolute path without . or .. parts", nil)
	}
	admit, failed := h.reserveInputs(ctx, c, s)
	if failed != nil {
		return products{}, nil, failed
	}
	if err := h.extract(ctx, c.InputFile, s.products, admit); err != nil {
		return products{}, nil, stagingFailure("could not stage the test products", err)
	}
	p := resolveProducts(s.products, named)
	s.shown = map[string]string{s.products: p.base}
	if len(c.Inputs) != len(samePaths) {
		return products{}, nil, stageRefusal("could not stage the directories --same-path names")
	}
	maps, failed := h.extractSame(ctx, s, inputFiles(c), samePaths, admit)
	if failed != nil {
		return products{}, nil, failed
	}
	return p, maps, nil
}

// extractSame expands one archive for each --same-path into the folder the device reads. It answers each as COPY=GUEST, the guest
// being the caller's own path unless the spec names another.
func (h *Test) extractSame(ctx context.Context, s *stage, archives []*os.File, samePaths []string, admit func(entries int) error) ([]string, *service.Failure) {
	maps := make([]string, 0, len(samePaths))
	for i, spec := range samePaths {
		host, guest, hasGuest := strings.Cut(spec, "=")
		if !hasGuest {
			guest = host
		}
		dir := filepath.Join(s.seen, fmt.Sprintf("same-%d", i))
		if err := h.extract(ctx, archives[i], dir, admit); err != nil {
			return nil, stagingFailure("could not stage "+host, err)
		}
		s.shown[dir] = host
		maps = append(maps, dir+"="+guest)
	}
	return maps, nil
}

// stamp marks the writable --same-path copies before any device sees them, so only what the run adds or changes comes back.
func (h *Test) stamp(s *stage, maps []string) *service.Failure {
	dirs := make([]string, 0, len(maps))
	for _, m := range maps {
		dir, _, _ := strings.Cut(m, "=")
		dirs = append(dirs, dir)
	}
	written, err := h.Work.Stamp(dirs)
	if err != nil {
		return stageRefusal("could not stage the writable --same-path folders: " + err.Error())
	}
	s.writable = written
	return nil
}

// callEntries is the files and folders a stage takes of its own besides what its archives make, and archiveEntries what each
// archive takes besides: the folder it is written out into and the core's private copy of it.
const (
	callEntries    = 8
	archiveEntries = 2
)

// reserveInputs takes the caller's share of the staging room for the call's archives, held until the stage is removed (the
// copies stay on disk for the whole run). It answers what each archive's extraction asks before it writes: the hold then
// covers every file, folder and link of all the archives so far, so many --same-path trees cannot take more inodes between
// them than the caller and the box have room for.
func (h *Test) reserveInputs(ctx context.Context, c *service.Request, s *stage) (func(int) error, *service.Failure) {
	if h.Budget.Reserve == nil {
		return nil, nil
	}
	var total int64
	for _, f := range append([]*os.File{c.InputFile}, inputFiles(c)...) {
		info, err := f.Stat()
		if err != nil {
			return nil, stageRefusal("could not stage the test products: " + err.Error())
		}
		total += info.Size()
	}
	// The call counts each archive's entries before it writes it (Fit), so it holds only what its own folders take until then:
	// the worst case an archive's size allows would keep a caller's other calls out of room they will never use.
	hold, err := h.Budget.Reserve(ctx, c.Principal.Account, c.Principal.UID, total, callEntries+archiveEntries)
	if err != nil {
		failed := stagingFailure("could not stage the test products", err)
		if !errors.Is(err, ports.ErrNoRoom) {
			failed = stageRefusal("could not stage the test products: no room: " + err.Error())
		}
		return nil, failed
	}
	s.release = func() { h.Budget.Release(hold) }
	if h.Budget.Fit == nil {
		return nil, nil
	}
	entries := callEntries
	return func(n int) error {
		entries += n + archiveEntries
		return h.Budget.Fit(ctx, c.Principal.Account, hold, total, entries)
	}, nil
}

// words is the call's canonical command line without the words the core replaces (those that name the caller's paths and
// the run, and the products path); --force stays only where it means something (with --clear-state).
func words(argv []string, drop []string, force bool, target string) []string {
	out := make([]string, 0, len(argv))
	for _, a := range argv {
		flag, _, _ := strings.Cut(a, "=")
		if slices.Contains(drop, flag) || (a == "--force" && !force) || (a == target && !strings.HasPrefix(a, "-")) {
			continue
		}
		out = append(out, a)
	}
	return out
}

// positional is the canonical command line's one positional (the products path), which follows the options.
func positional(argv []string) string {
	for _, a := range slices.Backward(argv) {
		if !strings.HasPrefix(a, "-") {
			return a
		}
	}
	return ""
}

// pickDevice is frostline_core._test_device: with no device named and another session live, a hosted test runs on a device of
// its own (the first free tN), as it would be refused where the solo session is busy. "" is the solo session.
func (h *Test) pickDevice(ctx context.Context) (string, *service.Failure) {
	if h.Reads.Sessions == nil {
		return "", nil
	}
	all, err := h.Reads.Sessions(ctx)
	if err != nil {
		return "", cliFail("internal", "could not read the sessions: "+err.Error(), nil)
	}
	judge := h.Judge()
	live := func(raw json.RawMessage) bool {
		var rec service.SessionRecord
		if json.Unmarshal(raw, &rec) != nil || rec.State == "ended" || rec.State == "failed" {
			return false
		}
		return rec.SupervisorPID > 0 && judge.Judge(&rec) == service.Alive
	}
	busy := false
	for _, raw := range all {
		busy = busy || live(raw)
	}
	if !busy {
		return "", nil
	}
	for n := 1; n <= testDeviceMax; n++ {
		name := fmt.Sprintf("t%d", n)
		if raw, ok := all[name]; ok && live(raw) {
			continue
		}
		return name, nil
	}
	return "", cliFail("busy", fmt.Sprintf("All %d test devices are in use by other test runs. Wait for one to finish (`frostline device list`), then try again.", testDeviceMax),
		map[string]any{"next": nextstep.Frostline("device", "list").Hint("it shows which test runs are live")})
}

func (h *Test) refuse(c *service.Request, started time.Time, f *service.Failure) (service.Reply, error) {
	return h.refuseLaunch(c, "test", started, f), nil
}

// run answers `test` and `test --list`.
func (h *Test) run(ctx context.Context, c *service.Request, started time.Time, args *schema.TestXctestArgs) (service.Reply, error) {
	list := isSet(args.List)
	name := deref(args.Name)
	if !list {
		if name == "" {
			// two runs may begin in the same second, and a name is used once
			name = "test-" + h.now().UTC().Format("20060102T150405") + "-" + strings.ToLower(rand.Text()[:6])
		}
		if !testNameRE.MatchString(name) {
			return h.refuse(c, started, cliFail("usage", "name must match [0-9A-Za-z.-]+", nil))
		}
	}
	if isSet(args.SamePathRw) && len(args.SamePath) == 0 {
		return h.refuse(c, started, cliFail("usage", "--same-path-rw goes with --same-path", nil))
	}
	if n := args.TestIterations; n != nil && (!isSet(args.RetryTestsOnFailure) || *n < 2 || *n > 20) {
		return h.refuse(c, started, cliFail("usage", "--test-iterations takes 2 to 20, with --retry-tests-on-failure: the most runs of a test that fails", nil))
	}
	if (isSet(args.Keychain) || isSet(args.KeepKeychain)) && !isSet(args.ClearState) {
		return h.refuse(c, started, cliFail("usage", "--keychain / --keep-keychain / --force go with --clear-state", nil))
	}
	variant, refused := h.testsRunOn(deref(args.Runtime), deref(args.Variant))
	if refused != nil {
		return h.refuse(c, started, refused)
	}
	failed := h.deviceForTests(deref(args.DeviceType), variant)
	if failed != nil {
		return h.refuse(c, started, failed)
	}
	tgt := launchTarget(c)
	if !list && tgt.Device == "" {
		if tgt.Device, failed = h.pickDevice(ctx); failed != nil {
			return h.refuse(c, started, failed)
		}
	}
	if err := h.Runner.Check(ctx, tgt, &ports.TestIn{}); err != nil {
		return h.refuse(c, started, failureOf(err))
	}
	st, err := h.newStage(ports.ScratchTest, model.GuestPath{})
	if err != nil {
		return service.Reply{}, stageFailure(err, "could not stage the test products")
	}
	defer st.remove()
	named := deref(args.Target)
	p, same, failed := h.extractInputs(ctx, c, st, named, args.SamePath)
	if failed != nil {
		return h.refuse(c, started, failed)
	}
	xr, failed := p.xctestrunOf(named, deref(args.Xctestrun))
	if failed != nil {
		return h.refuse(c, started, failed)
	}
	drop := []string{"--evidence-dir", "--junit", "--xctestrun", "--same-path", "--path-alias", "--name", "--runtime", "--variant"} // both are in variant
	argv := words(c.Args.Argv(), drop, isSet(args.ClearState), positional(c.Args.Argv()))
	if variant != "" {
		argv = append(argv, "--variant="+variant)
	}
	argv = append(argv, "--xctestrun="+xr, "--path-alias="+p.base+"="+p.tree, "--evidence-dir="+st.evidence)
	for _, m := range same {
		argv = append(argv, "--same-path="+m)
	}
	if isSet(args.SamePathRw) {
		if failed := h.stamp(st, same); failed != nil {
			return h.refuse(c, started, failed)
		}
	}
	if !list {
		argv = append(argv, "--name="+name)
	}
	argv = append(argv, p.target)
	in := &ports.TestIn{Argv: argv}
	if list {
		listed, listErr := h.Runner.List(ctx, tgt, in)
		if listErr != nil {
			return h.refuse(c, started, failureOf(listErr))
		}
		shown := plain(listed)
		if bundle, ok := shown["bundle"].(string); ok {
			shown["bundle"] = st.view(bundle)
		}
		return h.reply(c, "test", started, shown, func(m status.Marks) []string { return okLine(m, shown, "target", "ui", "bundle", "count") })
	}
	if err = c.MarkPrivateRun(tgt.Device, name+".test"); err != nil { // RUNS/NAME.test: names, failures and logs, before the first is written
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the results of a test on a private device could not be kept from others, so it was not started")
	}
	res, err := h.Runner.Run(ctx, tgt, in)
	if err != nil {
		f := failureOf(err)
		h.hand(ctx, c, args.Junit, args.EvidenceDir, st)
		return h.refuse(c, started, h.callerPaths(f, st, deref(args.EvidenceDir)))
	}
	return h.answer(ctx, c, started, args, st, plain(res))
}

// testsRunOn is the variant of a test run on the iOS that --runtime names, another one than the default as the token runtime.KEY, as the launch
// of an app has it; the token in --variant itself names one too. It refuses, before anything is staged, an iOS this kit lacks, one it holds as
// data only, one this box has not set up, and one whose launch inputs hold no XCTest files: setup takes those the default iOS was given.
func (h *Test) testsRunOn(runtime, variant string) (string, *service.Failure) {
	want := cmp.Or(strings.TrimSpace(runtime), lifecycle.RuntimeOf(variant))
	if want == "" {
		return variant, nil
	}
	if h.Runtimes == nil {
		return "", cliFail("unsupported", "This core reads no iOS runtimes, so it cannot test on --runtime "+want+".", nil)
	}
	rts, err := h.Runtimes()
	if err != nil {
		return "", cliFail("unsupported", "The kit's iOS runtimes could not be read: "+err.Error(), map[string]any{"next": nextstep.Frostline("doctor")})
	}
	rt, ok := lifecycle.PickRuntime(rts, want)
	if !ok {
		return "", cliFail("usage", fmt.Sprintf("This kit has no iOS runtime %q.", want), map[string]any{
			"runtimes": runtimeNames(rts), "next": nextstep.Frostline("setup", "--list").Hint("it names this kit's runtimes")})
	}
	tokens := slices.DeleteFunc(variantTokens(variant), func(tok string) bool { return strings.HasPrefix(tok, "runtime.") })
	if rt.Default {
		return strings.Join(tokens, "+"), nil
	}
	label := fmt.Sprintf("iOS %s (%s)", rt.Name(), rt.Build)
	switch {
	case rt.Status == "partial":
		return "", cliFail("unsupported", label+" is data only in this kit: it runs no tests. Nothing was started.", map[string]any{
			"runtime": rt.SetupKey, "next": nextstep.Frostline("setup", "--list").Hint("it names the runtimes this kit launches")})
	case !rt.Derived:
		return "", cliFail("unsupported", label+" is not set up on this box for this kit.", map[string]any{
			"runtime": rt.SetupKey, "next": setUpStep(&rt)})
	case !rt.Tests:
		next := setUpStep(&rt).Hint("it takes the XCTest files that the default iOS has")
		if !slices.ContainsFunc(rts, func(r lifecycle.Runtime) bool { return r.Default && r.Tests }) {
			next = nextstep.Frostline("setup", "--help").Hint("copy Xcode.app from a Mac (Xcode 26.6 or later) and give its path to the installer's option " +
				"--xctest-platform, as root: every iOS on this machine gets the XCTest files")
		}
		return "", cliFail("unsupported", label+" has no XCTest files of your Xcode yet, so it runs no tests. Nothing was started.", map[string]any{
			"runtime": rt.SetupKey, "next": next})
	}
	return strings.Join(append(tokens, "runtime."+rt.SetupKey), "+"), nil
}

// okLine is frostline_human.render's line for a verb with no renderer of its own: the verb's first four plain values.
func okLine(m status.Marks, o map[string]any, order ...string) []string {
	parts := make([]string, 0, len(order))
	for _, k := range order {
		if v, ok := o[k]; ok {
			parts = append(parts, k+" "+pyStr(v))
		}
	}
	return []string{m.OK + " test · " + strings.Join(parts, ", ")}
}

// pyStr is Python's str() of a decoded JSON scalar.
func pyStr(v any) string {
	switch x := v.(type) {
	case bool:
		if x {
			return "True"
		}
		return "False"
	case nil:
		return "None"
	case float64:
		return strings.TrimSuffix(fmt.Sprintf("%v", x), ".0")
	}
	return fmt.Sprint(v)
}

// testSummary is the part of the summary.json the runner wrote that the answer reads (frostline_test.aggregate and
// frostline_commands.lifecycle._cmd_test).
type testSummary struct {
	Target string `json:"target"`
	Mode   string `json:"mode"`
	// Note is what the runner has to say about the products: the line of the .xctestrun that it had to add, or that is missing.
	Note           string   `json:"note"`
	SkippedClasses []string `json:"skipped_classes"`
	Stops          []string `json:"stops"`
	Sessions       *struct {
		NotStarted []string `json:"not_started"`
	} `json:"sessions"`
	Tests []struct {
		Class      string   `json:"class"`
		Name       string   `json:"name"`
		Result     string   `json:"result"`
		Stop       string   `json:"stop"`
		FailedStep string   `json:"failed_step"`
		Picture    string   `json:"picture"`
		Elements   string   `json:"elements"`
		Failures   []string `json:"failures"`
	} `json:"tests"`
	Seconds float64 `json:"seconds"`
	Run     int     `json:"run"`
	Passed  int     `json:"passed"`
	Failed  int     `json:"failed"`
	Skipped int     `json:"skipped"`
	Crashed int     `json:"crashed"`
	// ExpectedFailure counts Swift Testing tests whose every issue was a known one (Xcode's "Expected Failure"); they do not fail a run.
	ExpectedFailure int `json:"expected_failure"`
	// Flaky counts the tests that failed at first and passed when they ran again (--retry-tests-on-failure). They do not fail a run; its note names them.
	Flaky      int  `json:"flaky"`
	Iterations int  `json:"iterations"`
	Finished   bool `json:"finished"`
}

// failureResult is frostline_test.failure_result: the first failed case and its evidence, or the runner stage when no case
// reported a failure.
func failureResult(s *testSummary, summaryPath, logPath string) map[string]any {
	for i := range s.Tests {
		t := &s.Tests[i]
		if t.Result != "failed" && t.Result != "crashed" {
			continue
		}
		cases := t.Class + "/" + t.Name
		step := t.FailedStep
		if step == "" {
			step = cases
		}
		reason := ""
		if len(t.Failures) > 0 {
			reason = t.Failures[0]
		}
		if reason == "" {
			if t.Result == "crashed" {
				reason = "runner stopped (" + t.Stop + ")"
			} else {
				reason = "the framework reported a failure without an assertion message"
			}
		}
		out := map[string]any{"error": "test-failed", "message": step + ": " + reason, "failed_test": cases, "failed_step": step,
			"failure_text": reason, "evidence": summaryPath}
		// what was on the screen of a UI test at that moment: files beside the summary, by their names alone
		for key, file := range map[string]string{"picture": t.Picture, "elements": t.Elements} {
			if file != "" && file == filepath.Base(file) {
				out[key] = filepath.Join(filepath.Dir(summaryPath), file)
			}
		}
		return out
	}
	stop := "no iteration"
	if len(s.Stops) > 0 {
		stop = s.Stops[len(s.Stops)-1]
	}
	var step, reason string
	switch {
	case len(s.SkippedClasses) > 0:
		step, reason = s.SkippedClasses[0], "test class stopped outside a test case"
	case s.Sessions != nil && len(s.Sessions.NotStarted) > 0:
		step, reason = s.Sessions.NotStarted[0], "selected test did not start ("+stop+")"
	case s.Run == 0:
		step, reason = "test runner", "no tests ran ("+stop+")"
	default:
		step, reason = "test runner", "suite did not finish ("+stop+")"
	}
	return map[string]any{"error": "test-failed", "message": step + ": " + reason, "failed_step": step, "failure_text": reason, "evidence": logPath}
}

// published is the evidence files the runner left in the stage, by name.
func (s *stage) published() map[string]bool {
	out := map[string]bool{}
	for _, n := range []string{"summary.json", "junit.xml", "test.log"} {
		if info, err := os.Lstat(filepath.Join(s.evidence, n)); err == nil && info.Mode().IsRegular() {
			out[n] = true
		}
	}
	return out
}

// answer is the verb's reply once the runner has finished: the counts, where the evidence went, and a failure when the run
// did not pass.
func (h *Test) answer(ctx context.Context, c *service.Request, started time.Time, args *schema.TestXctestArgs, st *stage, res map[string]any) (service.Reply, error) {
	sum, err := st.readSummary()
	if err != nil {
		return h.refuse(c, started, cliFail("internal", "the test runner left no summary", map[string]any{"next": reportIt()}))
	}
	have := st.published()
	dest := deref(args.EvidenceDir)
	handed := h.hand(ctx, c, args.Junit, args.EvidenceDir, st)
	ok := sum.Run > 0 && sum.Failed == 0 && sum.Crashed == 0 && sum.Finished && len(sum.SkippedClasses) == 0
	out := map[string]any{"ok": ok, "target": sum.Target, "mode": sum.Mode, "run": sum.Run, "passed": sum.Passed, "failed": sum.Failed,
		"skipped": sum.Skipped, "crashed": sum.Crashed, "expected_failure": sum.ExpectedFailure, "iterations": sum.Iterations, "finished": sum.Finished, "seconds": sum.Seconds,
		"skipped_classes": strs(sum.SkippedClasses), "device": res["device"], "same_paths": strs(viewAll(st, anyStrings(res["same_paths"])))}
	if sum.Note != "" {
		out["note"] = sum.Note
	}
	if isSet(args.RetryTestsOnFailure) {
		out["flaky"] = sum.Flaky
	}
	if !ok {
		for k, v := range failureResult(sum, filepath.Join(dest, "summary.json"), filepath.Join(dest, "test.log")) {
			out[k] = v
		}
	}
	if handed && dest != "" {
		if have["summary.json"] {
			out["summary"] = filepath.Join(dest, "summary.json")
		}
		if have["junit.xml"] || deref(args.Junit) != "" {
			out["junit"] = deref(args.Junit)
			if out["junit"] == "" {
				out["junit"] = filepath.Join(dest, "junit.xml")
			}
		}
		out["test_dir"] = dest
		if st.written > 0 {
			out["same_path_written"] = filepath.Join(dest, writtenDir)
		}
		if len(st.skipped) > 0 {
			out["same_path_skipped"] = st.skipped
		}
	} else {
		delete(out, "evidence")
		delete(out, "picture")
		delete(out, "elements")
		out["evidence_error"] = "No test evidence was published to your account."
	}
	if ok {
		return h.reply(c, "test", started, out, func(m status.Marks) []string {
			lines := okLine(m, out, "target", "mode", "run", "passed")
			if sum.Note != "" {
				lines = append(lines, "  Note: "+sum.Note+".")
			}
			return lines
		})
	}
	return h.failed(c, started, out)
}

func viewAll(st *stage, in []string) []string {
	out := make([]string, 0, len(in))
	for _, x := range in {
		out = append(out, st.view(x))
	}
	return out
}

func anyStrings(v any) []string {
	items, _ := v.([]any)
	out := make([]string, 0, len(items))
	for _, item := range items {
		if s, ok := item.(string); ok {
			out = append(out, s)
		}
	}
	return out
}

func strs(v []string) []string {
	if v == nil {
		return []string{}
	}
	return v
}

// failed answers a run that did not pass: the object with its error, exit 1 as every error of a kind the table names none for.
func (h *Test) failed(c *service.Request, started time.Time, out map[string]any) (service.Reply, error) {
	message, _ := out["message"].(string)
	name, _ := out["error"].(string)
	f := service.StepFailure(name, message)
	f.Cmd, f.Started = "test", true
	for k, v := range out {
		if k != "ok" && k != "error" && k != "message" && k != "cmd" && k != "ms" {
			f.Set(k, mustRaw(v))
		}
	}
	f.SetMS(float64(h.now().Sub(started).Microseconds()) / 1000)
	f.Human = func(m status.Marks) []string {
		why := ""
		if note, _ := out["note"].(string); note != "" {
			why = "Note: " + note + "."
		}
		lines := service.FailureLines(m, message, why, nextstep.Frostline("doctor").Said(string(c.Device)))
		if ev, _ := out["evidence"].(string); ev != "" {
			lines = append(lines, "  Evidence:  "+ev)
		}
		if picture, _ := out["picture"].(string); picture != "" {
			lines = append(lines, "  Screen:    "+picture)
		}
		if elements, _ := out["elements"].(string); elements != "" {
			lines = append(lines, "  Elements:  "+elements)
		}
		return lines
	}
	return f.Reply(c, h.marks(c)), nil
}

// callerPaths names a refusal's evidence by the caller's own folder: the run folder it carries is the service user's.
func (h *Test) callerPaths(f *service.Failure, st *stage, dest string) *service.Failure {
	if _, ok := f.Fields["test_dir"]; !ok {
		return f
	}
	have := st.published()
	delete(f.Fields, "test_dir")
	delete(f.Fields, "evidence")
	if dest == "" || len(have) == 0 {
		return f
	}
	f.Set("test_dir", mustRaw(dest))
	if have["test.log"] {
		f.Set("evidence", mustRaw(filepath.Join(dest, "test.log")))
	}
	return f
}

// hand gives the caller what the runner published: the evidence folder, and the JUnit file where --junit asked for it. It
// reports whether the folder arrived.
func (h *Test) hand(ctx context.Context, c *service.Request, junit, dest *string, st *stage) bool {
	if c.Artifact == nil || deref(dest) == "" {
		return false
	}
	have := st.published()
	if len(have) == 0 {
		return false
	}
	err := sendTree(ctx, c, "evidence_dir", st.evidence, func(w *tar.Writer) error { return st.addWritten(ctx, w) })
	if errors.Is(err, errWritten) { // the summary, JUnit file and log still go back, and the answer says what did not
		st.written, st.skipped = 0, []string{errWritten.Error() + ": " + service.Cause("test", err, "a written file could not be read")}
		err = sendTree(ctx, c, "evidence_dir", st.evidence)
	}
	if err != nil {
		return false
	}
	if deref(junit) != "" && have["junit.xml"] {
		st.sendJunit(c)
	}
	return true
}

// writtenDir is the folder of the evidence that holds what a test wrote in its --same-path folders: one folder per
// --same-path, named by its place among them from 0.
const writtenDir = "same-path"

// addWritten puts the files the test wrote in its --same-path folders into the evidence archive.
func (s *stage) addWritten(ctx context.Context, w *tar.Writer) error {
	if s.writable == nil {
		return nil
	}
	files, skipped, err := s.writable.Add(ctx, w, writtenDir)
	if err != nil {
		return fmt.Errorf("%w: %w", errWritten, err)
	}
	s.written, s.skipped = files, skipped
	return nil
}

var errWritten = errors.New("what the test wrote could not be handed back")

var errNoTree = errors.New("the evidence folder is not a plain folder of files")

// sendTree announces dir as the out-dir artifact slot: a tar of its regular files, which the front writes below the caller's
// folder. also writes what else goes into the same archive, none of it over the evidence's bound.
// Its every failure is a *ports.PrivateError (privateTree): the detail names the stage's private folders, so an answer says only
// what failed.
func sendTree(ctx context.Context, c *service.Request, slot string, dir string, also ...func(*tar.Writer) error) (err error) {
	defer func() { err = privateTree(err) }()
	file, err := os.CreateTemp(filepath.Dir(dir), ".out-*.tar")
	if err != nil {
		return fmt.Errorf("make the archive: %w", err)
	}
	defer func() { _ = os.Remove(file.Name()); _ = file.Close() }()
	w := tar.NewWriter(file)
	var written int64
	entries, err := os.ReadDir(dir)
	if err != nil {
		return fmt.Errorf("read the folder: %w", err)
	}
	for _, e := range entries {
		if ctxErr := ctx.Err(); ctxErr != nil {
			return fmt.Errorf("hand the evidence over: %w", ctxErr)
		}
		src, info, openErr := openPlain(filepath.Join(dir, e.Name()))
		if openErr != nil {
			return errNoTree
		}
		if headErr := w.WriteHeader(&tar.Header{Name: e.Name(), Mode: 0o600, Size: info.Size(), Typeflag: tar.TypeReg, ModTime: info.ModTime()}); headErr != nil {
			_ = src.Close()
			return fmt.Errorf("write the archive: %w", headErr)
		}
		written += info.Size()
		if written > maxEvidenceBytes {
			_ = src.Close()
			return errNoTree
		}
		_, copyErr := io.Copy(w, src)
		_ = src.Close()
		if copyErr != nil {
			return fmt.Errorf("write the archive: %w", copyErr)
		}
	}
	for _, more := range also {
		if moreErr := more(w); moreErr != nil {
			return moreErr
		}
	}
	if closeErr := w.Close(); closeErr != nil {
		return fmt.Errorf("close the archive: %w", closeErr)
	}
	info, err := file.Stat()
	if err != nil {
		return fmt.Errorf("measure the archive: %w", err)
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		return fmt.Errorf("rewind the archive: %w", err)
	}
	return c.Artifact(wire.Artifact{Name: wire.SlotName(slot), Kind: wire.ArtifactDir, Size: info.Size()}, file)
}

// privateTree is sendTree's failure in the caller's words (What) over its detail (nil for nil).
func privateTree(err error) error {
	if err == nil {
		return nil
	}
	what := "the evidence could not be packed and handed over"
	switch {
	case errors.Is(err, errWritten):
		what = "a written file could not be read"
	case errors.Is(err, errNoTree):
		what = errNoTree.Error()
	}
	return &ports.PrivateError{What: what, Err: err}
}

// headless answers `test xctest --headless`: the logic bundle runs with the device's XCTest agent, the device chosen or started by
// the runner (--up). What the runner said on stderr is the answer, and its exit is the verb's.
func (h *Test) headless(ctx context.Context, c *service.Request, started time.Time, args *schema.TestXctestHeadlessArgs) (service.Reply, error) {
	tgt := launchTarget(c)
	tree, err := h.Runner.Tree(ctx, tgt, &ports.TestIn{Argv: c.Args.Argv()})
	if err != nil {
		return h.refuse(c, started, failureOf(err))
	}
	if tree.Prefix.IsZero() { // no device to run on: what the runner said, and its exit status
		if _, sayErr := io.WriteString(c.Stderr, tree.Said); sayErr != nil {
			return h.refuse(c, started, lostOutput(sayErr))
		}
		return service.Reply{Code: tree.Exit, Started: true}, nil
	}
	st, err := h.newStage(ports.ScratchDevice, tree.Prefix)
	if err != nil {
		return service.Reply{}, stageFailure(err, "could not stage the test products")
	}
	defer st.remove()
	named := deref(args.Target)
	p, same, failed := h.extractInputs(ctx, c, st, named, args.SamePath)
	if failed != nil {
		return h.refuse(c, started, failed)
	}
	drop := []string{"--junit", "--xctestrun", "--same-path", "--path-alias", "--staged", "--said-dir"}
	argv := words(c.Args.Argv(), drop, false, positional(c.Args.Argv()))
	if explicit := deref(args.Xctestrun); explicit != "" {
		xr, bad := p.xctestrunOf(named, explicit)
		if bad != nil {
			return h.refuse(c, started, bad)
		}
		argv = append(argv, "--xctestrun="+xr)
	}
	argv = append(argv, "--path-alias="+p.base+"="+p.tree, "--staged="+p.tree, "--said-dir="+st.evidence)
	for _, m := range same {
		argv = append(argv, "--same-path="+m)
	}
	if junit := deref(args.Junit); junit != "" {
		staged := filepath.Join(st.evidence, "junit.xml")
		st.shown[staged] = junit
		argv = append(argv, "--junit="+staged)
	}
	// --json is also the command's own output flag, which the front takes: the runner's summary line (its last on stderr) is
	// asked for by the output mode
	if c.Output == wire.OutputJSON && !slices.Contains(argv, "--json") {
		argv = append(argv, "--json")
	}
	argv = append(argv, p.target)
	res, err := h.Runner.Headless(ctx, tgt, &ports.TestIn{Argv: argv})
	if err != nil {
		return h.refuse(c, started, failureOf(err))
	}
	answer := plain(res)
	if err := st.say(st.evidence, "headless.stdout", c.Stdout); err != nil {
		return h.refuse(c, started, lostOutput(err))
	}
	if err := st.say(st.evidence, "headless.stderr", c.Stderr); err != nil {
		return h.refuse(c, started, lostOutput(err))
	}
	if deref(args.Junit) != "" {
		st.sendJunit(c)
	}
	code, ok := answer["exit"].(float64)
	if !ok {
		return h.refuse(c, started, cliFail("internal", "the headless runner answered no exit status", map[string]any{"next": reportIt()}))
	}
	return service.Reply{Code: int(code), Started: true}, nil
}

func lostOutput(err error) *service.Failure {
	return cliFail("internal", "the headless run's output could not be handed back: "+service.Cause("test", err, "it could not be read"),
		map[string]any{"next": reportIt().Hint(service.InCoreLog)})
}

// maxSaidBytes bounds one stream of a headless run: the runner already keeps only the end of each.
const maxSaidBytes = 64 << 20

// say copies one stream a headless run printed (the runner's file in dir, a folder of the stage) to the caller's.
func (s *stage) say(dir, name string, to io.Writer) error {
	file, _, err := openPlain(filepath.Join(dir, name))
	if err != nil {
		return &ports.PrivateError{What: "the run's " + name + " could not be read", Err: err}
	}
	defer func() { _ = file.Close() }()
	if to == nil {
		return nil
	}
	text, err := io.ReadAll(io.LimitReader(file, maxSaidBytes))
	if err != nil {
		return &ports.PrivateError{What: "the run's " + name + " could not be read", Err: err}
	}
	if _, err := io.WriteString(to, s.view(string(text))); err != nil {
		return &ports.PrivateError{What: "the run's " + name + " could not be copied to you", Err: err}
	}
	return nil
}
