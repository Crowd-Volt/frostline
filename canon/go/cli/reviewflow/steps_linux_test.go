package reviewflow

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func file(t *testing.T, name, text string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), name)
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestAMaestroFlowBecomesSteps(t *testing.T) {
	steps, _, err := ReadSteps(file(t, "buy.yaml", `appId: dev.shop
name: Buy bread
env:
  WHO: ana
---
- launchApp:
    clearState: true
- assertVisible: "Shop"
- tapOn: "Bread, .*"
- tapOn:
    id: "pay"
    index: 1
- longPressOn: "Pay"
- inputText: "${WHO}@example.com"
- pressKey: Enter
- swipe:
    direction: UP
- scrollUntilVisible:
    element: "Salt"
- waitForAnimationToEnd
- startRecording: paying
- stopRecording
- takeScreenshot: end
- stopApp
- openLink: shop://cart
- tapOn:
    text: "Later"
    optional: true
- launchApp
`), nil)
	if err != nil {
		t.Fatal(err)
	}
	if steps.Name != "Buy bread" || !steps.Flow || steps.Typed || steps.Count != 17 {
		t.Errorf("%+v", steps)
	}
	for _, want := range []string{`__see({ text: "Shop" }, true, 10000);`, `__press({ text: "Bread, .*" }, {});`, `__press({ id: "pay", index: 1 }, {});`, `"ana@example.com"`,
		`d.key("return")`, `__scrollTo({ text: "Salt" }, "DOWN", 20000);`, `__cold("shop://cart");`, "__try(() => {", `d.relaunch(`} {
		if !strings.Contains(steps.Body, want) {
			t.Errorf("%s is not in\n%s", want, steps.Body)
		}
	}
	if strings.Count(steps.Body, "d.relaunch(") != 1 {
		t.Error("the first launchApp started the app again: the review has just started it")
	}
}

// Many flows share their start through the header: what stands there is played around the commands, in every file the flow runs.
func TestWhatAFlowsHeaderPutsAroundIt(t *testing.T) {
	path := file(t, "buy.yaml", "appId: a\nonFlowStart:\n  - runFlow: start.yaml\nonFlowComplete:\n  - tapOn: Bye\n---\n- copyTextFrom: \"Bread .*\"\n- tapOn: ${maestro.copiedText}\n- inputText: a ${maestro.copiedText}\n")
	shared := "appId: a\nonFlowStart:\n  - assertVisible: Hello\n---\n- launchApp:\n    clearState: true\n    clearKeychain: true\n- tapOn: Log in\n"
	if err := os.WriteFile(filepath.Join(filepath.Dir(path), "start.yaml"), []byte(shared), 0o600); err != nil {
		t.Fatal(err)
	}
	steps, _, err := ReadSteps(path, nil)
	if err != nil {
		t.Fatal(err)
	}
	at := 0
	for _, want := range []string{`__see({ text: "Hello" }`, `__press({ text: "Log in" }`, `__copy({ text: "Bread .*" });`, `__press({ get text() { return "" + __copied + ""; } }, {});`,
		`d.type("a " + __copied + "")`, `__press({ text: "Bye" }`} {
		next := strings.Index(steps.Body[at:], want)
		if next < 0 {
			t.Fatalf("%s is not there, or not in its place, in\n%s", want, steps.Body)
		}
		at += next
	}
}

// A shared sign-in is often a retry around a link: the review plays it, with the same number of further tries as Maestro.
func TestARetryIsPlayedAgain(t *testing.T) {
	path := file(t, "in.yaml", "- retry:\n    maxRetries: 9\n    commands:\n      - openLink: shop://in\n      - assertVisible: Shop\n- retry:\n    file: link.yaml\n    env:\n      TO: cart\n- tapOn: Pay\n")
	if err := os.WriteFile(filepath.Join(filepath.Dir(path), "link.yaml"), []byte("- openLink: shop://${TO}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	steps, _, err := ReadSteps(path, nil)
	if err != nil {
		t.Fatal(err)
	}
	at := 0
	for _, want := range []string{"__retry(3, () => {", `d.device.openUrl("shop://in")`, `__see({ text: "Shop" }`, "});", "__retry(1, () => {", `"shop://cart"`, "});", `__press({ text: "Pay" }`} {
		next := strings.Index(steps.Body[at:], want)
		if next < 0 {
			t.Fatalf("%s is not there, or not in its place, in\n%s", want, steps.Body)
		}
		at += next + len(want)
	}
}

// A value that the caller gives stands in the flow, in the files it runs and in the values that are handed on to them.
func TestAFlowFindsTheGivenValues(t *testing.T) {
	path := file(t, "in.yaml", "appId: a\nenv:\n  WHO: ana\n---\n- runFlow:\n    file: link.yaml\n    env:\n      LINK: shop://in?who=${WHO}&key=${KEY}\n")
	if err := os.WriteFile(filepath.Join(filepath.Dir(path), "link.yaml"), []byte("- openLink: ${LINK}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	steps, _, err := ReadSteps(path, map[string]string{"KEY": "k1", "WHO": "bo"})
	if err != nil || !strings.Contains(steps.Body, `shop://in?who=bo`) || !strings.Contains(steps.Body, "key=k1") {
		t.Errorf("%v in\n%v", err, steps)
	}
	if _, _, err = ReadSteps(path, nil); err == nil || !strings.Contains(err.Error(), "${KEY}") {
		t.Errorf("a name without a value went into the steps: %v", err)
	}
}

// An element is the one that `frostline test flow` and Maestro take: of five rows the first, beside another one, by its place from the top.
func TestAFlowFindsTheElementThatMaestroFinds(t *testing.T) {
	node, err := exec.LookPath("node")
	if err != nil {
		t.Skip("node plays the steps here")
	}
	find, _, found := strings.Cut(flowHelpers, "const __there =")
	if !found {
		t.Fatal("the steps have no __hits before __there")
	}
	for flow, want := range map[string]string{
		"Delete":                         "1",
		"{text: Delete, below: Item 2}":  "2",
		"{text: Delete, above: Item 3}":  "1",
		"{text: Delete, index: 0}":       "1",
		"{text: Delete, index: -1}":      "3",
		"{text: Delete, index: -4}":      "",
		"{text: Delete, index: 7}":       "",
		"{text: Delete, enabled: false}": "3",
		"{text: Delete, enabled: yes}":   "1",
		"{text: 'Item .', leftOf: {text: Delete, index: 1}, below: {text: Item 1}}": "Item 2",
		"{text: Delete, rightOf: {id: none}}":                                       "",
	} {
		steps, _, err := ReadSteps(file(t, "f.yaml", "- copyTextFrom: "+flow+"\n"), nil)
		if err != nil {
			t.Errorf("%s: %v", flow, err)
			continue
		}
		_, sel, _ := strings.Cut(steps.Body, "__copy(")
		sel, _, _ = strings.Cut(sel, ");")
		script := `const rows = [{ label: "Delete", value: "3", c: [300, 250], disabled: true }];
for (const k of [1, 2]) rows.push({ label: "Item " + k, value: "Item " + k, c: [60, 100 * k - 20] }, { label: "Delete", value: "" + k, c: [300, 100 * k] });
rows.push({ label: "Item 3", value: "Item 3", c: [60, 230] });
const fl = { snapshot: () => ({ all: () => rows }) };
` + find + "console.log(__hits(" + sel + ")[0]?.value ?? '');"
		out, err := exec.CommandContext(t.Context(), node, "-e", script).CombinedOutput() // #nosec G204 -- the test's own script
		if got := strings.TrimSpace(string(out)); err != nil || got != want {
			t.Errorf("%s: %q, want %q (%v)", flow, got, want, err)
		}
	}
}

// What a review does not play is refused by name before a phone starts.
func TestAFlowThatIsNotPlayed(t *testing.T) {
	for text, want := range map[string]string{
		"- evalScript: ${1}\n":                           "a review does not play evalScript",
		"- tapOn:\n    childOf: \"Pay\"\n":               "does not know childOf",
		"- tapOn: {text: a, below: {point: 1,2}}\n":      "not a point",
		"- inputText: ${SECRET}\n":                       "${SECRET}",
		"- stopApp\n- tapOn: \"Pay\"\n":                  "after stopApp",
		"- retry:\n    maxRetries: 2\n":                  "retry: a review takes commands or a file",
		"- pressKey: Power\n":                            "pressKey",
		"appId: a\nonFlowStart: back\n---\n- tapOn: a\n": "not a list",
		"tapOn: Pay\n":                                   "not a list",
		"":                                               "empty",
		"- runFlow: ../../missing.yaml\n":                "missing.yaml",
	} {
		_, _, err := ReadSteps(file(t, "f.yaml", text), nil)
		var wrong *usageError
		if !errors.As(err, &wrong) || !strings.Contains(err.Error(), want) {
			t.Errorf("%q: %v, want %q", text, err, want)
		}
	}
	if _, _, err := ReadSteps(file(t, "f.txt", "x"), nil); err == nil {
		t.Error("any file is a flow")
	}
}

func TestAScriptIsOneFunctionOfD(t *testing.T) {
	for source, want := range map[string]string{
		"d.tap(\"Pay\");":                      "async (d: FrostlineDevice) => {\nd.tap(\"Pay\");\n}",
		"async (d) => { d.tap(\"Pay\"); };\n":  "async (d) => { d.tap(\"Pay\"); }",
		"// the steps\n(d) => d.tap(\"Pay\")":  "// the steps\n(d) => d.tap(\"Pay\")",
		"function buy(d) { d.tap(\"Pay\"); }":  "function buy(d) { d.tap(\"Pay\"); }",
		"(d.tap(\"Pay\"), d.wait(\"Thanks\"))": "async (d: FrostlineDevice) => {\n(d.tap(\"Pay\"), d.wait(\"Thanks\"))\n}",
	} {
		steps, _, err := ReadSteps(file(t, "buy.ts", source), nil)
		if err != nil || steps.Body != want || !steps.Typed {
			t.Errorf("%q: %+v %v", source, steps, err)
		}
	}
	if steps, _, err := ReadSteps(file(t, "buy.js", "d.tap(\"Pay\");"), nil); err != nil || steps.Typed || !strings.HasPrefix(steps.Body, "async (d) =>") {
		t.Errorf("%+v %v", steps, err)
	}
}
