package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// The worker reads files the device writes: the app's frames folder, the run's stderr and stdout, the prefix. The guest can
// put a link, a FIFO, a sparse file or another folder at any of those names, so a guest file is opened only through the
// guest helpers below, which open it beneath a pinned folder without links, without waiting, and check what they got. Every
// other open-family call in the worker is in a function listed in workerHostOpens with the host-owned thing it opens.

// guestDoors are the worker's guest-file helpers: the only functions that may open a path a guest can name.
var guestDoors = map[string]bool{ //nolint:gochecknoglobals // a fixed table
	"ctrldispatch.go:openRegular":   true,
	"ctrldispatch.go:openRegularAt": true,
	"guestfile.go:readGuestFile":    true,
	// added by open PR #2762
	"guestfile.go:openGuestFolder":   true,
	"guestfile.go:readGuestFileAt":   true,
	"guestfile.go:readBounded":       true,
	"guestfile.go:guestFolderNames":  true,
	"guestfile.go:openGuestFolderAt": true,
	"guestfile.go:statBeneath":       true,
	"shader.go:writeBeneath":         true,
}

// workerHostOpens are the other functions that open by path, each with its reason: "host: " and the host-owned thing it
// opens, or "checked: " and why its use of a guest-named path cannot follow a link into, wait on or read a host file.
var workerHostOpens = map[string]string{ //nolint:gochecknoglobals // a fixed table
	// the control server's pinned frames folder: fr is /proc/self/fd/N of the folder openDirNoFollow pinned
	"ctrlcapture.go:bumpWant":           "checked: creates the demand page beneath the pinned folder O_CREAT|O_EXCL|O_NOFOLLOW, else openRegular",
	"ctrlcapture.go:lockPage":           "checked: LOCK_NB with a bounded wait, on a page openRegular opened",
	"ctrldispatch.go:contextFromFrames": "checked: lstat of names beneath the pinned folder, for their mtime only",
	"ctrldispatch.go:writeExclusive":    "checked: an O_CREAT|O_EXCL create beneath the pinned folder (a link at the name is EEXIST)",
	"ctrldispatch.go:writeReplace":      "checked: a private O_EXCL temp file beneath the pinned folder, renamed over the name",
	"ctrldispatch.go:exists":            "checked: an existence test of a name beneath the pinned folder; a stat neither opens nor waits",
	"ctrldispatch.go:pin":               "checked: stats the frames path to compare it with the pinned folder's device and inode",
	"ctrldispatch.go:stillLive":         "checked: the same identity test right before a mailbox publication",
	"ctrldispatch.go:dupPinned":         "checked: the same identity test before the pinned descriptor is lent",
	"ctrlserver.go:openDirNoFollow":     "checked: opens a folder from / one component at a time, O_PATH|O_NOFOLLOW",
	"ctrlserver.go:readNamesCapped":     "checked: lists the pinned folder in batches, at most a cap of names",
	"ctrldispatch.go:counterGet":        "host: the device's counters in STATE",
	"ctrldispatch.go:counterSet":        "host: the device's counters in STATE",
	"ctrldispatch.go:contextID":         "host: the device's context counter in STATE",
	"ctrldispatch.go:flock":             "host: the device's input lock in STATE (LOCK_NB, bounded by the call's deadline)",
	"ctrldispatch.go:expireRows":        "host: the launch's own run folder's rows.json (the session's run, not the app run)",
	"clockhold.go:clockHoldMain":        "host: the runner's lock on the phone's time page, a descriptor the runner opened; it waits for the runner's whole life",
	"clockhold.go:writeClockNote":       "host: the run's control folder (R/control), O_NOFOLLOW",
	"serviceclient.go:toolsDir":         "host: this program's own path, in the kit",
	"serviceclient.go:insideNamespace":  "host: the record of the namespace service, in a folder that only root writes",
	"treeidentity.go:treeIdentity":      "host: the iOS runtime of the account's state, which no guest writes: an lstat of it and of what is below, never a read",
	"treeidentity.go:treeFolder":        "host: the same tree's folders, O_NOFOLLOW, for their names",
	"shaderservice.go:again":            "host: the launch's own run folder's flmsl.log, O_NOFOLLOW, and /dev/null",
	"dnssd.go:followResolver":           "host: the machine's resolver file, or the namespace service's copy of it, which the device sees read-only",
	"framelogs.go:flushTail":            "host: the copied frame logs' tail in the launch's run folder",
	"framelogs.go:write":                "host: the copied frame logs in the launch's run folder (O_NOFOLLOW)",
	"handoff.go:childPids":              "host: /proc of the worker's children",
	"handoff.go:procState":              "host: /proc of a process",
	"handoff.go:readHandoff":            "host: /proc/self/fd says what the handoff descriptor is",
	"handoff.go:startTicks":             "host: /proc of a process",
	"launchworker.go:launchWorkerMain":  "host: the launch folder launch.py made (its working folder): the plan, and the runner's output files O_EXCL",
	"launchworker.go:runnerEnds":        "host: completion.json in the launch folder launch.py made",
	"launchworker.go:startRunner":       "host: /dev/null, the runner's stdin",
	"launchworker.go:lookPath":          "host: the plan's PATH, to find the runner's program",
	"launchworker.go:selfDigestOK":      "host: /proc/self/exe",
	"mslhold.go:mine":                   "host: the sleepers' marks in the shader cache's tmp folder, which no guest writes (O_EXCL|O_NOFOLLOW; an Lstat)",
	"monitor.go:readSmall":              "host: /proc of a process",
	"monitor.go:scan":                   "host: the /proc listing",
	"monitor.go:lexists2":               "host: the launch run folder's release marker",
	"monitor.go:devIno":                 "checked: the device and inode of a watched path, to see it replaced; a stat neither opens nor waits",
	"repin.go:offList":                  "host: /proc of a process",
	"repin.go:processTree":              "host: /proc of a process tree",
	"repin.go:unitProcs":                "host: the launch unit's cgroup",
	"runner.go:arm":                     "host: the runner's control folder (R/control), to watch it",
	"runner.go:watchStale":              "host: the runner's control folder, to see it replaced",
	"runner.go:requestPending":          "host: the runner's control folder's requests",
	"runner.go:writeEnded":              "host: the runner's control folder: the ending word run.sh wrote and the ended record",
	"supervise.go:pidNames":             "host: /proc of a process",
	"runner.go:generationFd":            "host: /proc/self/fd says the channel is a socket, or the fd a pidfd of the app",
	"supervise.go:statSig":              "checked: a change key (device, inode, mtime, size) of a run file; a stat neither opens nor waits",
	"supervise.go:lexists":              "checked: an existence test that follows no link at the name",
	"supervise.go:adoptApp":             "host: /proc/self/fdinfo of the app's pidfd",
	"supervise.go:belowSession":         "host: /proc of a process",
	"supervise.go:controllerFolder":     "host: the controller-runs folder in STATE, pinned and owner-checked",
	"supervise.go:ownFolderAt":          "host: one controller folder beneath it, O_NOFOLLOW",
	"supervise.go:recordExists":         "host: a controller record beneath it, O_NOFOLLOW",
	"supervise.go:writeRecord":          "host: a controller record beneath it, O_CREAT|O_EXCL|O_NOFOLLOW",
	"supervise.go:execBusy":             "host: the exec slot locks in STATE (LOCK_NB)",
	"supervise.go:psaveTick":            "host: the periodic app-data save's output in the launch's run folder",
	"supervise.go:unitOOM":              "host: the launch unit's cgroup memory.events",
}

// openUntilPR2761And2762 are the functions that still open a guest file by plain path on main: open PRs #2761 and #2762
// move each onto the guest helpers. This set only shrinks; it must end empty.
var openUntilPR2761And2762 = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"shader.go:signature": "#2762 F1: stats the frames files by path",
}

// openNotOwnedYet are guest-path readers this guard found that no open PR moves yet; each needs a fix that empties it.
var openNotOwnedYet = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"ctrldispatch.go:generation": "lists the prefix (the frames folder's parent) by path, every name at once, to count frames.g<N>",
}

// workerOpenCall says whether pkg.name opens, reads, stats (following links), lists, locks or maps a file by path.
func workerOpenCall(pkg, name string) bool {
	switch pkg {
	case "os":
		switch name {
		case "Open", "OpenFile", "OpenRoot", "Create", "CreateTemp", "ReadFile", "WriteFile", "ReadDir", "DirFS", "Stat", "Lstat",
			"Readlink", "Truncate":
			return true
		}
	case "syscall", "golang.org/x/sys/unix":
		switch name {
		case "Open", "Openat", "Openat2", "Creat", "Stat", "Lstat", "Readlink", "Flock", "Mmap", "Truncate":
			return true
		}
	case "io/ioutil":
		return true
	case "path/filepath":
		return name == "Glob" || name == "Walk" || name == "WalkDir" || name == "EvalSymlinks"
	}
	return false
}

type workerOpen struct {
	key string // file:function
	at  string // file:line
}

// workerOpens lists every open-family call in the worker's production files, by the function it is in.
func workerOpens(t *testing.T, dir string) []workerOpen {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	files := token.NewFileSet()
	var out []workerOpen
	for _, e := range entries {
		name := e.Name()
		if !strings.HasSuffix(name, ".go") || strings.HasSuffix(name, "_test.go") {
			continue
		}
		f, err := parser.ParseFile(files, path.Join(dir, name), nil, 0)
		if err != nil {
			t.Fatal(err)
		}
		out = append(out, fileOpens(files, name, f)...)
	}
	return out
}

func fileOpens(files *token.FileSet, name string, f *ast.File) []workerOpen {
	pkgs := map[string]string{}
	for _, i := range f.Imports {
		p, err := strconv.Unquote(i.Path.Value)
		if err != nil {
			continue
		}
		local := path.Base(p)
		if i.Name != nil {
			local = i.Name.Name
		}
		pkgs[local] = p
	}
	var out []workerOpen
	for _, decl := range f.Decls {
		owner := name + ":<package level>"
		if fn, ok := decl.(*ast.FuncDecl); ok {
			owner = name + ":" + fn.Name.Name
		}
		ast.Inspect(decl, func(n ast.Node) bool {
			s, ok := n.(*ast.SelectorExpr)
			if !ok {
				return true
			}
			x, ok := s.X.(*ast.Ident)
			if !ok {
				return true
			}
			if pkg, imported := pkgs[x.Name]; imported && workerOpenCall(pkg, s.Sel.Name) {
				p := files.Position(s.Pos())
				out = append(out, workerOpen{key: owner, at: name + ":" + strconv.Itoa(p.Line) + " " + x.Name + "." + s.Sel.Name})
			}
			return true
		})
	}
	return out
}

// TestWorkerOpensGuestFilesThroughTheHelpers fails when a function opens a file by path and is neither a guest helper nor
// a listed host-owned use: a new reader of a frame, a log or a prefix file must use openRegular, openRegularAt,
// readGuestFile or openGuestFolder.
func TestWorkerOpensGuestFilesThroughTheHelpers(t *testing.T) {
	seen := map[string]bool{}
	for _, o := range workerOpens(t, ".") {
		seen[o.key] = true
		if guestDoors[o.key] || workerHostOpens[o.key] != "" || openUntilPR2761And2762[o.key] != "" || openNotOwnedYet[o.key] != "" {
			continue
		}
		t.Errorf("%s in %s opens a file by path: open a guest file with openRegular or openRegularAt beneath its pinned "+
			"folder (openGuestFolder), or readGuestFile; a host-owned file goes in workerHostOpens with what it is", o.at, o.key)
	}
	for _, table := range []map[string]string{workerHostOpens, openUntilPR2761And2762, openNotOwnedYet} {
		for k := range table {
			if !seen[k] {
				t.Errorf("%s is listed but opens nothing by path any more: drop it", k)
			}
		}
	}
	for k := range workerHostOpens {
		if r := workerHostOpens[k]; !strings.HasPrefix(r, "host: ") && !strings.HasPrefix(r, "checked: ") {
			t.Errorf("%s: a listed use says what host-owned thing it opens (host: ...) or why it is safe (checked: ...)", k)
		}
	}
	for _, open := range []map[string]string{openUntilPR2761And2762, openNotOwnedYet} {
		if both := intersect(workerHostOpens, open); both != "" {
			t.Errorf("%s is listed both as allowed and as open", both)
		}
	}
}

// intersect is the first key (in order) a and b both hold, or "".
func intersect(a, b map[string]string) string {
	keys := []string{}
	for k := range a {
		if _, ok := b[k]; ok {
			keys = append(keys, k)
		}
	}
	slices.Sort(keys)
	if len(keys) == 0 {
		return ""
	}
	return keys[0]
}

// TestWorkerGuardSeesANewReader: a plain read of a frames file in a new function is found and is in no table.
func TestWorkerGuardSeesANewReader(t *testing.T) {
	const src = `package main

import "os"

func newReader(frames string) ([]byte, error) { return os.ReadFile(frames + "/display.present") }

func helper(fd int) ([]byte, error) { return readGuestFileAt(fd, "display.present", 24) }
`
	files := token.NewFileSet()
	f, err := parser.ParseFile(files, "new.go", src, 0)
	if err != nil {
		t.Fatal(err)
	}
	got := fileOpens(files, "new.go", f)
	if len(got) != 1 || got[0].key != "new.go:newReader" || got[0].at != "new.go:5 os.ReadFile" {
		t.Fatalf("want the one plain read in newReader, got %v", got)
	}
}
