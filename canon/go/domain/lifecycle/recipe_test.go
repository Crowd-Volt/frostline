package lifecycle

import "testing"

// A stored recipe drops retired words and the retired scr<NN> form, and keeps the settings around them.
func TestWithoutDiagnosticsDropsRetiredForms(t *testing.T) {
	for in, want := range map[string]string{
		"lean+scr62+uisdark":                "lean+uisdark",
		"scr58":                             "",
		"lean+screenscale.2":                "lean+screenscale.2",
		"commitprobe+lean+logs.lsd":         "lean",
		"lean+scr+scrx1":                    "lean+scr+scrx1",
		"lean+runtime.ios-99.0-99Z99-arm64": "lean", // SEC-3495 A: up --runtime is per launch, never replayed
	} {
		if got := WithoutDiagnostics(in); got != want {
			t.Errorf("WithoutDiagnostics(%q) = %q, want %q", in, got, want)
		}
	}
}
