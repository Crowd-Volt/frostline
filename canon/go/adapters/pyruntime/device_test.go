package pyruntime

import (
	"slices"
	"testing"

	"frostline/ports"
)

// A setting is one request of the `device` runtime on the device the verb names: the style or the orientation is in the request,
// never a word of the command line, and the step's own name and clock are not in the answer.
func TestADeviceSettingIsOneTypedRequest(t *testing.T) {
	cli := &recorder{answers: []string{`{"ok":true,"cmd":"_runtime","ms":4,"appearance":"dark"}`, `{"ok":true,"appearance":"light"}`,
		`{"ok":true,"device":"portrait","followed":true}`}}
	r := Runtime{CLI: cli}
	as := ports.RunAs{Device: "a-1234abcd", RunOwnerOnly: true}
	doc, err := r.Appearance(t.Context(), as, "dark", "2s")
	if err != nil || string(doc["appearance"]) != `"dark"` || doc["cmd"] != nil || doc["ms"] != nil {
		t.Fatalf("%v %v", doc, err)
	}
	if _, err = r.Appearance(t.Context(), ports.RunAs{Device: "ro6"}, "light", "5"); err != nil {
		t.Fatal(err)
	}
	if doc, err = r.Rotate(t.Context(), as, "portrait"); err != nil || string(doc["followed"]) != "true" {
		t.Fatalf("%v %v", doc, err)
	}
	want := []struct {
		spec   map[string]string
		method string
		argv   []string
	}{
		{map[string]string{"style": `"dark"`, "wait": `"2s"`}, "device.appearance", []string{"--run-owner-only", "--device", "a-1234abcd", "_runtime", "device"}},
		{map[string]string{"style": `"light"`, "wait": `5`}, "device.appearance", []string{"--device", "ro6", "_runtime", "device"}},
		{map[string]string{"orientation": `"portrait"`}, "device.rotate", []string{"--run-owner-only", "--device", "a-1234abcd", "_runtime", "device"}},
	}
	for i, w := range want {
		method, spec := request(t, cli.stdin[i])
		got := map[string]string{}
		for k, v := range spec {
			got[k] = string(v)
		}
		if method != w.method || !slices.Equal(cli.argv[i], w.argv) || len(got) != len(w.spec) {
			t.Errorf("%d: %s %v %v", i, method, got, cli.argv[i])
		}
		for k, v := range w.spec {
			if got[k] != v {
				t.Errorf("%d: %s is %s, want %s", i, k, got[k], v)
			}
		}
	}
}
