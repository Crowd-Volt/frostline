package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func selfPin(t *testing.T) string {
	f, err := os.Open("/proc/self/exe")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	_, _ = io.Copy(h, f)
	return hex.EncodeToString(h.Sum(nil))
}

func runPlan(t *testing.T, plan map[string]any, pin string) (int, string) {
	dir := t.TempDir()
	b, _ := json.Marshal(plan)
	_ = os.WriteFile(filepath.Join(dir, "launch.json"), b, 0o644)
	old, _ := os.Getwd()
	_ = os.Chdir(dir)
	defer func() { _ = os.Chdir(old) }()
	rc := launchWorkerMain([]string{"--sha256", pin})
	c, _ := os.ReadFile(filepath.Join(dir, "completion.json"))
	return rc, string(c)
}

func TestLaunchWorkerCompletion(t *testing.T) {
	root := t.TempDir()
	plan := map[string]any{"kind": "frostline-installed-launch", "timeout": 30, "output_root": root,
		"argv": []string{"sh", "-c", "echo " + root + "/demoapp-launch/r/RUN1; echo other; exit 3"},
		"env":  map[string]string{"PATH": "/usr/bin:/bin"}}
	rc, c := runPlan(t, plan, selfPin(t))
	want := "{\n  \"kind\": \"frostline-installed-launch\",\n  \"actual_native_exit\": 3,\n  \"app_run\": \"" + root + "/demoapp-launch/r/RUN1\"\n}\n"
	if rc != 0 || c != want {
		t.Fatalf("rc %d completion %q want %q", rc, c, want)
	}
}

func TestLaunchWorkerTimeoutKillsGroup(t *testing.T) {
	plan := map[string]any{"kind": "k", "timeout": 0.3, "output_root": "/nonexistent",
		"argv": []string{"sh", "-c", "sleep 30 & sleep 30"}, "env": map[string]string{"PATH": "/usr/bin:/bin"}}
	rc, c := runPlan(t, plan, selfPin(t))
	if rc != 0 || !strings.Contains(c, "\"actual_native_exit\": -9") || !strings.Contains(c, "\"app_run\": null") {
		t.Fatalf("rc %d completion %q", rc, c)
	}
}

func TestLaunchWorkerRefusals(t *testing.T) {
	plan := map[string]any{"kind": "k", "timeout": 5, "output_root": "/x", "argv": []string{"true"}, "env": map[string]string{"PATH": "/usr/bin:/bin"}}
	if rc, c := runPlan(t, plan, strings.Repeat("0", 64)); rc != 2 || c != "" {
		t.Fatalf("a wrong pin ran the plan: rc %d %q", rc, c)
	}
	plan["flmsl"] = map[string]any{"msl_dir": "/x"}
	if rc, c := runPlan(t, plan, selfPin(t)); rc != 2 || c != "" {
		t.Fatalf("an MSL plan ran without its Python service: rc %d %q", rc, c)
	}
}

func TestPyJSON(t *testing.T) {
	got := string(pyJSON([]string{"a", "b", "c"}, []any{"x<y", 1, nil}, false))
	if got != `{"a": "x<y", "b": 1, "c": null}` {
		t.Fatal(got)
	}
}
