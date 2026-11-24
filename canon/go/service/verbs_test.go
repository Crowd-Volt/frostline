package service

import (
	"testing"
)

func TestManifestAndAllowlistFromTheCompiledSchema(t *testing.T) {
	cat := catalog(t)
	m, err := ManifestFromSchema(cat)
	if err != nil {
		t.Fatal(err)
	}
	if m.Len() < 80 { // 85 top-level verbs; their sub-forms ("data list") are rows of them
		t.Fatalf("%d verbs", m.Len())
	}
	tap, ok := m.Lookup("tap")
	if !ok || tap.Impl != ImplLegacy || tap.Guard.DeviceGate != "owner" {
		t.Fatalf("%+v", tap)
	}
	if v, ok := m.Lookup("stop"); !ok || v.Name != "down" {
		t.Fatal("alias stop")
	}
	keep, err := EnvKeepFromSchema(cat.EnvKeep)
	if err != nil || !keep.Allowed("FROSTLINE_OUTPUT") || keep.Allowed("SUDO_USER") {
		t.Fatal(err)
	}
	dec := SchemaDecoders(cat)
	if len(dec) != len(LegacyVerbs()) {
		t.Fatalf("decoders %d, legacy verbs %d", len(dec), len(LegacyVerbs()))
	}
	for _, never := range []string{"forward", "run", "mcp", "setup", "exec", "_supervise"} {
		if dec[never] != nil {
			t.Errorf("%s is reachable through the legacy route", never)
		}
	}
}
