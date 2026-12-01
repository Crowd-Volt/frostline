package hostfacts

import (
	"encoding/json"
	"frostline/ports/fake"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func fakeKit(t *testing.T) (kit, state string) {
	t.Helper()
	kit, state = t.TempDir(), t.TempDir()
	tools := filepath.Join(kit, "stack", "tools")
	for path, body := range map[string]string{
		filepath.Join(kit, "stack", "core.json"):         `{"core":{"sha256":"c0ffee"}}`,
		filepath.Join(kit, "stack", "receipt.json"):      `{"release":"canon 9"}`,
		filepath.Join(kit, "KIT-MANIFEST.sha256"):        "manifest\n",
		filepath.Join(tools, "frostline_setup.py"):       "import json\nprint('noise')\nprint(json.dumps({'ready': True}))\n",
		filepath.Join(tools, "frostline_doctor.py"):      "import json, sys, pathlib\nout = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\nout.mkdir(parents=True, exist_ok=True)\n(out / 'doctor.json').write_text(json.dumps({'run': sys.argv[1]}))\n",
		filepath.Join(state, "runs", "r1", "run-sh.log"): "x\n",
	} {
		if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return kit, state
}

func TestReportFactsReadTheKitTheHostAndRunTheKitsOwnTools(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	kit, state := fakeKit(t)
	h := &ReportFacts{Kit: kit, State: state, Python: "python3", Work: &fake.Workspace{Dir: t.TempDir()}}
	facts := h.Facts(t.Context())
	var k map[string]any
	if err := json.Unmarshal(facts.Kit, &k); err != nil {
		t.Fatalf("kit facts %q: %v", facts.Kit, err)
	}
	if k["core_sha256"] != "c0ffee" || k["home"] != kit || k["state"] != state || k["kit_manifest_sha256"] == nil || facts.RecipeSHA == "" || k["recipe_sha256"] != facts.RecipeSHA {
		t.Errorf("kit facts %v", k)
	}
	if receipt, _ := k["receipt"].(map[string]any); receipt["release"] != "canon 9" {
		t.Errorf("receipt %v", k["receipt"])
	}
	var host map[string]any
	if err := json.Unmarshal(facts.Host, &host); err != nil || host["arch"] == nil || host["cpu"] == nil || host["free_disk_gb"] == nil {
		t.Errorf("host facts %s: %v", facts.Host, err)
	}
	if string(facts.Setup) != `{"ready": true}` {
		t.Errorf("setup status %s", facts.Setup)
	}
	if doctor := string(h.Doctor(t.Context(), "r1")); !strings.Contains(doctor, filepath.Join(state, "runs", "r1")) {
		t.Errorf("doctor findings %q", doctor)
	}
	for _, run := range []string{"", "../r1", "r1/x", "nope"} {
		if got := h.Doctor(t.Context(), run); run != "nope" && got != nil {
			t.Errorf("doctor ran for the name %q: %q", run, got)
		}
	}
}

func TestReportFactsDoNotFailWithoutAKit(t *testing.T) {
	t.Parallel()
	h := &ReportFacts{Kit: t.TempDir(), State: t.TempDir()}
	facts := h.Facts(t.Context())
	var setup map[string]string
	if err := json.Unmarshal(facts.Setup, &setup); err != nil || setup["error"] == "" {
		t.Errorf("setup %s", facts.Setup)
	}
	if h.Doctor(t.Context(), "r1") != nil {
		t.Error("a doctor from nowhere")
	}
}
