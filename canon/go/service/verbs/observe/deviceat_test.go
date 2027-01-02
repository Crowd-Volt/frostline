package observeverbs

import (
	"strconv"
	"strings"
	"testing"

	"frostline/domain/linelook"
)

const atPlan = `{"places":[{"image":"Cart","object":"/b/Cart.o","code":{"words":20,"skip":"000000","sum":"0123456789abcdef"},"symbol":"_$s4Cart3addyyF","offset":64,"frame":29,"vars":[{"n":"sum","e":"9178","t":"Sd"}]}],"times":1}`

func TestTheThreeStepsOfALine(t *testing.T) {
	t.Parallel()
	device := &fakeDevice{answers: map[string]string{
		"line-objects": `{"status":"ok","objects":[["Cart","/build/Cart.o","Cart.swift"]]}`, "line-part": `{"status":"ok"}`, "line-arm": `{"status":"ok"}`,
		"line-take": `{"status":"ok","hits":[{"place":0,"main":true,"thread":"","vars":[{"name":"sum","value":"1.5"}],"callers":[["Cart.add()",true,"$s4Cart3addyyF",64,"Cart"]]}]}`,
	}}
	rig := newRig(device)
	if got := rig.serve(t, "device at", `{"place":"Shop/Cart.swift:9","step":"files"}`); !strings.Contains(got.stdout, `"objects":[["Cart","/build/Cart.o","Cart.swift"]]`) {
		t.Error(got.stdout)
	}
	got := rig.serve(t, "device at", `{"place":"Cart.swift:9","step":"set","places":`+strconv.Quote(atPlan)+`,"times":3}`)
	who := got.str("who")
	if !got.flag("ok") || len(who) < 20 {
		t.Error(got.stdout)
	}
	if got := rig.serve(t, "device at", `{"place":"Cart.swift:9","step":"take","places":"`+who+`","timeout":2}`); !strings.Contains(got.stdout, `"vars":[{"value":"1.5","name":"sum"}],"callers":[["Cart.add()",true,"$s4Cart3addyyF",64,"Cart"]]`) {
		t.Error(got.stdout)
	}
}

func TestPlacesThatAreNoneAreRefused(t *testing.T) {
	t.Parallel()
	for _, bad := range []string{"", "{", `{"places":[]}`, strings.Replace(atPlan, `"9178"`, `"zz"`, 1), strings.Replace(atPlan, `"offset":64`, `"offset":63`, 1), strings.Replace(atPlan, `"frame":29`, `"frame":32`, 1),
		strings.Replace(atPlan, `"offset":64`, `"offset":536870912`, 1), // behind the function: one of these ended the app
		strings.Replace(atPlan, `"t":"Sd"`, `"t":"S\u0001abcd"`, 1), strings.Replace(atPlan, `"frame":29`, `"frame":29,"generics":["91","91","91"]`, 1),
		strings.Replace(atPlan, `"words":20`, `"words":400`, 1), strings.Replace(atPlan, `"sum":"0123456789abcdef"`, `"sum":"01"`, 1)} {
		if got := newRig(&fakeDevice{}).serve(t, "device at", `{"place":"Cart.swift:9","step":"set","places":`+strconv.Quote(bad)+`}`); got.str("error") != "usage" {
			t.Errorf("%s: %s", bad, got.stdout)
		}
	}
	if got := newRig(&fakeDevice{}).serve(t, "device at", `{"place":"Cart.swift:9","step":"set","places":`+strconv.Quote(atPlan)+`,"times":21}`); got.str("error") != "usage" {
		t.Error(got.stdout)
	}
	for status, want := range map[string]string{"busy": "busy", "no-function": "not-found", "other-build": "not-found", "no-place": "device-failed", "unknown-command": "unsupported"} {
		device := &fakeDevice{answers: map[string]string{"line-part": `{"status":"ok"}`, "line-arm": `{"status":"` + status + `"}`}}
		if got := newRig(device).serve(t, "device at", `{"place":"Cart.swift:9","step":"set","places":`+strconv.Quote(atPlan)+`}`); got.str("error") != want {
			t.Errorf("%s: %s", status, got.stdout)
		}
	}
}

func TestPartsAreWholeLetters(t *testing.T) {
	t.Parallel()
	text := strings.Repeat("aü", atPart) + strings.Repeat("x", linelook.VarsMost)
	parts := atParts(text)
	if strings.Join(parts, "") != text || len(parts) != 4 {
		t.Error(len(parts))
	}
	for _, p := range parts {
		if len(p) > atPart || strings.ToValidUTF8(p, "?") != p {
			t.Error("a letter was cut")
		}
	}
}

func TestOnlyTheCallThatSetItTakesWhatWasSeen(t *testing.T) {
	t.Parallel()
	device := &fakeDevice{answers: map[string]string{"line-take": `{"status":"gone"}`}}
	if got := newRig(device).serve(t, "device at", `{"place":"Cart.swift:9","step":"take","places":"ABCDEFGHIJKLMNOPQRSTUVWX","timeout":2}`); got.str("error") != "timeout" {
		t.Error(got.stdout)
	}
	if got := newRig(&fakeDevice{}).serve(t, "device at", `{"place":"Cart.swift:9","step":"take","timeout":2}`); got.str("error") != "usage" {
		t.Error(got.stdout)
	}
}
