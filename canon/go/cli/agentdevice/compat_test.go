package agentdevice

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// checkEnv makes this test binary a checker for valtools/agentdevice/compat.sh: "transcript FILE", "package FILE"
// (package.json) or "fixtures DIR". It prints each problem and exits 1 when there is one.
const checkEnv = "FROSTLINE_AGENTDEVICE_CHECK"

func checkMain(mode, path string) int {
	var problems []string
	switch mode {
	case "transcript":
		text, err := os.ReadFile(path) // #nosec G304 -- a transcript the compat run wrote
		if err != nil {
			problems = []string{err.Error()}
		} else {
			problems = checkTranscript(string(text))
		}
	case "package":
		problems = checkPackage(path)
	case "fixtures":
		problems = checkFixtures(path)
	default:
		problems = []string{"unknown check " + mode}
	}
	for _, p := range problems {
		fmt.Fprintln(os.Stderr, "compat:", p)
	}
	if len(problems) > 0 {
		return 1
	}
	return 0
}

// secretShaped is a string with the length of a secret: 64 hex digits, or 43 base64url characters (256 bits).
var secretShaped = regexp.MustCompile(`(^|[^0-9A-Za-z_-])([0-9a-f]{64}|[A-Za-z0-9_-]{43})($|[^0-9A-Za-z_-])`)

// compatSecureText is what client.sh types into the secure field; it must appear nowhere in the transcript.
const compatSecureText = "Tr0ub4dor-and-3-horses"

type step struct {
	body string
	rc   int
}

func transcriptSteps(text string) map[string]step {
	steps := map[string]step{}
	for _, chunk := range strings.Split(text, "=== ")[1:] {
		head, rest, _ := strings.Cut(chunk, "\n")
		i := strings.LastIndex(rest, "--- rc=")
		if i < 0 {
			steps[strings.TrimSpace(head)] = step{rc: -1}
			continue
		}
		rc, err := strconv.Atoi(strings.Fields(rest[i+len("--- rc="):] + " ")[0])
		if err != nil {
			rc = -1
		}
		steps[strings.TrimSpace(head)] = step{body: rest[:i], rc: rc}
	}
	return steps
}

func checkTranscript(text string) []string {
	steps := transcriptSteps(text)
	var problems []string
	ok := func(cmd string) map[string]any {
		s, found := steps[cmd]
		if !found || s.rc != 0 {
			problems = append(problems, fmt.Sprintf("%s: rc %d", cmd, s.rc))
			return nil
		}
		var out struct {
			Data map[string]any `json:"data"`
		}
		if i := strings.Index(s.body, "{"); i >= 0 {
			_ = json.Unmarshal([]byte(s.body[i:]), &out)
		}
		return out.Data
	}
	refused := func(cmd, code string) {
		if s := steps[cmd]; s.rc == 0 || !strings.Contains(s.body, code) {
			problems = append(problems, cmd+": not refused with "+code)
		}
	}
	field := func(data map[string]any, path ...string) any {
		var v any = data
		for _, key := range path {
			m, _ := v.(map[string]any)
			v = m[key]
		}
		return v
	}
	devices, _ := ok("devices --json")["devices"].([]any)
	var first map[string]any
	if len(devices) == 1 {
		first, _ = devices[0].(map[string]any)
	}
	if field(first, "id") != "d1" {
		problems = append(problems, "devices: not d1")
	}
	if field(ok("open Hello --platform ios --json"), "appBundleId") != "com.example.hello" {
		problems = append(problems, "open: wrong bundle id")
	}
	var refs []string
	nodes, _ := ok("snapshot -i --json")["nodes"].([]any)
	for _, n := range nodes {
		node, _ := n.(map[string]any)
		ref, _ := node["ref"].(string)
		refs = append(refs, ref)
	}
	if strings.Join(refs, ",") != "e2,e3,e4" {
		problems = append(problems, "snapshot -i: refs "+strings.Join(refs, ","))
	}
	if field(ok("press @e2 --settle --json"), "settle", "diff", "summary", "additions") != float64(2) {
		problems = append(problems, "press --settle: wrong diff")
	}
	if !strings.Contains(steps["snapshot -i"].body, `@e2 [button] "Back"`) {
		problems = append(problems, "snapshot (text): no Back button")
	}
	for _, cmd := range []string{"fill @e2 a@b.c --json", "type hi --json", "scroll down --json", "back --settle --json",
		"screenshot /tmp/shot.png --json", "close --json", "rc snapshot -i --json", "rc close --json"} {
		ok(cmd)
	}
	if !strings.Contains(fmt.Sprint(ok("fill @e4 SECURE --json")["message"]), "Filled 22 characters") {
		problems = append(problems, "fill of the secure field: not filled")
	}
	if strings.Contains(text, compatSecureText) {
		problems = append(problems, "the transcript holds the secure field's text")
	}
	if field(ok("rc open Hello --platform ios --json"), "appBundleId") != "com.example.hello" {
		problems = append(problems, "open through --remote-config: wrong bundle id")
	}
	pinned := 0
	for cmd := range steps {
		if regexp.MustCompile(`^press @e2[~-]s[0-9]+ --json$`).MatchString(cmd) && cmd != "press @e2-s1 --json" {
			pinned++
			ok(cmd)
		}
	}
	if pinned != 2 {
		problems = append(problems, fmt.Sprintf("pinned refs: %d presses, want both spellings", pinned))
	}
	if !strings.Contains(text, "=== screenshot file present") {
		problems = append(problems, "screenshot: the client saved no file")
	}
	refused("press @e2-s1 --json", "ref_frame_expired")
	refused("longpress @e1 --json", "UNSUPPORTED_OPERATION")
	refused("open ./Foo.app --json", "INVALID_ARGS")
	if secretShaped.MatchString(text) {
		problems = append(problems, "the transcript holds a secret-shaped string")
	}
	return problems
}

// checkPackage refuses a package.json with dependencies or install scripts.
func checkPackage(path string) []string {
	data, err := os.ReadFile(path) // #nosec G304 -- the unpacked package's manifest
	if err != nil {
		return []string{err.Error()}
	}
	var m struct {
		Dependencies         map[string]any `json:"dependencies"`
		OptionalDependencies map[string]any `json:"optionalDependencies"`
		Scripts              map[string]any `json:"scripts"`
	}
	if err := json.Unmarshal(data, &m); err != nil {
		return []string{"package.json: " + err.Error()}
	}
	var problems []string
	if len(m.Dependencies) > 0 || len(m.OptionalDependencies) > 0 {
		problems = append(problems, "package.json has dependencies")
	}
	for _, script := range []string{"preinstall", "install", "postinstall"} {
		if _, found := m.Scripts[script]; found {
			problems = append(problems, "package.json has a "+script+" script")
		}
	}
	return problems
}

// checkFixtures refuses any file under dir that holds a secret-shaped string.
func checkFixtures(dir string) []string {
	var problems []string
	_ = filepath.WalkDir(dir, func(path string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		data, err := os.ReadFile(path) // #nosec G304 -- the valtool's own files
		if err == nil && secretShaped.Match(data) {
			problems = append(problems, path+": holds a secret-shaped string")
		}
		return nil
	})
	return problems
}

func TestSecretShapedFindsSecrets(t *testing.T) {
	for _, s := range []string{randomHex(32), "token=" + randomHex(32) + "\n", "abcdefghijABCDEFGHIJabcdefghij0123456789_-x"} {
		if !secretShaped.MatchString(s) {
			t.Fatalf("missed %q", s)
		}
	}
	for _, s := range []string{testSecret, randomHex(16), "mxhhxwl3-0e90471b", randomHex(33)} {
		if secretShaped.MatchString(s) {
			t.Fatalf("flagged %q", s)
		}
	}
}

func TestCompatFolderHoldsNoSecret(t *testing.T) {
	if problems := checkFixtures("../../../valtools/agentdevice"); len(problems) > 0 {
		t.Fatal(problems)
	}
}
