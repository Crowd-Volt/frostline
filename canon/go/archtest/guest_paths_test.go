package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"path"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// Ruling 36: a guest folder is read only through adapters/guest, with a per-call budget. A host record's path to one
// is a model.GuestPath, which only adapters/guest unwraps; the raw-read allowlist names only host-owned things.

// guestRootFields are the record fields (by Go name or JSON name) that name guest-writable folders when they hold text.
var guestRootFields = map[string]bool{"AppRun": true, "Frames": true, "Prefix": true, "app_run": true, "frames": true, "prefix": true} //nolint:gochecknoglobals // a fixed table

// pathish are the endings of a record field's name that may name a folder: in a host record's types every such field
// is a model.GuestPath, a model.HostPath, or one of hostRecordFields (REVIEW-1605: a guest folder under another name).
var pathish = []string{"dir", "path", "prefix", "root", "frames", "run", "container", "home", "folder"} //nolint:gochecknoglobals // a fixed table

// hostRecordFields are the folder-like text fields of host records that are not guest folders, each with its reason.
var hostRecordFields = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"adapters/hostfacts/control_session_linux.go:Run":    "host: the run folder the host records",
	"adapters/hostfacts/control_session_linux.go:Launch": "a LaunchName: only the launch's checked base name is kept, never the path",
	"adapters/hostfacts/status_linux.go:Run":             "host: the run folder the host records",
	"adapters/hostfacts/status_kit_linux.go:Home":        "host: the installed kit's own folder, the root of the files `version` reads",
	"domain/status/status.go:Run":                        "host: the run folder the host records, and status's answer for it",
	"domain/status/status.go:Dir":                        "an app record's folder, printed in status's answer, never opened",
}

// ruling36Unwrap are the functions outside adapters/guest that still unwrap a guest path, with their number of calls,
// each to move onto the door; one no longer used fails (REVIEW-1605 B2).
var ruling36Unwrap = map[string]int{} //nolint:gochecknoglobals // a fixed table

// ruling36Open are the allowlist entries root knows still read guest data in the core; each is to move into the device.
var ruling36Open = []string{"adapters/hostfacts/saved_data_linux.go:AccountAppDataUsage"} //nolint:gochecknoglobals // a fixed table

// Ruling 38: observe.URLSchemes, the parse of an installed bundle's Info.plist for its URL schemes, stays in the core as
// a bounded exception to ruling 36 rule 1. Its input comes through adapters/guest (readAppPlist), at most 1 MiB, and a
// binary list's decode is memoised by index and budgeted at 4 times the input (REVIEW-1614). It is no allowlist entry.

// hostPathMints are the functions that make a model.HostPath, with their number of calls: each wraps a configured host
// root (the state folder, a control root), so a guest folder decoded some other way cannot be made one (REVIEW-1605
// B3). One that changes fails.
var hostPathMints = map[string]int{ //nolint:gochecknoglobals // a fixed table
	"adapters/hostfacts/runlogs_linux.go:RunLimits":                  1,
	"adapters/hostfacts/logs_linux.go:runsFolder":                    1, // the configured state folder
	"adapters/hostfacts/logs_linux.go:folder":                        1, // the same, to pin a log folder beneath it
	"adapters/hostfacts/observation_orientation_linux.go:OpenFrames": 1,
	"adapters/hostfacts/url_routes_linux.go:readAppPlist":            1, // Endpoint.Root: the configured state folder
	"adapters/hostfacts/conditions_linux.go:ReadConditionedDevice":   1, // the configured state folder, resolved, for guest.DeviceFolder
	"adapters/workspace/workspace.go:Staging":                        1, // Space.State: the configured state folder, resolved, for guest.DeviceFolder
}

// guestKeyTexts are the functions that read a guest folder's record key (app_run, frames, prefix) as text: a map index,
// a getter's argument (str(s.doc, "prefix")) or a key list, outside model.NewGuestPath. Such a path escapes the GuestPath
// typing of the record fields above, so each is pinned with its number of reads and why: "text:" it is no folder (a count,
// an answer's member) or is only compared or printed, "host:" what it names is checked to be host-owned, "open:" it is
// opened by path and is to move onto adapters/guest. A new read fails, and so does a pinned one that changed.
var guestKeyTexts = map[string]struct { //nolint:gochecknoglobals // a fixed table
	why string
	n   int
}{
	"adapters/autopsy/engine_linux.go:Analyze":                      {"host: readStageReaps keeps the app run's checked base name and reads STATE/control/<name>", 1},
	"adapters/autopsy/engine_linux.go:extraRoots":                   {"open: evidenceRoot stats and resolves the app run and frames by path, and the folder walker reads below them", 2},
	"adapters/hostfacts/recording_linux.go:countFrames":             {"host: the recording's own folder through its os.Root", 1},
	"adapters/hostfacts/recording_linux.go:recovered":               {"host: the summary's frame count", 1},
	"adapters/hostfacts/stopfinish_linux.go:finish":                 {"text: waited on until no device process names it (waitPrefixGone), never opened", 2},
	"adapters/hostfacts/teardown_inspect_linux.go:privateRoot":      {"host: refused unless it is STATE/dn-<hex8>/p, and only its namespace is kept", 1},
	"adapters/hostfacts/teardown_inspect_linux.go:launchRecord":     {"text: whether the session has one, and the answer's member", 2},
	"adapters/hostfacts/teardown_inspect_linux.go:nothingToRelease": {"text: whether the session has one", 1},
	"adapters/hostfacts/teardown_inspect_linux.go:noView":           {"text: whether the session has one", 1},
	"adapters/hostfacts/teardown_inspect_linux.go:receiptIdentity":  {"text: compared with the receipt's, never opened", 2},
	"adapters/pyruntime/test.go:Tree":                               {"text: the answer's member, decoded straight into a model.GuestPath", 1},
	"adapters/sqlite/runlaunch.go:recordLaunch":                     {"host: compared, and only its name below STATE/launch/r is kept (childOf)", 3},
	"domain/autopsy/analyze.go:Analyze":                             {"text: the UI summary's frames, no folder", 1},
	"domain/autopsy/analyze.go:traceFromObj":                        {"text: a crash trace's stack frames", 1},
	"domain/autopsy/human.go:RenderHuman":                           {"text: the UI summary's frames", 3},
	"domain/autopsy/ips.go:parseIPS":                                {"text: a crash report's stack frames", 2},
	"service/verbs/input/tap_label.go:clearOfKeyboard":              {"text: the refusal's frames member", 1},
	"service/verbs/input/tap_label_reply.go:underBar":               {"text: the refusal's frames member", 1},
	"service/verbs/lifecycle/devices.go:deviceRow":                  {"text: printed in the row", 1},
	"service/verbs/lifecycle/down.go:rows":                          {"text: the row's launch prefix, matched against processes", 1},
	"service/verbs/lifecycle/down.go:allEnd":                        {"text: compared with the rows' prefixes", 1},
	"service/verbs/lifecycle/ps.go:table":                           {"text: matched against each process's recorded prefix", 1},
	"service/verbs/lifecycle/privatedevice.go:hideProcs":            {"text: matched against each process's recorded prefix", 2},
	"service/verbs/lifecycle/push.go:live":                          {"open: the store's live prefix, as text in ports.PushHomes.Live, is written below by path", 2},
	"service/verbs/lifecycle/stats.go:statsLines":                   {"text: a frame count", 1},
	"service/verbs/lifecycle/wait.go:probe":                         {"text: whether the session has frames yet", 2},
	"service/verbs/input/film.go:play":                              {"text: a step answer's frames list", 1},
	"codemode/run/broker_device_linux.go:filmImage":                 {"text: the sheet in a tap's answer and its picture's reason", 2},
	"codemode/run/broker_translate_linux.go:translateTap":           {"text: the tap option frames", 3},
	"service/verbs/observe/media_frame.go:stepAnswer":               {"text: the frame answer's frames list", 1},
	"codemode/takes/strip.go:recordFrames":                          {"text: frames.json's list of kept frame rows (a take's own folder, no guest folder)", 1},
	"codemode/run/broker_record_linux.go:recordCall":                {"text: d.record's frames option, the strip's frame count (the script's options, no folder)", 3},
}

// guestPathTally gathers what checkGuestPaths sees across the tree; verify checks it whole, so a rule can use what other
// files declare (a named text type in another file of the package).
type guestPathTally struct {
	unwraps map[string]int             // file:function -> UnsafeGuestPath calls outside the door
	mints   map[string]int             // file:function -> NewHostPath calls outside domain/model
	keys    map[string]int             // file:function -> guest record keys read as text (guestKeyTexts)
	funcs   map[string]bool            // file:function of every declared function
	texts   map[string]map[string]bool // package folder -> its named text types
	files   []guestPathFile
}

type guestPathFile struct {
	file    *ast.File
	imports map[string]string // local name -> import path
	source  string
	model   string // the local name of frostline/domain/model, or ""
}

func newGuestPathTally() *guestPathTally {
	return &guestPathTally{unwraps: map[string]int{}, mints: map[string]int{}, keys: map[string]int{}, funcs: map[string]bool{},
		texts: map[string]map[string]bool{}}
}

// verify checks the record fields and every pinned exception against the whole tree: an exception that no longer matches
// the code (other calls, or a function gone) fails.
func (g *guestPathTally) verify(t *testing.T, files *token.FileSet) {
	t.Helper()
	for i := range g.files {
		g.checkFields(t, files, &g.files[i])
	}
	for k, n := range ruling36Unwrap {
		if g.unwraps[k] != n {
			t.Errorf("%s unwraps %d guest paths, pinned at %d: update ruling36Unwrap", k, g.unwraps[k], n)
		}
	}
	for k, n := range g.mints {
		if hostPathMints[k] != n {
			t.Errorf("%s makes %d host paths, pinned at %d: a HostPath wraps a configured host root only (REVIEW-1605 B3)", k, n, hostPathMints[k])
		}
	}
	for k, n := range hostPathMints {
		if g.mints[k] != n {
			t.Errorf("%s makes %d host paths, pinned at %d: update hostPathMints", k, g.mints[k], n)
		}
	}
	for k, n := range g.keys {
		if guestKeyTexts[k].n != n {
			t.Errorf("%s reads a guest folder's record key as text %d times, pinned at %d: wrap it in model.NewGuestPath and "+
				"open it through adapters/guest, or pin it in guestKeyTexts with why", k, n, guestKeyTexts[k].n)
		}
	}
	for k, e := range guestKeyTexts {
		if g.keys[k] != e.n {
			t.Errorf("%s reads a guest folder's record key as text %d times, pinned at %d: update guestKeyTexts", k, g.keys[k], e.n)
		}
		if !strings.HasPrefix(e.why, "text: ") && !strings.HasPrefix(e.why, "host: ") && !strings.HasPrefix(e.why, "open: ") {
			t.Errorf("guestKeyTexts %s: the reason starts text:, host: or open:", k)
		}
	}
	for _, k := range ruling36Open {
		if !g.funcs[k] {
			t.Errorf("%s is pinned as ruling 36 open but no longer exists", k)
		}
	}
}

func (g *guestPathTally) checkFields(t *testing.T, files *token.FileSet, f *guestPathFile) {
	t.Helper()
	inModel := path.Dir(f.source) == "domain/model"
	pathType := func(e ast.Expr, names ...string) bool {
		if id, ok := e.(*ast.Ident); ok {
			return inModel && slices.Contains(names, id.Name)
		}
		sel, ok := e.(*ast.SelectorExpr)
		if !ok {
			return false
		}
		x, ok := sel.X.(*ast.Ident)
		return ok && f.model != "" && x.Name == f.model && slices.Contains(names, sel.Sel.Name)
	}
	texts := g.texts[path.Dir(f.source)]
	// a named type of another package counts as text when that package declares it over text (ctrl.SessionKey), and
	// json.RawMessage and json.Number are text
	qualified := func(local, name string) bool {
		switch p := f.imports[local]; {
		case p == "encoding/json":
			return name == "RawMessage" || name == "Number"
		case strings.HasPrefix(p, "frostline/"):
			return g.texts[strings.TrimPrefix(p, "frostline/")][name]
		}
		return false
	}
	record := hostRecordFile(f.source)
	ast.Inspect(f.file, func(n ast.Node) bool {
		st, ok := n.(*ast.StructType)
		if !ok {
			return true
		}
		for _, field := range st.Fields.List {
			if guestRootField(field) && isText(field.Type, texts, qualified) && !pathType(field.Type, "GuestPath") {
				t.Errorf("%s: a guest folder's path is a model.GuestPath (ruling 36)", files.Position(field.Pos()))
			}
			if record && pathishField(field) && !pathType(field.Type, "GuestPath", "HostPath") {
				if _, ok := hostRecordFields[f.source+":"+fieldName(field)]; !ok {
					t.Errorf("%s: a host record's folder field is a model.GuestPath or model.HostPath, or a host field "+
						"in hostRecordFields with its reason (REVIEW-1605)", files.Position(field.Pos()))
				}
			}
		}
		return true
	})
}

func checkGuestPaths(t *testing.T, files *token.FileSet, source string, f *ast.File, tally *guestPathTally) {
	t.Helper()
	if strings.HasSuffix(source, "_test.go") {
		return
	}
	model := ""
	imports := map[string]string{}
	for _, i := range f.Imports {
		p, err := strconv.Unquote(i.Path.Value)
		if err != nil {
			continue
		}
		local := path.Base(p)
		if i.Name != nil {
			local = i.Name.Name
		}
		imports[local] = p
		if p == "frostline/domain/model" {
			model = local
			if local == "." { // a dot import would make GuestPath and UnsafeGuestPath plain names the rules do not see
				t.Errorf("%s: frostline/domain/model is not dot-imported (ruling 36)", files.Position(i.Pos()))
			}
		}
	}
	tally.files = append(tally.files, guestPathFile{file: f, imports: imports, source: source, model: model})
	dir := path.Dir(source)
	if tally.texts[dir] == nil {
		tally.texts[dir] = map[string]bool{}
	}
	for name := range textTypes(f) {
		tally.texts[dir][name] = true
	}
	inModel, inDoor := dir == "domain/model", dir == "adapters/guest"
	for _, decl := range f.Decls {
		fn, isFunc := decl.(*ast.FuncDecl)
		if isFunc {
			tally.funcs[source+":"+fn.Name.Name] = true
			if n := guestKeyReads(fn); n > 0 {
				tally.keys[source+":"+fn.Name.Name] += n
			}
		}
		ast.Inspect(decl, func(n ast.Node) bool {
			sel, ok := n.(*ast.SelectorExpr)
			if !ok || inModel {
				return true
			}
			switch {
			case sel.Sel.Name == "UnsafeGuestPath" && !inDoor:
				if !isFunc {
					t.Errorf("%s: only adapters/guest opens a guest folder (ruling 36)", files.Position(sel.Pos()))
					return true
				}
				key := source + ":" + fn.Name.Name
				tally.unwraps[key]++
				if _, ok := ruling36Unwrap[key]; !ok {
					t.Errorf("%s: only adapters/guest opens a guest folder (ruling 36)", files.Position(sel.Pos()))
				}
			case sel.Sel.Name == "NewHostPath":
				if !isFunc {
					t.Errorf("%s: a HostPath is made only where a configured host root is (REVIEW-1605 B3)", files.Position(sel.Pos()))
					return true
				}
				tally.mints[source+":"+fn.Name.Name]++
			}
			return true
		})
	}
}

// guestKeyReads counts the guest folder record keys (guestRootFields' JSON names) a function reads as text: as a map
// index, as a call's argument (not an answer builder's: set, Set, With, append, Join), or in a key list, and not inside
// model.NewGuestPath.
func guestKeyReads(fn *ast.FuncDecl) int {
	reads := 0
	var stack []ast.Node
	ast.Inspect(fn, func(n ast.Node) bool {
		if n == nil {
			stack = stack[:len(stack)-1]
			return true
		}
		defer func() { stack = append(stack, n) }()
		lit, ok := n.(*ast.BasicLit)
		if !ok || lit.Kind != token.STRING || len(stack) == 0 {
			return true
		}
		if key, err := strconv.Unquote(lit.Value); err != nil || !guestRootFields[key] || strings.ToLower(key) != key {
			return true
		}
		for _, a := range stack {
			if c, ok := a.(*ast.CallExpr); ok {
				if sel, ok := c.Fun.(*ast.SelectorExpr); ok && sel.Sel.Name == "NewGuestPath" {
					return true
				}
			}
		}
		switch p := stack[len(stack)-1].(type) {
		case *ast.IndexExpr:
			if p.Index == lit {
				reads++
			}
		case *ast.CallExpr:
			name := ""
			switch fun := p.Fun.(type) {
			case *ast.Ident:
				name = fun.Name
			case *ast.SelectorExpr:
				name = fun.Sel.Name
			}
			if !slices.Contains([]string{"set", "Set", "With", "append", "Join"}, name) {
				reads++
			}
		case *ast.CompositeLit:
			reads++
		}
		return true
	})
	return reads
}

// hostRecordFile says whether a file declares a host record's types (sessions, status): their folder fields are typed.
func hostRecordFile(source string) bool {
	base := path.Base(source)
	return path.Dir(source) == "adapters/hostfacts" && (strings.Contains(base, "session") || strings.HasPrefix(base, "status")) ||
		source == "domain/status/status.go"
}

func fieldName(field *ast.Field) string {
	if len(field.Names) > 0 {
		return field.Names[0].Name
	}
	return ""
}

// pathishField says whether a field's Go name or JSON name ends like a folder's.
func pathishField(field *ast.Field) bool {
	names := []string{}
	for _, n := range field.Names {
		names = append(names, strings.ToLower(n.Name))
	}
	if field.Tag != nil {
		if tag, err := strconv.Unquote(field.Tag.Value); err == nil {
			name, _, _ := strings.Cut(reflect.StructTag(tag).Get("json"), ",")
			names = append(names, strings.ReplaceAll(strings.ToLower(name), "_", ""))
		}
	}
	for _, n := range names {
		for _, end := range pathish {
			if strings.HasSuffix(n, end) {
				return true
			}
		}
	}
	return false
}

// textTypes are the file's own named types over text (type P string, type B []byte): a path can hide in one.
func textTypes(f *ast.File) map[string]bool {
	out := map[string]bool{}
	for _, decl := range f.Decls {
		g, ok := decl.(*ast.GenDecl)
		if !ok || g.Tok != token.TYPE {
			continue
		}
		for _, spec := range g.Specs {
			if ts, ok := spec.(*ast.TypeSpec); ok && isText(ts.Type, nil, nil) {
				out[ts.Name.Name] = true
			}
		}
	}
	return out
}

// isText says whether a field holds text a path could be in: string, []byte, json.RawMessage, any, a pointer to one,
// or a named text type of the same package. A guest-root name on a count or a flag is not a path.
func isText(e ast.Expr, named map[string]bool, qualified func(local, name string) bool) bool {
	if star, ok := e.(*ast.StarExpr); ok {
		e = star.X
	}
	switch e := e.(type) {
	case *ast.Ident:
		return e.Name == "string" || e.Name == "any" || named[e.Name]
	case *ast.InterfaceType:
		return e.Methods == nil || len(e.Methods.List) == 0 // interface{}: any text fits
	case *ast.ArrayType: // []byte, and []string (a path in a list)
		id, ok := e.Elt.(*ast.Ident)
		return e.Len == nil && ok && (id.Name == "byte" || id.Name == "uint8" || id.Name == "string")
	case *ast.SelectorExpr:
		x, ok := e.X.(*ast.Ident)
		return ok && (x.Name == "json" && e.Sel.Name == "RawMessage" || qualified != nil && qualified(x.Name, e.Sel.Name))
	}
	return false
}

func guestRootField(field *ast.Field) bool {
	for _, n := range field.Names {
		if guestRootFields[n.Name] {
			return true
		}
	}
	if field.Tag == nil {
		return false
	}
	tag, err := strconv.Unquote(field.Tag.Value)
	if err != nil {
		return false
	}
	name, _, _ := strings.Cut(reflect.StructTag(tag).Get("json"), ",")
	return guestRootFields[name]
}

// Every raw-read allowlist entry names the host-owned thing it reads, or is one of the open ruling 36 exceptions.
func TestGuestReadAllowlistNamesItsHostRoot(t *testing.T) {
	files := token.NewFileSet()
	f, err := parser.ParseFile(files, "guest_reads_test.go", nil, parser.ParseComments)
	if err != nil {
		t.Fatal(err)
	}
	comments := map[int]string{}
	for _, g := range f.Comments {
		for _, c := range g.List {
			comments[files.Position(c.Pos()).Line] = strings.TrimSpace(strings.TrimPrefix(c.Text, "//"))
		}
	}
	var open []string
	entries := 0
	for _, decl := range f.Decls {
		fn, ok := decl.(*ast.FuncDecl)
		if !ok || fn.Name.Name != "hostReadHelper" && fn.Name.Name != "commandReadHelper" {
			continue
		}
		ast.Inspect(fn, func(n ast.Node) bool {
			cc, ok := n.(*ast.CaseClause)
			if !ok {
				return true
			}
			for _, e := range cc.List {
				lit, ok := e.(*ast.BasicLit)
				if !ok {
					continue
				}
				entries++
				entry, _ := strconv.Unquote(lit.Value)
				switch c := comments[files.Position(lit.Pos()).Line]; {
				case strings.HasPrefix(c, "host: ") && len(c) > len("host: "):
				case strings.HasPrefix(c, "ruling 36 open: "):
					open = append(open, entry)
				default:
					t.Errorf("%s: %s names no host-owned root (// host: what it reads)", files.Position(lit.Pos()), entry)
				}
			}
			return false
		})
	}
	if entries == 0 {
		t.Fatal("found no allowlist entries")
	}
	if slices.Sort(open); !slices.Equal(open, ruling36Open) {
		t.Errorf("open ruling 36 exceptions changed: %v (root approves each)", open)
	}
}
