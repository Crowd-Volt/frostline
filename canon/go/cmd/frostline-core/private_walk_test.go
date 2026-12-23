package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/private"
	"frostline/schema"
	"frostline/service"
)

// The walk over everything a caller can type, from the call schema: every command, sent to a private device, to its fork and to a device
// that was private; and every argument of every command, holding the name of each of their devices, agent sessions and runs. A call
// without the key is refused, or it stands on a list here with its reason, and whatever answers tells nothing of what is private. A new
// command, and a new argument of an old one, are walked the day they are in the catalog.

const (
	forked     = "hush-f1" // the fork of hushed, private under the same key, and down
	forkedRun  = "agent-20261203T010000-000000002-" + forked
	bygone     = "was-1" // a device whose word has ended: an ordinary one now, whose last session record still names its private run
	bygoneRun  = "agent-20261203T020000-000000003-" + bygone
	hushedTest = "suite-h.test" // the results of `test xctest --name suite-h` on hushed
	bygoneTest = "suite-w.test"
)

// namesWithoutKey are the arguments that may name something private in a call without its key, and why each may.
var namesWithoutKey = map[string]string{
	"_session device": "the session records the runtime's own steps keep (withoutKey)",
	"down session":    "ends the device in that run and no later one: as `down`, which needs no key",
}

// namesDevices is the one answer that names the private devices without their key, on the asker's own word for it: their names, states and
// ages, and nothing of what they run.
func namesDevices(verb, form string) bool {
	return verb == "device list" && strings.Contains(form, `"private":true`)
}

// ownSteps answer the runtime's own steps, not a person or a page: what they say of a private device is not looked at here.
var ownSteps = map[string]bool{"_session": true, "_ps": true, "_admit": true}

// threeDevices is privateBox with the fork, the device that was private and the results of their tests.
func threeDevices(t *testing.T) *gateBox {
	t.Helper()
	g := privateBox(t)
	book := private.Open(g.state)
	hush, err := book.Word(hushed)
	if err != nil || hush == nil {
		t.Fatalf("the word of %s: %v", hushed, err)
	}
	id, done, err := book.StartingAs(hushed, forked, time.Now())
	must(t, err)
	done()
	was, err := book.Give(bygone, hushedKey, time.Now())
	if err != nil || was == nil {
		t.Fatalf("no word for %s: %v", bygone, err)
	}
	for run, mark := range map[string]private.Mark{forkedRun: {Device: forked, ID: id}, hushedTest: {Device: hushed, ID: hush.ID},
		bygoneRun: {Device: bygone, ID: was.ID}, bygoneTest: {Device: bygone, ID: was.ID}} {
		must(t, book.MarkRun(run, mark))
		dir := filepath.Join(g.state, "runs", run)
		must(t, os.MkdirAll(filepath.Join(dir, "app"), 0o700))
		must(t, os.WriteFile(filepath.Join(dir, "run-sh.log"), []byte("prefix=/x\n"+hushedApp+"\nwrapper-exit=1\n"), 0o600))
		must(t, os.WriteFile(filepath.Join(dir, "app", "stderr.log"), []byte("signed in to "+hushedApp+"\n"), 0o600))
	}
	for device, run := range map[string]string{forked: forkedRun, bygone: bygoneRun} {
		dir := g.state + "/runs/" + run
		seedSession(t, g.owners, device, []byte(`{"id":"`+run+`","state":"ended","device":"`+device+`","run":"`+dir+`","app_run":"`+dir+`/app","app":{"app_name":"`+
			hushedApp+`.app","bundle_id":"`+hushedID+`"}}`))
	}
	for _, device := range []string{hushed, forked} {
		must(t, os.MkdirAll(filepath.Join(g.state, "appdata", device, hushedID, "home"), 0o700))
	}
	must(t, book.End(bygone, was.ID)) // the word alone: the record of its last session stays, as after an end that was cut short
	return g
}

// tells is what an answer says of the private devices beyond what the caller typed, "" for nothing.
func tells(verb string, r reply, typed ...string) string {
	said := r.out + r.errText
	secrets := []string{hushedApp, hushedID, hushedRun, forkedRun, bygoneRun, hushedTest, bygoneTest}
	if !slices.ContainsFunc(typed, func(form string) bool { return namesDevices(verb, form) }) {
		secrets = append(secrets, hushed, forked, "a-"+hushedMCP)
	}
	for _, secret := range secrets {
		if strings.Contains(said, secret) && !slices.ContainsFunc(typed, func(s string) bool { return strings.Contains(s, secret) || s != "" && strings.Contains(secret, s) }) {
			return secret
		}
	}
	return ""
}

// lastly is callable with the commands that end a device or erase its data at the end, so the others meet the devices as they are.
func lastly(t *testing.T) []string {
	t.Helper()
	ends := func(verb string) bool { return verb == "down" || verb == "state clear" }
	names := callable(t)
	return append(slices.DeleteFunc(slices.Clone(names), ends), slices.DeleteFunc(slices.Clone(names), func(v string) bool { return !ends(v) })...)
}

func TestEveryCommandOnAPrivateDeviceItsForkAndOneThatWasPrivate(t *testing.T) {
	g := threeDevices(t)
	for _, verb := range lastly(t) {
		for _, form := range formsOf(t, verb) {
			for _, device := range []string{hushed, forked} {
				r := g.try(t, verb, call(verb, device, form, nil))
				if free := withoutKey[verb] != ""; privateRefused(r) == free && !strings.Contains(r.out, "forward changes require a direct shell") {
					t.Errorf("%s %s on %s: refused as private = %v, want %v: %.300q", verb, form, device, privateRefused(r), !free, r.out+r.errText)
				}
				if secret := tells(verb, r, device, form); secret != "" && !ownSteps[verb] {
					t.Errorf("%s %s on %s says %q: %.300q", verb, form, device, secret, r.out+r.errText)
				}
			}
			r := g.try(t, verb, call(verb, bygone, form, nil)) // an ordinary device: anybody may use it, and nobody hears what it was
			if secret := tells(verb, r, form); secret != "" && !ownSteps[verb] {
				t.Errorf("%s %s on a device that was private says %q: %.300q", verb, form, secret, r.out+r.errText)
			}
		}
	}
}

// formsOf are a command's smallest call and the same with each of its switches on.
func formsOf(t *testing.T, verb string) []string {
	t.Helper()
	forms := []string{smallest(t, verb)}
	if grammar := catalog().Parser(verb); grammar != nil {
		for _, a := range grammar.Arguments {
			form := mergeArguments(t, json.RawMessage(forms[0]), `{"`+a.Name+`":true}`)
			if _, err := schema.DecodeArgs(verb, json.RawMessage(form)); err == nil && form != forms[0] {
				forms = append(forms, form)
			}
		}
	}
	return forms
}

// withArgument is a command's smallest call with one argument set to value, as a word or as a list of one: "" when it takes neither.
func withArgument(t *testing.T, verb string, a *schema.Argument, value string) string {
	t.Helper()
	for _, shape := range []any{value, []string{value}} {
		extra, err := json.Marshal(map[string]any{a.Name: shape})
		must(t, err)
		form := mergeArguments(t, minimalArguments(t, verb), string(extra))
		if _, err := schema.DecodeArgs(verb, json.RawMessage(form)); err == nil {
			return form
		}
	}
	return ""
}

func TestEveryArgumentThatNamesSomethingPrivate(t *testing.T) {
	g := threeDevices(t)
	runs := []string{}
	for _, run := range []string{hushedRun, hushedTest, forkedRun, bygoneRun, bygoneTest} {
		runs = append(runs, run, g.state+"/runs/"+run, g.state+"/runs/"+run+"/", "./"+run, "x/../"+run)
	}
	names := map[schema.Reach][]string{schema.ReachDevice: {hushed, forked}, schema.ReachSession: {hushedMCP}, schema.ReachRun: runs,
		schema.ReachNone: nil, schema.ReachSnapshot: nil, schema.ReachEvery: nil} // no snapshot holds a private device's data; every: `down`, which needs no key
	refused, other := map[schema.Reach]int{}, 0
	for _, verb := range lastly(t) {
		grammar := catalog().Parser(verb)
		if grammar == nil {
			continue // a group of commands: each has a grammar of its own
		}
		for _, a := range grammar.Arguments {
			named := names[a.Reach]
			for _, value := range named {
				form, why := withArgument(t, verb, a, value), namesWithoutKey[verb+" "+a.Name]
				if form == "" {
					t.Errorf("%s: %s names a %s and takes neither a word nor a list: this walk does not know it", verb, a.Name, a.Reach)
					continue
				}
				before := g.spy.ranCount(verb)
				r := g.try(t, verb, call(verb, g.own, form, nil))
				if ran := g.spy.ranCount(verb) != before; privateRefused(r) == (why != "") || ran && why == "" {
					t.Errorf("%s %s: refused as private = %v, want %v: %.300q", verb, form, privateRefused(r), why == "", r.out+r.errText)
				}
				if secret := tells(verb, r, value, form); secret != "" && !ownSteps[verb] {
					t.Errorf("%s %s says %q: %.300q", verb, form, secret, r.out+r.errText)
				}
				refused[a.Reach]++
			}
			if len(named) > 0 && a.Reach != schema.ReachRun || ownSteps[verb] {
				continue
			}
			// Any other word it takes, and `last`, which names a run without saying which: from no device, from another one and from the
			// one that was private. The catalog does not say that such an argument names anything, so the answer is looked at instead.
			for _, value := range []string{"last", hushed, hushedRun, g.state + "/runs/" + hushedRun, "run-done:" + bygoneRun, hushedApp} {
				form := withArgument(t, verb, a, value)
				if form == "" || a.IOKind != "" && a.IOKind != "none" || value != "last" && a.Reach == schema.ReachRun {
					continue
				}
				for _, device := range []string{"", g.own, bygone} {
					r := g.try(t, verb, call(verb, device, form, nil))
					if secret := tells(verb, r, value, form); secret != "" {
						t.Errorf("%s %s on %q says %q: %.300q", verb, form, device, secret, r.out+r.errText)
					}
					other++
				}
			}
		}
	}
	for reach, named := range names {
		if len(named) > 0 && refused[reach] == 0 {
			t.Errorf("no argument of reach %s was walked", reach)
		}
	}
	if other < 1000 {
		t.Errorf("only %d calls with another argument: the catalog or this walk changed", other)
	}
	for name := range namesWithoutKey {
		verb, arg, _ := cutLast(name)
		if parser := catalog().Parser(verb); parser == nil || !slices.ContainsFunc(parser.Arguments, func(a *schema.Argument) bool { return a.Name == arg }) {
			t.Errorf("%s may name what is private, and is no argument", name)
		}
	}
}

func cutLast(s string) (before, after string, found bool) {
	i := strings.LastIndex(s, " ")
	if i < 0 {
		return s, "", false
	}
	return s[:i], s[i+1:], true
}

// Without a device, and from another one, no command says which device is private, what it runs or which run it is in: not a list, not a
// check of the machine, not a refusal; each with every one of its switches.
func TestNoAnswerNamesAPrivateDevice(t *testing.T) {
	g := threeDevices(t)
	for _, verb := range lastly(t) {
		if ownSteps[verb] {
			continue
		}
		for _, form := range formsOf(t, verb) {
			for _, device := range []string{"", g.own} {
				r := g.try(t, verb, call(verb, device, form, nil))
				if secret := tells(verb, r, form); secret != "" {
					t.Errorf("%s %s on %q says %q: %.400q", verb, form, device, secret, r.out+r.errText)
				}
			}
		}
	}
}

// A shell without the key ends the word with the data it guards. From then on the device is an ordinary one, and what is left of it opens
// neither by name nor by `last`: the record of its last session went with the word.
func TestNothingOpensAfterAShellEndedTheWord(t *testing.T) {
	g := threeDevices(t)
	for _, run := range []string{"last", forkedRun} { // the control: this box reads a run's record, for a call with the key
		c := call("logs", forked, `{"run":"`+run+`","launcher":true}`, nil)
		c.DeviceKey = hushedKey
		if r := g.try(t, "logs", c); !strings.Contains(r.out+r.errText, hushedApp) {
			t.Fatalf("the key does not open --run %s, so nothing below says anything: %.400q", run, r.out+r.errText)
		}
	}
	c := call("state clear", forked, `{"all":true,"private":true}`, nil)
	c.Origin = wire.OriginCLI
	if r := g.try(t, "state clear", c); r.exit == nil || r.exit.Code != 0 || !strings.Contains(r.out, `"was_private":true`) {
		t.Fatalf("%q", r.out+r.errText)
	}
	if w, err := private.Open(g.state).Word(forked); w != nil || err != nil {
		t.Fatalf("the word is still there: %v %v", w, err)
	}
	if doc, _, found, err := g.owners.Session(t.Context(), forked); found || err != nil {
		t.Errorf("the record of its last session is still there: %s %v", doc, err)
	}
	for _, key := range []string{"", hushedKey} {
		for _, args := range [][2]string{{"logs", `{"run":"last"}`}, {"logs", `{"run":"last","launcher":true}`}, {"logs", `{"run":"` + forkedRun + `"}`}, {"autopsy", `{"run":"last"}`}, {"autopsy", `{}`},
			{"report", `{"out":"/caller/report","run":"last"}`}, {"status", `{}`}, {"device list", `{"all":true}`}, {"down", `{}`}, {"record", `{"out":"/caller/take"}`}} {
			c := call(args[0], forked, args[1], nil)
			c.DeviceKey = key
			if r := g.try(t, args[0], c); strings.Contains(r.out+r.errText, forkedRun) && !strings.Contains(args[1], forkedRun) ||
				key == "" && (strings.Contains(r.out+r.errText, hushedApp) || strings.Contains(r.out+r.errText, hushedID)) { // the key still opens the others
				t.Errorf("%s %s with the key = %v: %.300q", args[0], args[1], key != "", r.out+r.errText)
			}
		}
	}
}

// A word that is there and is none opens to no key, and says that only the data can be thrown away; which it can.
func TestADamagedWordCanOnlyBeThrownAway(t *testing.T) {
	g := threeDevices(t)
	must(t, os.WriteFile(filepath.Join(g.state, "private", "devices", forked+".json"), []byte(`{"since":"2026-12-0`), 0o600))
	for _, key := range []string{"", hushedKey} {
		c := call("look", forked, `{}`, nil)
		c.DeviceKey = key
		if r := g.try(t, "look", c); !privateRefused(r) || !strings.Contains(r.out, "damaged") || !strings.Contains(r.out, "state clear --all --private") || strings.Contains(r.out, private.KeyEnv) {
			t.Errorf("%.400q", r.out+r.errText)
		}
	}
	if r := g.try(t, "state clear", call("state clear", forked, `{"all":true,"private":true}`, nil)); r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("%.400q", r.out+r.errText)
	}
	if w, err := private.Open(g.state).Word(forked); w != nil || err != nil {
		t.Errorf("%v %v", w, err)
	}
}

// What would put a private device, or what it saved, where no key is asked for is refused with its key too.
func TestTheKeyDoesNotOpenAPrivateDeviceToOthers(t *testing.T) {
	g := threeDevices(t)
	for verb, form := range map[string]string{"state save": smallest(t, "state save"), "up": `{"target":"Demo","exec_host":true}`} {
		c := call(verb, forked, form, nil)
		c.DeviceKey = hushedKey
		before := g.spy.ranCount(verb)
		if r := g.try(t, verb, c); !privateRefused(r) || g.spy.ranCount(verb) != before {
			t.Errorf("%s %s: %.400q", verb, form, r.out+r.errText)
		}
	}
}

// A word that cannot be read shuts every device, and says so in words of its own: nobody is told to throw the data of an ordinary device
// away, and the command that does so throws nothing away.
func TestAWordThatCannotBeReadShutsAndErasesNothing(t *testing.T) {
	g := threeDevices(t)
	kept := filepath.Join(g.state, "appdata", g.own, "com.example.notes", "home")
	must(t, os.MkdirAll(kept, 0o700))
	devices := filepath.Join(g.state, "private", "devices")
	must(t, os.Rename(devices, devices+".away"))
	must(t, os.WriteFile(devices, nil, 0o600)) // no folder: every look fails, for root too
	for _, verb := range lastly(t) {
		r := g.try(t, verb, call(verb, g.own, smallest(t, verb), nil))
		said := r.out + r.errText
		if strings.Contains(said, "forward changes require a direct shell") {
			continue
		}
		if free := service.KeyFree(verb); privateRefused(r) == free || !free && !strings.Contains(said, "could not be read") {
			t.Errorf("%s: refused = %v, want %v, in its own words: %.300q", verb, privateRefused(r), !free, said)
		}
		if strings.Contains(said, "clear --all") || strings.Contains(said, "a private device") {
			t.Errorf("%s calls it a private device, or tells to throw its data away: %.300q", verb, said)
		}
	}
	for _, by := range callers {
		c := call("state clear", g.own, `{"all":true,"private":true}`, nil)
		c.Origin, c.RunOwnerOnly, c.Session = by.origin, by.agent, by.session
		if r := g.try(t, "state clear", c); r.exit == nil || r.exit.Code == 0 || !strings.Contains(r.out+r.errText, "could not be read") {
			t.Errorf("%s: %.300q", by.who, r.out+r.errText)
		}
	}
	if _, err := os.Stat(kept); err != nil {
		t.Errorf("the data of an ordinary device was thrown away: %v", err)
	}
	r := g.try(t, "device list", call("device list", "", `{}`, nil))
	if !strings.Contains(r.out, `"maybe_private":`) || strings.Contains(r.out, `"private":`) {
		t.Errorf("device list does not say what it does not know: %.400q", r.out)
	}
	must(t, os.Remove(devices))
	must(t, os.Rename(devices+".away", devices))
	if r := g.try(t, "status", call("status", g.own, `{}`, nil)); privateRefused(r) {
		t.Errorf("it can be read again, and the device is still shut: %.300q", r.out+r.errText)
	}
}
