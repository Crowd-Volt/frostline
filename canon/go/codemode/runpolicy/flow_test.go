package runpolicy

import (
	"fmt"
	"runtime"
	"strings"
	"testing"
	"time"
)

// The verdicts a flow may get: the command a refusal names, unreadable, or admitted.
const (
	admitted   = ""
	unreadable = "unreadable"
	runFlow    = "runFlow"
	retry      = "retry"
)

func verdict(text string) string {
	why, refused := PipedFlowRefusal(text)
	switch {
	case !refused:
		return admitted
	case why == "the flow is not readable YAML":
		return unreadable
	}
	command, _, _ := strings.Cut(why, " ")
	if want := command + " cannot open a file through a remote `frostline mcp`: only this check's text is on the box. Use " +
		command + ": {commands: [...]}"; why != want {
		return "unexpected text: " + why
	}
	return command
}

// test_piped_paths.FlowReferences.test_a_file_reference_is_refused_wherever_it_hides
func TestFlowFileReferenceIsRefusedWhereverItHides(t *testing.T) {
	head := "appId: a.b\n---\n"
	for _, flow := range []string{
		head + "- runFlow: /home/alice/x.yaml\n",
		head + "- runFlow:\n    file: ../x.yaml\n",
		head + "- retry:\n    file: ${PATH}\n",
		head + "- addMedia: [/home/alice/x.png]\n",
		head + "- runFlow: {commands: [{addMedia: {files: [x.png]}}]}\n",
		head + "- runScript: /home/alice/x.js\n",
		head + "- assertScreenshot: /home/alice/x.png\n",
		head + "- runFlow: {commands: [{runFlow: x.yaml}]}\n",
		"appId: a.b\nonFlowStart:\n  - runFlow: x.yaml\n---\n- back\n",
		head + "- \"run\\u0046low\": x.yaml\n",
		head + "- runFlow: !!pairs [file: /home/alice/x.yaml]\n",
		head + "- runFlow: [[file, /home/alice/x.yaml]]\n",
		head + "- runFlow: {<<: {file: x.yaml}}\n",
		head + "- &a {runFlow: {commands: [*a]}}\n- runFlow: {file: x.yaml}\n",
		"- runFlow: [unclosed\n",
		// test_goru_broker_containment
		"appId: a\n---\n- runFlow: {file: /home/sam/x.yaml}\n",
		"appId: a\n---\n- retry: {file: x.yaml}\n",
		"x: &a {runFlow: {file: y}}\ny: *a\n",
	} {
		if _, refused := PipedFlowRefusal(flow); !refused {
			t.Errorf("admitted %q", flow)
		}
	}
}

// test_piped_paths.FlowReferences.test_inline_commands_stay, and test_goru_broker_containment's inline flow
func TestFlowInlineCommandsStay(t *testing.T) {
	for _, flow := range []string{
		"appId: a.b\n---\n- tapOn: file\n- runFlow:\n    when: {visible: x}\n    commands:\n      - back\n" +
			"- retry: {maxRetries: 1, commands: [back]}\n- takeScreenshot: shot\n",
		"appId: a.b\n---\n- &a {runFlow: {commands: [*a]}}\n",
		"appId: a\n---\n- runFlow: {commands: [{tapOn: OK}]}\n",
	} {
		if why, refused := PipedFlowRefusal(flow); refused {
			t.Errorf("refused %q: %s", flow, why)
		}
	}
}

// Each verdict is the one Python's piped_flow_refusal gives under PyYAML 6.0.1 (Python 3.12): the command the refusal names, the
// flow unreadable, or admitted. Anchors, merge keys, tags, timestamps, duplicate and unhashable keys, documents, syntax errors.
func TestFlowVerdictsMatchPyYAML(t *testing.T) {
	for _, tc := range []struct{ text, want string }{
		{"appId: a.b\n---\n- runFlow: /home/alice/x.yaml\n", runFlow},
		{"appId: a.b\n---\n- runFlow:\n    file: ../x.yaml\n", runFlow},
		{"appId: a.b\n---\n- retry:\n    file: ${PATH}\n", retry},
		{"appId: a.b\n---\n- runFlow: {commands: [{runFlow: x.yaml}]}\n", runFlow},
		{"appId: a.b\nonFlowStart:\n  - runFlow: x.yaml\n---\n- back\n", runFlow},
		{"appId: a.b\n---\n- \"run\\u0046low\": x.yaml\n", runFlow},
		{"appId: a.b\n---\n- runFlow: !!pairs [file: /home/alice/x.yaml]\n", runFlow},
		{"appId: a.b\n---\n- runFlow: [[file, /home/alice/x.yaml]]\n", runFlow},
		{"appId: a.b\n---\n- runFlow: {<<: {file: x.yaml}}\n", runFlow},
		{"appId: a.b\n---\n- &a {runFlow: {commands: [*a]}}\n- runFlow: {file: x.yaml}\n", runFlow},
		{"- runFlow: [unclosed\n", unreadable},
		{"appId: a.b\n---\n- tapOn: file\n- runFlow:\n    when: {visible: x}\n    commands:\n      - back\n- retry: {maxRetries: 1, commands: [back]}\n- takeScreenshot: shot\n", admitted},
		{"appId: a.b\n---\n- &a {runFlow: {commands: [*a]}}\n", admitted},
		{"appId: a\n---\n- runFlow: {file: /home/sam/x.yaml}\n", runFlow},
		{"appId: a\n---\n- retry: {file: x.yaml}\n", retry},
		{"x: &a {runFlow: {file: y}}\ny: *a\n", runFlow},
		{"appId: a\n---\n- runFlow: {commands: [{tapOn: OK}]}\n", admitted},
		{"", admitted},
		{"---\n", admitted},
		{"# only a comment\n", admitted},
		{"appId: a\n---\n", admitted},
		{"appId: a\n---\n- back\n- tapOn: Login\n", admitted},
		{"- &x {file: a}\n- runFlow: *x\n", runFlow},
		{"- runFlow: *undefined\n", unreadable},
		{"- &a x\n- &a y\n", unreadable},
		{"- &a x\n---\n- &a y\n- *a\n", admitted},
		{"a: &r [*r, {runFlow: {commands: []}}]\n", admitted},
		{"a: &m {k: *m, retry: {commands: [back]}}\n", admitted},
		{"- runFlow: {<<: [{commands: []}, {file: x}]}\n", runFlow},
		{"- runFlow: {<<: {commands: []}, file: x}\n", runFlow},
		{"- runFlow: {<<: x}\n", unreadable},
		{"- runFlow: {<<: [x]}\n", unreadable},
		{"- <<: {runFlow: x}\n", runFlow},
		{"- &a {<<: *a, k: v}\n", admitted},
		{"- {<<: &b {runFlow: {commands: []}}, runFlow: x}\n", runFlow},
		{"base: &b {commands: [back]}\nsteps:\n  - runFlow:\n      <<: *b\n", admitted},
		{"- x: <<\n", unreadable},
		{"- x: =\n", unreadable},
		{"- {=: y, runFlow: {commands: []}}\n", admitted},
		{"- {runFlow: {commands: []}, runFlow: x.yaml}\n", runFlow},
		{"- {runFlow: x.yaml, runFlow: {commands: []}}\n", admitted},
		{"- {runFlow: {file: a}, runFlow: {commands: []}}\n", admitted},
		{"- runFlow: !!map {commands: []}\n", admitted},
		{"- runFlow: !!str x\n", runFlow},
		{"- runFlow: !!omap [{commands: []}]\n", runFlow},
		{"- runFlow: !!set {file}\n", runFlow},
		{"- !foo {runFlow: x}\n", unreadable},
		{"- runFlow: !foo x\n", unreadable},
		{"- ! {runFlow: {file: x}}\n", runFlow},
		{"- !!python/tuple [a]\n", unreadable},
		{"- !!int 12\n", admitted},
		{"- !!int abc\n", unreadable},
		{"- !!int 0b_\n", unreadable},
		{"- 0b_\n", unreadable},
		{"- 0x_\n", unreadable},
		{"- 0x_1\n", admitted},
		{"- 0b1_0\n", admitted},
		{"- 0777\n", admitted},
		{"- 1:30\n", admitted},
		{"- !!int 1:x\n", unreadable},
		{"- !!float abc\n", unreadable},
		{"- !!float 1.5\n", admitted},
		{"- !!float inf\n", admitted},
		{"- !!float .inf\n", admitted},
		{"- !!float 1:30.5\n", admitted},
		{"- !!bool yes\n", admitted},
		{"- !!null whatever\n", admitted},
		{"- !!str {a: b}\n", unreadable},
		{"- !!seq x\n", unreadable},
		{"- !!map [a]\n", unreadable},
		{"- !!omap {a: b}\n", unreadable},
		{"- !!omap [a]\n", unreadable},
		{"- !!pairs [{a: 1, b: 2}]\n", unreadable},
		{"- !!pairs [{a: {runFlow: {file: x}}}]\n", runFlow},
		{"- !!binary aGVsbG8=\n", admitted},
		{"- !!binary aGVsbG8\n", unreadable},
		{"- !!binary a\n", unreadable},
		{"- !!binary 'a$$b=='\n", admitted},
		{"- !!binary \u00e9\n", unreadable},
		{"- !!timestamp 2020-01-01\n", admitted},
		{"- !!timestamp nope\n", unreadable}, // PyYAML: AttributeError (an uncaught error); here not readable
		{"- !<tag:yaml.org,2002:str> x\n", admitted},
		{"%TAG !e! tag:yaml.org,2002:\n---\n- !e!str x\n", admitted},
		{"- 2020-01-01\n", admitted},
		{"- 2020-13-01\n", unreadable},
		{"- 2020-02-30\n", unreadable},
		{"- 2020-02-29\n", admitted},
		{"- 2019-02-29\n", unreadable},
		{"- 0000-01-01\n", unreadable},
		{"- 2020-1-1 10:00:00\n", admitted},
		{"- 2020-01-01T25:00:00\n", unreadable},
		{"- 2020-01-01 10:60:00\n", unreadable},
		{"- 2020-01-01 10:00:60\n", unreadable},
		{"- 2020-01-01 10:00:00.123456789 +05:30\n", admitted},
		{"- 2020-01-01 10:00:00 +24\n", unreadable},
		{"- 2020-01-01 10:00:00 -23:59\n", admitted},
		{"- 2020-01-01 10:00:00 Z\n", admitted},
		{"- '2020-13-01'\n", admitted},
		{"- {[a]: b}\n", unreadable},
		{"- {{a: b}: c}\n", unreadable},
		{"- ? [a]\n  : b\n", unreadable},
		{"- ? a\n  : {runFlow: x}\n", runFlow},
		{"- !!set {[a]}\n", unreadable},
		{"- {.nan: {runFlow: x}, .nan: {commands: []}}\n", admitted},
		{"- {.NaN: 1}\n", admitted},
		{"- {~: a, null: {runFlow: x}}\n", runFlow},
		{"a: b: c\n", unreadable},
		{"a:\n\t- b\n", unreadable},
		{"- [a, b\n", unreadable},
		{"- 'unterminated\n", unreadable},
		{"key: \"\\x\"\n", unreadable},
		{"a: \u0001\n", unreadable},
		{"\ufeffappId: a\n---\n- back\n", admitted},
		{"%YAML 1.1\n---\n- back\n", admitted},
		{"%YAML 2.0\n---\n- back\n", unreadable},
		{"- evalScript: |\n    runFlow: x\n- back\n", admitted},
		{"- runFlow: >\n    folded\n", runFlow},
		{"- 'runFlow': 'x'\n", runFlow},
		{"- runFlow : x\n", runFlow},
		{"- {runFlow: {commands: [{retry: {file: x}}]}}\n", retry},
		{"- retry: {commands: [{runFlow: {commands: []}}]}\n- runFlow: x\n", runFlow},
		{"- runFlow: {file: x}\n- retry: {file: y}\n", retry},
		{"- retry: {file: y}\n- runFlow: {file: x}\n", runFlow},
		{"- {retry: x, runFlow: y}\n", runFlow},
		{"a: !!pairs [k: {runFlow: x}]\n", runFlow},
		{"---\n- back\n---\n- runFlow: x\n", runFlow},
		{"---\n- runFlow: x\n...\n---\n- retry: y\n", retry},
		{"--- !!str\n...\n", admitted},
		{"- {runFlow}\n", runFlow},
		{"- [runFlow: x]\n", runFlow},
		{"- {? runFlow : x}\n", runFlow},
		{"- runFlow:\n", runFlow},
		{"- runFlow: ~\n", runFlow},
		{"- runFlow: {}\n", admitted},
		{"- runFlow: []\n", runFlow},
		{"- runFlow: {commands: [], file: x}\n", runFlow},
		{"- runFlow: {FILE: x}\n", admitted},
		{"- runflow: x\n", admitted},
		{"- 1: {runFlow: x}\n", runFlow},
		{"- {1: {runFlow: x}, true: {commands: []}}\n", admitted},
		{"- x: ! 12\n", admitted},
		{"- x: ! \"12\"\n", admitted},
		{"key: [a, b]: c\n", unreadable},
		{"- a\n- b: c\n  - d\n", unreadable},
		{"&a a: *a\n", admitted},
		{"*a\n", unreadable},
		{"- &a [*a]\n- {runFlow: *a}\n", runFlow},
		{"- {.nan: {runFlow: x}, .NaN: {commands: []}}\n", admitted},
		{"- {!!float nan: {runFlow: x}, !!float nan: {commands: []}}\n", runFlow},
		{"- {1.0: {runFlow: x}, 1: {commands: []}}\n", admitted},
		{"- {0x10: {runFlow: x}, 16: {commands: []}}\n", admitted},
		{"- {0o20: {runFlow: x}, 16: {commands: []}}\n", runFlow},
		{"- {020: {runFlow: x}, 16: {commands: []}}\n", admitted},
		{"- {1:00: {runFlow: x}, 60: {commands: []}}\n", admitted},
		{"- {1:00.0: {runFlow: x}, 60: {commands: []}}\n", admitted},
		{"- {yes: {runFlow: x}, 1: {commands: []}}\n", admitted},
		{"- {off: {runFlow: x}, 0.0: {commands: []}}\n", admitted},
		{"- {-.inf: {runFlow: x}, !!float -inf: {commands: []}}\n", admitted},
		{"- {1e3: {runFlow: x}, 1000: {commands: []}}\n", runFlow},
		{"- {1.5e3: {runFlow: x}, 1500: {commands: []}}\n", runFlow},
		{"- {'1': {runFlow: x}, 1: {commands: []}}\n", runFlow},
		{"- {!!str 1: {runFlow: x}, '1': {commands: []}}\n", admitted},
		{"- {2020-01-01: {runFlow: x}, 2020-01-01: {commands: []}}\n", admitted},
		{"- {!!binary aGk=: {runFlow: x}, !!binary aGk=: {commands: []}}\n", admitted},
		{"- {!!int ' 7': {runFlow: x}, 7: {commands: []}}\n", admitted},
		{"- !!float '1_0'\n", admitted},
		{"- !!float '0x10'\n", unreadable},
		{"- !!float '-'\n", unreadable},
		{"- !!int '-'\n", unreadable}, // PyYAML: IndexError (an uncaught error); here not readable
		{"- !!int '+0b'\n", unreadable},
		{"- !!int '0o17'\n", admitted},
		{"- !!int '0b0b1'\n", admitted},
		{"- !!int '08'\n", unreadable},
		{"- !!float '1:x'\n", unreadable},
		{"- !!float 'infinity'\n", admitted},
		{"- !!float '1e999'\n", admitted},
	} {
		if got := verdict(tc.text); got != tc.want {
			t.Errorf("%q: got %q, Python gives %q", tc.text, got, tc.want)
		}
	}
}

// A flow nested deeper than the composer reads is refused as unreadable, never walked part way.
func TestFlowNestedTooDeepIsUnreadable(t *testing.T) {
	deep := strings.Repeat("[", 3000) + strings.Repeat("]", 3000)
	if got := verdict(deep); got != unreadable {
		t.Errorf("got %q", got)
	}
	if got := verdict(strings.Repeat("[", 200) + "{runFlow: x}" + strings.Repeat("]", 200)); got != runFlow {
		t.Errorf("got %q", got)
	}
}

// SEC-3192 F2: aliases share nodes, so each `<<: [*a, *a]` level doubles the pairs merge keys copy. Under 1 KB of YAML would
// ask the long-lived `frostline mcp` for gigabytes; the merges are counted before they are copied and the flow is refused with a
// clear reason, quickly and in bounded memory. A flow that merges a little still gets its verdict.
func TestFlowMergeKeyBombIsRefusedInBoundedMemory(t *testing.T) {
	var bomb strings.Builder
	bomb.WriteString("a0: &a0 {k: 1}\n")
	for i := 1; i <= 40; i++ {
		fmt.Fprintf(&bomb, "a%d: &a%d {<<: [*a%d, *a%d]}\n", i, i, i-1, i-1)
	}
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	started := time.Now()
	why, refused := PipedFlowRefusal(bomb.String())
	took := time.Since(started)
	runtime.ReadMemStats(&after)
	if !refused || !strings.Contains(why, "merge keys (<<) make more than 100000 pairs") {
		t.Fatalf("a merge bomb of %d bytes: refused %v %q", bomb.Len(), refused, why)
	}
	if allocated := after.TotalAlloc - before.TotalAlloc; allocated > 64<<20 || took > 5*time.Second {
		t.Fatalf("refusing the bomb allocated %d MiB in %v", allocated>>20, took)
	}
	merged := "base: &b {appId: x, runFlow: {file: f.yaml}}\nflow: {<<: [*b, *b], name: n}\n"
	if got := verdict(merged); got != runFlow {
		t.Errorf("a small merge: %q", got)
	}
}
