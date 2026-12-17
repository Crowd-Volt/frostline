package runverbs

import (
	"regexp"
	"slices"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// brokerFields are fields the broker adds to a reply after Project: the files it retained.
var brokerFields = []string{"artifact", "artifacts"}

// deniedDeclared are fields a reply type declares that a script must not read, by why.
var deniedDeclared = map[string]string{
	"launch": "a generic name: the session record's launch is the agent claim's token; run show's launch is not reviewed",
	"assets": "version: the host folder of the kit's browser files (assets.canvaskit), for a local server; no script use",
}

var (
	replyInterface = regexp.MustCompile(`(?s)^interface (\w+)(?: extends ([\w, ]+))? \{(.*)\}\s*$`)
	replyComment   = regexp.MustCompile(`(?s)/\*\*.*?\*/`)
	replyKey       = regexp.MustCompile(`(?:^|;)\s*(\w+)\??\s*:`)
)

// Every field a verb-backed method's reply type declares is reviewed: it reaches the script (RESULT_FIELDS, or the verb's own
// verbReplyFields with what its value holds) or is denied with a reason. Declaring a field never allows it by itself; before
// this, Project silently dropped d.device.ask's answered and waited_s and d.test.flow's flow_run.
func TestEveryDeclaredReplyFieldReachesTheScript(t *testing.T) {
	types := map[string][2][]string{} // name -> extends, top-level keys
	replies, _ := surface().Get("replies")
	list, _ := replies.([]any)
	for _, item := range list {
		text, _ := item.(string)
		m := replyInterface.FindStringSubmatch(text)
		if m == nil {
			continue
		}
		depth, top := 0, strings.Builder{}
		for _, r := range replyComment.ReplaceAllString(m[3], "") {
			switch {
			case strings.ContainsRune("{[(", r):
				depth++
			case strings.ContainsRune("}])", r):
				depth--
			case depth == 0:
				top.WriteRune(r)
			}
		}
		var keys []string
		for _, k := range replyKey.FindAllStringSubmatch(top.String(), -1) {
			keys = append(keys, k[1])
		}
		types[m[1]] = [2][]string{strings.FieldsFunc(m[2], func(r rune) bool { return r == ',' || r == ' ' }), keys}
	}
	var declared func(string) []string
	declared = func(name string) []string {
		if name == "FrostlineResult" { // the broker's own fields (run_elapsed_ms, call_ms, previous_input)
			return nil
		}
		keys := slices.Clone(types[name][1])
		for _, parent := range types[name][0] {
			keys = append(keys, declared(parent)...)
		}
		return keys
	}
	methods, _ := surface().Object("methods")
	checked := 0
	for _, path := range methods.Keys() {
		method, _ := methods.Object(path)
		reply := method.Text("reply")
		if method.Text("route") == "" || reply == "" {
			continue
		}
		if _, known := types[reply]; !known {
			t.Errorf("%s replies %s, which no reply interface declares", path, reply)
			continue
		}
		checked++
		route := method.Text("route")
		for _, key := range declared(reply) {
			_, reviewed := verbReplyFields[route][key]
			_, denied := deniedDeclared[key]
			switch {
			case denied && (reviewed || resultFields()[key]):
				t.Errorf("d.%s: %s is denied and allowed at once", path, key)
			case !denied && !reviewed && !resultFields()[key] && !slices.Contains(brokerFields, key):
				t.Errorf("d.%s: %s declares %s, which Project drops: add it to verbReplyFields[%q] with what its value holds "+
					"(SEC review), or to deniedDeclared with why", path, reply, key, route)
			}
		}
	}
	if checked < 30 {
		t.Fatalf("checked %d verb-backed methods, want every one", checked)
	}
}

// A session record's launch carries the agent claim's token: no verb's reply passes a top-level launch to a script.
func TestNoVerbPassesALaunchToTheScript(t *testing.T) {
	reply := runjson.Object{"ok": true, "launch": runjson.Object{"token": strings.Repeat("ab", 16)}}
	methods, _ := surface().Object("methods")
	for _, path := range methods.Keys() {
		method, _ := methods.Object(path)
		if route := method.Text("route"); route != "" {
			if _, leaked := ProjectVerb(route, reply)["launch"]; leaked {
				t.Errorf("d.%s (%s) passes launch to the script", path, route)
			}
		}
	}
	if _, leaked := Project(reply)["launch"]; leaked {
		t.Error("Project passes launch to the script")
	}
}
