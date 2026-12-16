package runverbs

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
)

// The Python broker's unit tests of these helpers, case for case: test_wait_condition_reading, test_typed_code_mode
// (serve_pinned), test_run_generic_verbs, test_input_expect, test_removed_spellings, test_piped_paths,
// test_goru_broker_containment and test_output_sessions.

func recOf(t *testing.T, text string) runjson.Object {
	t.Helper()
	rec, ok := runjson.DecodeObject([]byte(text))
	if !ok {
		t.Fatalf("not an object: %s", text)
	}
	return rec
}

func tokens(t *testing.T) (pinned, pinnedAdmin, member, admin runjson.Object) {
	t.Helper()
	return recOf(t, `{"scopes": ["drive"], "devices": ["d2"]}`), recOf(t, `{"scopes": ["admin"], "devices": ["d2"]}`),
		recOf(t, `{"scopes": ["drive"], "devices": []}`), recOf(t, `{"scopes": ["admin"], "devices": []}`)
}

func TestNoSpellingTheCoreRunsAsARuledConditionIsAdmitted(t *testing.T) {
	pinned, pinnedAdmin, member, _ := tokens(t)
	data, err := os.ReadFile("../../domain/waitcond/testdata/spellings.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Words []string `json:"words"`
		Core  []string `json:"core"`
	}
	if err := json.Unmarshal(data, &rows); err != nil {
		t.Fatal(err)
	}
	ruled := 0
	for _, row := range rows {
		if row.Core[0] != "run-done" && row.Core[0] != "file" {
			continue
		}
		ruled++
		for _, argv := range [][]string{append([]string{"wait", "--for"}, row.Words...), {"wait", "--for=" + strings.Join(row.Words, " ")}} {
			for _, rec := range []runjson.Object{pinned, pinnedAdmin} {
				if _, refused := PinnedRefusal(rec, argv); !refused {
					t.Errorf("%q admitted to %v", argv, rec)
				}
			}
			if _, refused := PinnedRefusal(member, argv); row.Core[0] == "file" && !refused {
				t.Errorf("%q admitted to a member", argv)
			}
		}
	}
	if ruled < 20 {
		t.Fatalf("only %d ruled spellings", ruled)
	}
}

func TestAPinnedRuleJudgesTheWordsADoorWrites(t *testing.T) {
	pinned, pinnedAdmin, member, admin := tokens(t)
	why := func(rec runjson.Object, argv []string) *string {
		text, refused := PinnedRefusal(rec, argv)
		if !refused {
			return nil
		}
		return &text
	}
	contains := func(rec runjson.Object, argv []string, part string) {
		t.Helper()
		if got := why(rec, argv); got == nil || !strings.Contains(*got, part) {
			t.Errorf("%q to %v: %v, want it to say %q", argv, rec, got, part)
		}
	}
	none := func(rec runjson.Object, argv []string) {
		t.Helper()
		if got := why(rec, argv); got != nil {
			t.Errorf("%q to %v refused: %s", argv, rec, *got)
		}
	}
	for _, argv := range [][]string{
		{"wait", "--for", "run-done", "r1"},
		{"wait", "--for", "job", "r1"},
		{"wait", "--for", "run:r1"},
		{"wait", "--for=run-done"},
		{"wait", "--for=ready"},                          // no door writes --for=VALUE: refused whatever the value
		{"wait", "--for", "ready", "--for", "job", "r1"}, // every occurrence, not the last only
		{"wait", "--for", "run-done r1"},
		{"wait", "--for"},
		{"wait", "--for=job:r1", "ready"}, // the core runs run-done r1: the next word is no value of --for=
	} {
		contains(pinned, argv, "pinned to a device")
		contains(pinnedAdmin, argv, "pinned to a device")
		none(admin, argv)
	}
	for _, argv := range [][]string{
		{"wait", "--for", "file", "/x"},
		{"wait", "--for", "file:/x"},
		{"wait", "--for=file"},
		{"wait", "--for=file:/x", "ready"}, // the core waits on file /x, label ready
	} {
		contains(pinned, argv, "")
		contains(member, argv, "")
		none(admin, argv)
	}
	for _, argv := range [][]string{ // after `--`: a ruled option or its abbreviation, whatever the value
		{"wait", "--", "--for", "job"},
		{"wait", "--", "-x", "--for", "run-done", "r1"},
		{"wait", "--", "-x", "--fo=file:/x"},
		{"wait", "--for", "ready", "--", "-x", "--f", "ready"},
	} {
		for _, rec := range []runjson.Object{pinned, pinnedAdmin, member} {
			contains(rec, argv, "after --")
		}
		none(admin, argv)
	}
	for _, argv := range [][]string{{"wait", "--for", "ready"}, {"wait", "Done", "--timeout", "5"}, {"wait", "--for", "ready", "--", "-x"}} {
		for _, rec := range []runjson.Object{pinned, pinnedAdmin, member, admin} {
			none(rec, argv)
		}
	}
	for _, rec := range []runjson.Object{pinned, member} {
		contains(rec, []string{"wait", "--fo", "job", "r1"}, "in full")
	}
	// quiet reads no run or file, and every token may wait for it
	for _, rec := range []runjson.Object{pinned, pinnedAdmin, member, admin} {
		none(rec, []string{"wait", "--for", "quiet", "--hold", "3"})
	}
	// a member's token is not pinned: it is not told so, and an attached value is shown once
	if got := why(member, []string{"wait", "--for", "file", "/x"}); got == nil || *got != "wait --for file: only an administrator's token can use it" {
		t.Errorf("a member's reason: %v", got)
	}
	got := why(member, []string{"wait", "--for=file:/x"})
	if got == nil || strings.Contains(*got, "pinned") || strings.Count(*got, "--for") != 2 {
		t.Errorf("a member's reason for an attached value: %v", got)
	}
	contains(pinned, []string{"wait", "--for", "file", "/x"}, "pinned to a device")
	// a value rule judges only the words named for it
	if _, refused := pinnedRefusal(pinned, []string{"wait", "--for", "ready"}, map[[2]string][]string{}); !refused {
		t.Error("a word no rule names was admitted")
	}
	if _, refused := pinnedRefusal(pinned, []string{"wait", "Done"}, map[[2]string][]string{}); refused {
		t.Error("a label was refused")
	}
}

func TestServesPinnedRulesHoldOnTheCommandLine(t *testing.T) {
	_, _, member, admin := tokens(t)
	type pinCase struct {
		argv       []string
		pinnedOnly bool
	}
	var cases []pinCase
	type ruledFlag struct {
		flag  string
		words []string
	}
	var ruled []ruledFlag
	words := pinnedValueWords()
	for verb, op := range table().Pinned {
		rule, w := op.Rule, strings.Fields(verb)
		with := func(more ...string) []string { return slices.Concat(w, more) }
		for _, flag := range rule.Flags {
			cases = append(cases, pinCase{with(flag), true})
			ruled = append(ruled, ruledFlag{flag, w})
		}
		for flag, starts := range rule.Values {
			_, alsoUnprivileged := rule.Unprivileged[flag]
			for _, start := range starts {
				cases = append(cases, pinCase{with(flag + "=" + start + ":x"), !alsoUnprivileged}, pinCase{with(flag, start, "x"), true})
			}
			ruled = append(ruled, ruledFlag{flag, w})
		}
		for flag, starts := range rule.Unprivileged {
			for _, start := range starts {
				cases = append(cases, pinCase{with(flag + "=" + start + ":x"), false})
			}
		}
		for flag := range rule.Values {
			if _, ok := words[[2]string{verb, flag}]; !ok {
				t.Errorf("%s %s: a value rule with no words", verb, flag)
			}
		}
		for flag := range rule.Unprivileged {
			if _, ok := words[[2]string{verb, flag}]; !ok {
				t.Errorf("%s %s: a value rule with no words", verb, flag)
			}
		}
	}
	if len(cases) <= 8 {
		t.Fatalf("only %d cases", len(cases))
	}
	for _, c := range cases {
		for _, scopes := range []string{`["drive"]`, `["admin"]`, `["admin", "drive"]`} {
			if _, refused := PinnedRefusal(recOf(t, `{"scopes": `+scopes+`, "devices": ["d2"]}`), c.argv); !refused {
				t.Errorf("%q admitted to a %s token pinned to a device", c.argv, scopes)
			}
		}
		if why, refused := PinnedRefusal(admin, c.argv); refused {
			t.Errorf("%q refused to the unpinned admin: %s", c.argv, why)
		}
		if _, refused := PinnedRefusal(member, c.argv); refused == c.pinnedOnly {
			t.Errorf("%q to a member: refused %v", c.argv, refused)
		}
	}
	// SEC-pinned F2: an abbreviation of a ruled flag is refused to every token; a flag spelled in full that the rule does not name passes
	if !slices.ContainsFunc(ruled, func(r ruledFlag) bool { return slices.Equal(r.words, []string{"up"}) && r.flag == "--from" }) {
		t.Error("up --from is not ruled")
	}
	pinned, _, _, _ := tokens(t)
	for _, r := range ruled {
		for _, short := range []string{r.flag[:len(r.flag)-1], r.flag[:len(r.flag)-1] + "=x"} {
			for _, rec := range []runjson.Object{member, admin, pinned} {
				if why, _ := PinnedRefusal(rec, slices.Concat(r.words, []string{short})); !strings.Contains(why, "in full") {
					t.Errorf("%v %s: %q", r.words, short, why)
				}
			}
		}
	}
	for _, rec := range []runjson.Object{member, admin} {
		if why, refused := PinnedRefusal(rec, []string{"up", "--label=x", "--minutes=5", "demo"}); refused {
			t.Errorf("up with unruled flags refused: %s", why)
		}
	}
}

func TestFrameIsAdmittedAlikeByServeAndCodeMode(t *testing.T) {
	data, err := os.ReadFile(verbsJSON)
	if err != nil {
		t.Fatal(err)
	}
	var manifest struct {
		Operations map[string]struct {
			Guard struct {
				ServeScope any `json:"serve_scope"`
			} `json:"guard"`
			Routes map[string]map[string]any `json:"routes"`
		} `json:"operations"`
	}
	if err := json.Unmarshal(data, &manifest); err != nil {
		t.Fatal(err)
	}
	route := manifest.Operations["frame"].Routes["frame"]
	if _, scoped := route["scope"]; scoped {
		t.Fatal("frame's route names its own scope")
	}
	frame, ok := RouteNamed("frame")
	if !ok {
		t.Fatal("no frame route")
	}
	for _, action := range frame.Choices[0] { // serve keys an action that differs by its full path
		served := manifest.Operations["frame "+action].Guard.ServeScope
		if !bytes.Equal(runjson.Encode(frame.Raw["scope"]), runjson.Encode(served)) {
			t.Errorf("frame %s: %v, serve %v", action, frame.Raw["scope"], served)
		}
	}
	_, _, drive, admin := tokens(t)
	var refused *runpolicy.Refused
	if _, err := CheckedRoute("frame", drive, nil); !errors.As(err, &refused) {
		t.Errorf("frame admitted to a drive token: %v", err)
	}
	if route, err := CheckedRoute("frame", admin, nil); err != nil || route == nil {
		t.Errorf("frame refused to the admin: %v", err)
	}
	d3 := "d3"
	if _, _, err := Translate("status", runjson.Object{}, Area{Root: t.TempDir()}, recOf(t, `{"scopes": ["drive"], "devices": ["d2"]}`), &d3); !errors.As(err, &refused) {
		t.Errorf("status on another device: %v", err)
	}
}

func TestCodeModeDragIsGestureDragWithTheOldHold(t *testing.T) {
	drag := `{"kind": "drag", "fromPoint": {"x": 1, "y": 2}, "to": {"x": 3, "y": 4}`
	for _, c := range []struct{ args, want string }{
		{drag + `}`, `{"flags":{"hold-ms":1000},"pos":[1,2,3,4]}`},
		{drag + `, "holdMs": 200}`, `{"flags":{"hold-ms":200},"pos":[1,2,3,4]}`},
	} {
		route, options, err := GestureArgs(recOf(t, c.args))
		if err != nil || route != "gesture-drag" || string(runjson.Encode(options)) != c.want {
			t.Errorf("gesture_args(%s) = %s %s %v", c.args, route, runjson.Encode(options), err)
		}
	}
	// test_input_expect: a typed gesture's expect becomes the route's options
	expect := recOf(t, drag+`, "expect": {"visible": "X"}}`)
	gesture, _ := Method("gesture")
	shape, _ := gesture.Get("args")
	if prop, bad := Mismatch(expect, shape); bad {
		t.Fatalf("a drag with expect does not fit: %q", prop)
	}
	key, _ := Method("key")
	keyShape, _ := key.Get("args")
	if prop, bad := Mismatch(recOf(t, `{"name": "return", "expect": {"visible": "Results"}}`), keyShape); bad {
		t.Fatalf("a key with expect does not fit: %q", prop)
	}
	route, options, err := GestureArgs(expect)
	if err != nil {
		t.Fatal(err)
	}
	norm, err := Normalized(route, options, true)
	if err != nil {
		t.Fatal(err)
	}
	d := "d"
	_, argv, err := Translate(route, norm, Area{Root: "."}, nil, &d)
	if want := []string{"gesture", "drag", "1", "2", "3", "4", "--expect-visible=X", "--hold-ms=1000"}; err != nil || !slices.Equal(argv, want) {
		t.Errorf("translate = %q %v, want %q", argv, err, want)
	}
}

// pathArea is test_piped_paths' area: a link to a secrets folder at its top and in every folder of out/.
func pathArea(t *testing.T) string {
	t.Helper()
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	root, secrets := filepath.Join(base, "area"), filepath.Join(base, "secrets")
	for _, folder := range []string{secrets, filepath.Join(root, "out", ".artifacts-workspace")} {
		if err := os.MkdirAll(folder, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(secrets, "secret"), []byte("key"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, at := range []string{filepath.Join(root, "link"), filepath.Join(root, "out", ".artifacts-workspace", "link")} {
		if err := os.Symlink(secrets, at); err != nil {
			t.Fatal(err)
		}
	}
	return root
}

func TestEveryPathKindOfEveryRouteStaysInTheArea(t *testing.T) {
	root := pathArea(t)
	pathKinds := []string{"PI", "PO", "PO-", "A", "APP"}
	type slot struct{ name, kind string }
	var slots []slot
	for _, name := range RouteNames() {
		route, ok := RouteNamed(name)
		if !ok {
			t.Fatalf("RouteNames lists %s, RouteNamed has no route", name)
		}
		kinds := slices.Clone(route.Pos)
		for _, kind := range route.Flags {
			kinds = append(kinds, kind)
		}
		for _, kind := range route.AdminFlags {
			kinds = append(kinds, kind)
		}
		seen := map[string]bool{}
		for _, kind := range kinds {
			if k := strings.TrimSuffix(kind, "+"); slices.Contains(pathKinds, k) && !seen[k] {
				seen[k] = true
				slots = append(slots, slot{name, k})
			}
		}
		if slices.Contains(kinds, "COND") {
			slots = append(slots, slot{name, "PI"}) // wait --for file PATH
		}
	}
	for _, want := range []slot{{"state-push", "PI"}, {"test-flow", "PI"}} {
		if !slices.Contains(slots, want) {
			t.Errorf("%v is not checked", want)
		}
	}
	outside := []string{"/etc/passwd", "/home/alice/.ssh/id_ed25519", "~/.ssh/id_ed25519", "../../.ssh/id_ed25519", "out/../../x",
		"link/secret", "out/link/secret"}
	for _, s := range slots {
		for _, value := range outside {
			got, err := ValueFor(s.kind, CallerPath(s.kind, value), Area{Root: root})
			var valueErr *ValueError
			if errors.As(err, &valueErr) {
				continue
			}
			if err != nil {
				t.Fatalf("%v %s: %v", s, value, err)
			}
			if (s.kind == "A" || s.kind == "APP") && runpolicy.IsAppName(got) {
				// an app's name, not a path: it cannot be absolute or climb
				if filepath.IsAbs(got) || slices.Contains(pathParts(got), "..") || strings.HasPrefix(got, "~") {
					t.Errorf("%v %s: %s", s, value, got)
				}
				continue
			}
			resolved, err := resolvePath(got)
			if err != nil || !relativeTo(resolved, root) || resolved != got {
				t.Errorf("%v %s: %s left the area (%s %v)", s, value, got, resolved, err)
			}
		}
	}
	d1 := "d1"
	_, argv, err := Translate("state-push", runjson.Object{"pos": []any{"Demo", "/home/alice/.ssh/id_ed25519"}}, Area{Root: root}, nil, &d1)
	if err != nil || !relativeTo(argv[len(argv)-1], root) {
		t.Errorf("push file: %q %v", argv, err)
	}
}

func TestAbsolutePathsNameAFileInTheArea(t *testing.T) {
	root := pathArea(t)
	if got := CallerPath("PI", "/home/sam/.ssh/id_ed25519"); got != "out/id_ed25519" {
		t.Errorf("caller_path = %v", got)
	}
	if got, err := ArtifactPath(Area{Root: root}, "out/id_ed25519", false); err != nil || !strings.HasPrefix(got, root+"/") {
		t.Errorf("artifact_path = %s %v", got, err)
	}
}

// The session is the run's own, handed in: the process environment, which in `frostline mcp` is the server's and
// names some other session or none, never chooses the folder.
func TestEachSessionHasItsOwnOut(t *testing.T) {
	t.Setenv("FROSTLINE_SESSION", "intruder")
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	area := filepath.Join(root, "out", ".code")
	for _, c := range []struct{ session, want string }{{"sessa", "sessa"}, {"sessb", "sessb"}, {"", "_none"}, {"-bad", "_none"}, {"a/b", "_none"}, {strings.Repeat("a", 15), "_none"}} {
		mine, claimErr := Workspace(Area{Root: root, Session: c.session})
		if claimErr != nil || mine != filepath.Join(area, c.want) || !isFile(filepath.Join(mine, ".session")) {
			t.Errorf("workspace for %q = %s %v", c.session, mine, claimErr)
		}
	}
	// REVIEW-2008b L6: a folder this code did not make for the session moves to _legacy, where a person still finds it
	if mkErr := os.MkdirAll(filepath.Join(area, "legacy0", "cap8b"), 0o700); mkErr != nil {
		t.Fatal(mkErr)
	}
	if writeErr := os.WriteFile(filepath.Join(area, "legacy0", "cap8b", "tree-stop.json"), []byte("sessb"), 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
	mine, err := Workspace(Area{Root: root, Session: "legacy0"})
	if err != nil {
		t.Fatal(err)
	}
	if entries, _ := os.ReadDir(mine); len(entries) != 1 || entries[0].Name() != ".session" {
		t.Errorf("the session's own out/ is not new: %v", entries)
	}
	moved, _ := filepath.Glob(filepath.Join(area, "_legacy", "legacy0.*", "cap8b", "tree-stop.json"))
	if len(moved) != 1 {
		t.Fatalf("moved: %v", moved)
	}
	if again, err := Workspace(Area{Root: root, Session: "legacy0"}); err != nil || again != mine {
		t.Errorf("a second claim: %s %v", again, err)
	}
	if moved, _ = filepath.Glob(filepath.Join(area, "_legacy", "legacy0.*")); len(moved) != 1 {
		t.Errorf("the session's own area moved: %v", moved)
	}
}

// test_codemode_ergonomics: every documented method's signature is the declaration a refusal shows.
func TestSignaturesAreTheCallDeclarations(t *testing.T) {
	entries, err := Entries(nil)
	if err != nil || len(entries) == 0 {
		t.Fatalf("entries: %d %v", len(entries), err)
	}
	for _, entry := range entries {
		got, ok := CallDeclaration(strings.TrimPrefix(entry.Path, "d."))
		if !ok || got != entry.Signature {
			t.Errorf("%s: %q, want %q", entry.Path, got, entry.Signature)
		}
	}
}
