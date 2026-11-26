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
	if m.Len() < 76 { // 76 top-level verbs; their sub-forms ("data list") are rows of them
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
	if dec["devices"] == nil || dec["multitouch"] == nil {
		t.Fatal("devices and multitouch must have live schema decoders")
	}
	for _, never := range []string{"forward", "run", "mcp", "setup", "exec", "_supervise", "_evidence", "_scrub", "_read-run", "_shot"} {
		if dec[never] != nil {
			t.Errorf("%s is reachable through the legacy route", never)
		}
	}
}
