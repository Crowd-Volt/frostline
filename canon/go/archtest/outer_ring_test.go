package archtest

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// The outer ring: service, api, cli and the neutral packages that sit between them. The inner rules (domain, ports,
// adapters) are in architecture_test.go. The outer rules say which way the dependencies run:
//
//	domain <- ports <- service -> api/wire          service reaches api only through the call's vocabulary
//	api   -/-> cli                                  a transport never depends on a front
//	codemode, session                               neutral: schema, domain and each other, nothing above them
//
// codemode (the Code Mode surface and its MCP tools) and session (the agent session store) are imported by both api/mcp and
// the front, so they live above neither: they are top-level packages, not under cli/, where api/mcp reached into the front.

// outerRingReason is why a file in dir may not import path, or "" when it may. Test files may also compose api/local, the
// transport that admits callers, because a service test builds the real admission it runs under.
func outerRingReason(dir, path string, isTest bool) string {
	switch {
	case within(dir, "service"):
		switch {
		case !within(path, "frostline/api"):
		case path == "frostline/api/wire":
		case isTest && path == "frostline/api/local":
		default:
			return "service reaches api only through api/wire (the call's vocabulary); a transport comes in through ports (ports.Admission)"
		}
		if within(path, "frostline/cli") && !isTest {
			return "service never imports a front (its tests may, to run the front's grammar as the oracle)"
		}
	case within(dir, "api") && within(path, "frostline/cli"):
		return "api never imports cli: what both need lives in a neutral package (codemode, session)"
	case dir == "codemode" || dir == "session" || within(dir, "codemode") || within(dir, "session"):
		for _, upper := range []string{"api", "cli", "service", "adapters", "cmd", "ports"} {
			if within(path, "frostline/"+upper) {
				return "codemode and session are neutral: they import schema, domain and each other, nothing above them"
			}
		}
	}
	return ""
}

func TestOuterRingImports(t *testing.T) {
	walkAll(t, func(path string, file *ast.File, files *token.FileSet) {
		dir := filepath.ToSlash(filepath.Dir(path))
		isTest := strings.HasSuffix(path, "_test.go")
		for _, spec := range file.Imports {
			importPath, err := strconv.Unquote(spec.Path.Value)
			if err != nil {
				t.Fatal(err)
			}
			if reason := outerRingReason(dir, importPath, isTest); reason != "" {
				t.Errorf("%s: %s cannot import %s: %s", files.Position(spec.Pos()), dir, importPath, reason)
			}
		}
	})
}

func TestOuterRingReasonsCoverEveryEdge(t *testing.T) {
	for _, tc := range []struct {
		dir, path string
		isTest    bool
		refused   bool
	}{
		{"service", "frostline/api/wire", false, false},
		{"service/verbs/lifecycle", "frostline/api/wire", false, false},
		{"service", "frostline/api/local", false, true},
		{"service", "frostline/api/local", true, false},
		{"service/verbs/observe", "frostline/api/local", false, true},
		{"service", "frostline/api/https", true, true},
		{"service", "frostline/api/mcp", false, true},
		{"service", "frostline/api/signedmanifest", false, true},
		{"service", "frostline/cli/argparse", true, false},
		{"api/mcp", "frostline/cli/codemode", false, true},
		{"api/https", "frostline/cli/serve", true, true},
		{"api/mcp", "frostline/codemode", false, false},
		{"codemode", "frostline/api/wire", false, true},
		{"codemode", "frostline/schema", false, false},
		{"session", "frostline/cli/argparse", false, true},
		{"session", "frostline/codemode", false, false},
		{"cli/serve", "frostline/session", false, false},
	} {
		if got := outerRingReason(tc.dir, tc.path, tc.isTest) != ""; got != tc.refused {
			t.Errorf("%s importing %s (test %v): refused %v, want %v", tc.dir, tc.path, tc.isTest, got, tc.refused)
		}
	}
}

// Some of the service layer's I/O is the layer reaching for the machine itself. A verb talks to the machine through ports
// (ENGINE-DESIGN): no process started, no file written, no socket opened from service/verbs. serviceIO is every use that is
// there now, per file and kind, with the E1 lane that moves it behind a port; the number may only shrink, and a file or kind
// that is not listed has none.
//
// Kinds: exec (os/exec), write (os file creation, removal, rename, chmod, truncate), socket (net dial/listen, net/http).
var serviceIO = map[string]int{
	// TODO(E1 record capture: Runtime.Frames, and the media tools behind ports.Media): the media verbs stage their reads
	// in private temp files and run ffmpeg to mux audio.
	"service/verbs/observe/media.go|write":       2,
	"service/verbs/observe/media_files.go|write": 2,
	// TODO(E1 test orchestration): `test` makes and fills its own stage folders and writes the evidence tar.
	"service/verbs/lifecycle/test.go|write": 6,
}

var (
	writeCalls = []string{"WriteFile", "Create", "OpenFile", "Mkdir", "MkdirAll", "MkdirTemp", "CreateTemp", "Remove", "RemoveAll",
		"Rename", "Symlink", "Link", "Chmod", "Chown", "Lchown", "Truncate", "Chtimes", "OpenRoot"}
	socketCalls = []string{"Dial", "DialTimeout", "DialTCP", "DialUDP", "DialUnix", "Listen", "ListenTCP", "ListenUDP", "ListenUnix",
		"ListenPacket", "Dialer", "ListenConfig", "FileConn", "FileListener"}
)

// ioKinds lists, per kind, the uses of the machine in one file.
func ioKinds(file *ast.File) map[string]int {
	names := map[string]string{} // the name a file calls an imported package by -> its path
	found := map[string]int{}
	for _, spec := range file.Imports {
		importPath, err := strconv.Unquote(spec.Path.Value)
		if err != nil {
			continue
		}
		name := filepath.Base(importPath)
		if spec.Name != nil {
			name = spec.Name.Name
		}
		names[name] = importPath
		switch importPath {
		case "os/exec":
			found["exec"]++ // the import itself is the use: nothing in a verb runs a process
		case "net/http":
			found["socket"]++
		}
	}
	ast.Inspect(file, func(node ast.Node) bool {
		selector, ok := node.(*ast.SelectorExpr)
		if !ok {
			return true
		}
		ident, ok := selector.X.(*ast.Ident)
		if !ok {
			return true
		}
		switch names[ident.Name] {
		case "os":
			if slices.Contains(writeCalls, selector.Sel.Name) {
				found["write"]++
			}
			if selector.Sel.Name == "StartProcess" {
				found["exec"]++
			}
		case "net":
			if slices.Contains(socketCalls, selector.Sel.Name) {
				found["socket"]++
			}
		case "os/exec":
			found["exec"]++
		case "io/ioutil":
			if selector.Sel.Name == "WriteFile" || selector.Sel.Name == "TempFile" || selector.Sel.Name == "TempDir" {
				found["write"]++
			}
		}
		return true
	})
	return found
}

func TestServiceVerbsReachTheMachineOnlyThroughPorts(t *testing.T) {
	found := map[string]int{}
	walkSources(t, "service/verbs", func(path string, source []byte) {
		file, err := parser.ParseFile(token.NewFileSet(), path, source, parser.SkipObjectResolution)
		if err != nil {
			t.Fatal(err)
		}
		for kind, n := range ioKinds(file) {
			found[filepath.ToSlash(path)+"|"+kind] = n
		}
	})
	checkRatchet(t, "serviceIO", "uses of the machine", serviceIO, found,
		"a verb talks to the machine through a port (ports/), implemented in adapters/: no process, file or socket of its own")
}

func TestIOKindsSeesEveryShape(t *testing.T) {
	const source = `package p
import (
	"regexp"
	"net"
	"net/http"
	"os"
	run "os/exec"
	fs "os"
)
func f() {
	_ = os.WriteFile("a", nil, 0)
	_ = fs.Remove("a")
	_, _ = os.ReadFile("a")
	_ = run.Command("x")
	_, _ = net.Dial("tcp", "x")
	var d net.Dialer
	_ = d
	_ = http.StatusOK
	_, _ = os.Stat("a")
	root, _ := os.OpenRoot("d")
	_ = root
	_, _ = os.StartProcess("x", nil, nil)
}
`
	file, err := parser.ParseFile(token.NewFileSet(), "p.go", source, parser.SkipObjectResolution)
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]int{"write": 3, "exec": 3, "socket": 3}
	if got := ioKinds(file); fmt.Sprint(got) != fmt.Sprint(want) {
		t.Fatalf("kinds = %v, want %v (a write through each name of os, the exec import and call, the dial, the dialer and net/http)", got, want)
	}
}

// walkAll parses every Go file under the module (tests included), skipping vendored and tool code.
func walkAll(t *testing.T, visit func(path string, file *ast.File, files *token.FileSet)) {
	t.Helper()
	root := os.DirFS("..")
	files := token.NewFileSet()
	err := fs.WalkDir(root, ".", func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if entry.IsDir() {
			if path != "." && (strings.HasPrefix(entry.Name(), ".") ||
				entry.Name() == "testdata" || entry.Name() == "vendor" || entry.Name() == "tools") {
				return fs.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(path, ".go") {
			return nil
		}
		source, err := fs.ReadFile(root, path)
		if err != nil {
			return err
		}
		file, err := parser.ParseFile(files, path, source, parser.SkipObjectResolution)
		if err != nil {
			return err
		}
		visit(path, file, files)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

// Core-owned state is SQLite (ROOT-RULING-engine-1130 "State"); a JSON file is for what the person or another tool reads (an
// artifact), for the Python runtime's own protocol (inside the runtime adapter), or for what a client keeps on the caller's own
// machine. A write of a .json file anywhere else is state that has no store: this finds it.
func jsonWriteAllowed(path string) bool {
	for _, prefix := range []string{"cli", "cmd/frostline", "cmd/schemagen", "cmd/treecensus", "adapters/pyruntime",
		"adapters/artifacts", "api/mcp", "codemode", "session", "parity", "test", "tools"} {
		if within(path, prefix) {
			return true
		}
	}
	return false
}

var jsonWriterName = regexp.MustCompile(`^(?:[Ww]rite\w*|[Cc]reate\w*|[Oo]penFile|[Oo]penat|[Rr]ename|[Aa]tomic\w*|[Pp]roject\w*|[Pp]ersist\w*|[Ss]ave(?:[A-Z]\w*)?|[Pp]ut|[Kk]eep\w*|Text)$`)

// jsonNames are the package-level names of one package whose value is a string with ".json" in it.
func jsonNames(files []*ast.File) map[string]bool {
	names := map[string]bool{}
	for _, file := range files {
		for _, decl := range file.Decls {
			gen, ok := decl.(*ast.GenDecl)
			if !ok {
				continue
			}
			for _, spec := range gen.Specs {
				value, ok := spec.(*ast.ValueSpec)
				if !ok {
					continue
				}
				for i, name := range value.Names {
					if i < len(value.Values) && mentionsJSON(value.Values[i], nil) {
						names[name.Name] = true
					}
				}
			}
		}
	}
	return names
}

// mentionsJSON reports a string literal with ".json" in it, or a name known to hold one, below expression.
func mentionsJSON(expression ast.Node, known map[string]bool) bool {
	found := false
	ast.Inspect(expression, func(node ast.Node) bool {
		switch node := node.(type) {
		case *ast.BasicLit:
			if node.Kind == token.STRING && strings.Contains(node.Value, ".json") && !strings.Contains(node.Value, ".jsonl") {
				found = true
			}
		case *ast.Ident:
			if known[node.Name] {
				found = true
			}
		case *ast.SelectorExpr: // a name another package declared: status.json through hostfacts.StatusRecord
			if known[node.Sel.Name] {
				found = true
			}
		}
		return !found
	})
	return found
}

// jsonWrites counts the calls in file that write a file whose name is a .json one: a call whose callee's name says it writes
// (os.WriteFile, a Put, a projectRunFile), with such a name among its arguments.
func jsonWrites(file *ast.File, known map[string]bool) int {
	n := 0
	// A path kept in a local variable first: x := ".added.json" or x := filepath.Join(dir, ".source.json").
	known = maps.Clone(known)
	ast.Inspect(file, func(node ast.Node) bool {
		if assign, ok := node.(*ast.AssignStmt); ok && len(assign.Lhs) == len(assign.Rhs) {
			for i, lhs := range assign.Lhs {
				if ident, isIdent := lhs.(*ast.Ident); isIdent && mentionsJSON(assign.Rhs[i], known) {
					known[ident.Name] = true
				}
			}
		}
		return true
	})
	ast.Inspect(file, func(node ast.Node) bool {
		call, ok := node.(*ast.CallExpr)
		if !ok {
			return true
		}
		var callee string
		switch fn := call.Fun.(type) {
		case *ast.SelectorExpr:
			callee = fn.Sel.Name
		case *ast.Ident:
			callee = fn.Name
		}
		if !jsonWriterName.MatchString(callee) || readOnlyOpen(callee, call) {
			return true
		}
		for _, arg := range call.Args {
			if mentionsJSON(arg, known) {
				n++
				break
			}
		}
		return true
	})
	return n
}

// jsonState is every .json write outside the packages that may make one, with what replaces it. The number may only shrink.
var jsonState = map[string]int{
	// the request and the answer of a device's conditions keeper, a process of its own that must read and write them when the core is
	// down, and presets.json, which a person may edit
	"adapters/conditions/host_linux.go":   3,
	"adapters/conditions/keeper_linux.go": 3,
	// TODO(E1 JSON->SQLite): a saved store's receipt (meta.json) travels with its data: the runtime's `up --from` and the saved-data
	// save still read it; it becomes a row of the store when `up` reads saved data through Go.
	"adapters/saveddata/saveddata_linux.go": 1,
	// the word of a private device lives as long as the saved logins beside it, which are files: a store that is removed or put back
	// must not leave a signed-in device open, and the word is synced to the disk before the device starts
	"private/book.go": 1,
	// TODO(E1 record capture): the recorder's identity.json goes with the record engine into SQLite.
	"cmd/frostline-core/record_directory.go": 1,
	// TODO(E1 Python dispatcher cleanup): the OCR engine's record is Python's, written beside the engine it fetched.
	"adapters/hostfacts/ocr_fetch_linux.go": 1,
	// TODO(E1 report and expect): outputs the person reads (the report bundle, an unmet expectation's tree) are artifacts; their
	// writers move into one artifacts adapter. The autopsy engine writes nothing (it only reads a run), so this is not its entry.
	"service/verbs/observe/report_collect.go": 5,
	"service/verbs/observe/expect.go":         1,
	// No state: the parts of a recording's archive, drawn in memory for the tests of a review.
	"review/reviewtest/reviewtest.go": 2,
}

func TestNoJSONStateOutsideArtifactsRuntimeAndClients(t *testing.T) {
	var checked []*ast.File
	paths := map[*ast.File]string{}
	var every []*ast.File
	walkAll(t, func(path string, file *ast.File, _ *token.FileSet) {
		if strings.HasSuffix(path, "_test.go") {
			return
		}
		every = append(every, file)
		if jsonWriteAllowed(filepath.ToSlash(path)) {
			return
		}
		checked = append(checked, file)
		paths[file] = filepath.ToSlash(path)
	})
	known := jsonNames(every) // every package's names: a constant one package declares and another writes to
	found := map[string]int{}
	for _, file := range checked {
		if n := jsonWrites(file, known); n > 0 {
			found[paths[file]] = n
		}
	}
	checkRatchet(t, "jsonState", "writes of a .json file", jsonState, found,
		"core state belongs in the SQLite store (adapters/sqlite); an output the person reads is an artifact; the runtime's own protocol is the runtime adapter's")
}

// readOnlyOpen reports an Openat or OpenFile whose flags argument (Openat's third, OpenFile's second) is O_RDONLY OR-ed only with flags
// that neither write nor create, each named as itself from os, unix or syscall: a read, not a write. Anything else there (a variable,
// a literal, a call, another operator, the same name from any other package or value) is no proof, so the call stays counted
func readOnlyOpen(callee string, call *ast.CallExpr) bool {
	flagPackages := map[string]bool{"os": true, "unix": true, "syscall": true}
	at := map[string]int{"Openat": 2, "openat": 2, "OpenFile": 1, "openFile": 1}
	i, ok := at[callee]
	if !ok || len(call.Args) <= i {
		return false
	}
	readSafe := map[string]bool{"O_RDONLY": true, "O_NOFOLLOW": true, "O_NONBLOCK": true, "O_CLOEXEC": true, "O_DIRECTORY": true,
		"O_NOCTTY": true, "O_PATH": true, "O_LARGEFILE": true, "O_NOATIME": true}
	rdonly := false
	var leaves func(e ast.Expr) bool
	leaves = func(e ast.Expr) bool {
		switch n := e.(type) {
		case *ast.ParenExpr:
			return leaves(n.X)
		case *ast.BinaryExpr:
			return n.Op == token.OR && leaves(n.X) && leaves(n.Y)
		case *ast.SelectorExpr:
			if pkg, isIdent := n.X.(*ast.Ident); !isIdent || !flagPackages[pkg.Name] {
				return false
			}
			rdonly = rdonly || n.Sel.Name == "O_RDONLY"
			return readSafe[n.Sel.Name]
		}
		return false
	}
	return leaves(call.Args[i]) && rdonly
}

func TestJSONWritesSeesEveryShape(t *testing.T) {
	const source = `package p
import ("os"; "path/filepath")
const record = "x-record.json"
func a() { _ = os.WriteFile(filepath.Join("d", "x.json"), nil, 0) }
func b() { projectRunFile("run", "boot.json", nil) }
func c() { _ = os.WriteFile(record, nil, 0) }
func d() { _, _ = os.ReadFile("x.json"); _ = os.WriteFile("trace.jsonl", nil, 0); writeAll("x.txt") }
func e() { b.Text("report.json", nil); put("summary.json", nil) }
func f() { p := filepath.Join("d", ".added.json"); _ = os.WriteFile(p, nil, 0) }
func g() { _ = os.WriteFile(hostfacts.StatusRecord, nil, 0) }
const statusRecord = "status.json"
func h() { _, _ = unix.Openat(d, "x.json", unix.O_RDONLY|unix.O_NOFOLLOW, 0); _, _ = unix.Openat(d, "y.json", unix.O_WRONLY|unix.O_CREAT, 0o600) }
func i() { _, _ = os.OpenFile("z.json", os.O_RDONLY|os.O_CREATE, 0o600) }
func j() { fl := unix.O_WRONLY | unix.O_CREAT; _, _ = unix.Openat(d, "a.json", unix.O_RDONLY|fl, 0o600) }
func k() { _, _ = unix.Openat(d, "b.json", unix.O_RDONLY|wr, 0o600) }
func l() { _, _ = os.OpenFile("c.json", os.O_RDONLY|mode, 0o600) }
func m() { _, _ = unix.Openat(d, "e.json", unix.O_RDONLY|1|0o100, 0o600) }
const wr = unix.O_WRONLY | unix.O_CREAT
const O_NOFOLLOW = unix.O_WRONLY | unix.O_CREAT
func n() { _, _ = unix.Openat(d, "f.json", unix.O_RDONLY|O_NOFOLLOW, 0o600); _, _ = os.OpenFile("g.json", os.O_RDONLY|flags.O_NOFOLLOW, 0o600) }
func o() { _, _ = unix.Openat(d, "h.json", local.O_RDONLY|unix.O_NOFOLLOW, 0o600); _, _ = os.OpenFile("i.json", syscall.O_RDONLY|syscall.O_CLOEXEC, 0) }
`
	file, err := parser.ParseFile(token.NewFileSet(), "p.go", source, parser.SkipObjectResolution)
	if err != nil {
		t.Fatal(err)
	}
	known := jsonNames([]*ast.File{file})
	known["StatusRecord"] = true // a constant another package declared
	if got := jsonWrites(file, known); got != 16 {
		t.Fatalf("json writes = %d, want 16 (a join, a projection, a named constant, a bundle's Text, a Put, a local path, another package's name, "+
			"an Openat for writing, an OpenFile that creates, O_RDONLY OR-ed with a variable, a constant, a mode and literals, and a flag named "+
			"from no flag package: a package-local O_NOFOLLOW, another package's, another value's O_RDONLY; "+
			"not a read, a read-only Openat or OpenFile from unix, os or syscall, a .jsonl, or a .txt)", got)
	}
}
