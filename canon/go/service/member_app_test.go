package service

import (
	"testing"

	"frostline/api/wire"
)

func TestMemberUploadRegistryNamespace(t *testing.T) {
	decode := SchemaDecoders(catalog(t))["add"]
	for raw, allowed := range map[string]bool{
		`{"source":"/caller/Demo.app"}`:                                true,
		`{"source":"/caller/Demo.app","name":"Demo"}`:                  true,
		`{"source":"/caller/Demo.app","name":"alice/Demo"}`:            true,
		`{"source":"/caller/Demo.app","name":"bob/Demo"}`:              false,
		`{"source":"/caller/Demo.app","name":"al/Demo"}`:               false,
		`{"source":"/caller/Demo.app","name":"Alice/Demo"}`:            false,
		`{"source":"/caller/Demo.app","name":"alicex/Demo"}`:           false,
		`{"source":"/caller/Demo.app","shared":true}`:                  false,
		`{"source":"/caller/Demo.app","name":"bob/Demo","force":true}`: false,
	} {
		t.Run(raw, func(t *testing.T) {
			args, err := decode([]byte(raw))
			if err != nil {
				t.Fatal(err)
			}
			if err = checkMemberAddNamespace(args, "alice"); (err == nil) != allowed {
				t.Fatalf("allowed = %t, want %t: %v", err == nil, allowed, err)
			}
		})
	}
}

func TestMemberUploadNamespaceRejectsMissingIdentityAndWrongArgs(t *testing.T) {
	cat := catalog(t)
	add, err := SchemaDecoder(cat, "add")([]byte(`{"source":"/caller/Demo.app"}`))
	if err != nil {
		t.Fatal(err)
	}
	up, err := SchemaDecoder(cat, "up")([]byte(`{"target":"Demo"}`))
	if err != nil {
		t.Fatal(err)
	}
	if checkMemberAddNamespace(add, "") == nil || checkMemberAddNamespace(add, "demo.app") == nil ||
		checkMemberAddNamespace(nil, "alice") == nil || checkMemberAddNamespace(up, "alice") == nil {
		t.Fatal("allowed an invalid member upload identity or argument type")
	}
}

func TestLocalAppLaunchBindings(t *testing.T) {
	cat := catalog(t)
	for name, tc := range map[string]struct {
		verb    string
		raw     string
		slot    wire.SlotName
		allowed bool
	}{
		"registry":             {verb: "up", raw: `{"target":"alice/Demo"}`, allowed: true},
		"up target":            {verb: "up", raw: `{"target":"/caller/Démo.app"}`, slot: "target", allowed: true},
		"up app":               {verb: "up", raw: `{"app":"/caller/Demo.app"}`, slot: "app", allowed: true},
		"relaunch":             {verb: "relaunch", raw: `{"app":"/caller/Demo.app"}`, slot: "app", allowed: true},
		"wrong slot":           {verb: "up", raw: `{"target":"/caller/Demo.app"}`, slot: "app"},
		"missing fd":           {verb: "up", raw: `{"target":"/caller/Demo.app"}`},
		"relative path":        {verb: "up", raw: `{"app":"../Demo.app"}`},
		"archive for name":     {verb: "up", raw: `{"app":"Demo"}`, slot: "app"},
		"two selections":       {verb: "up", raw: `{"app":"/caller/Demo.app","target":"Demo"}`, slot: "app"},
		"noncanonical path":    {verb: "up", raw: `{"app":"/caller/../Demo.app"}`, slot: "app"},
		"unexpected extension": {verb: "up", raw: `{"app":"/caller/Demo.ipa"}`, slot: "app"},
	} {
		t.Run(name, func(t *testing.T) {
			args, err := SchemaDecoder(cat, tc.verb)([]byte(tc.raw))
			if err != nil {
				t.Fatal(err)
			}
			var specs []wire.FDSpec
			if tc.slot != "" {
				specs = []wire.FDSpec{{Name: tc.slot, Kind: wire.FDInDir}}
			}
			if err := checkLaunchAppBinding(args, specs); (err == nil) != tc.allowed {
				t.Fatalf("allowed = %t, want %t: %v", err == nil, tc.allowed, err)
			}
		})
	}
}
