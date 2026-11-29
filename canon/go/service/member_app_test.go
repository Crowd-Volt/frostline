package service

import (
	"testing"

	"frostline/api/wire"
)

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
		"installed path":       {verb: "up", raw: `{"target":"/var/lib/frostline/apps/alice/Demo.app"}`, allowed: true},
		"installed app path":   {verb: "up", raw: `{"app":"/var/lib/frostline/apps/Demo.app"}`, allowed: true},
		"relaunch installed":   {verb: "relaunch", raw: `{"app":"/var/lib/frostline/apps/alice/Demo.app"}`, allowed: true},
		"noncanonical no fd":   {verb: "up", raw: `{"target":"/caller/../Demo.app"}`},
		"extension no fd":      {verb: "up", raw: `{"app":"/caller/Demo"}`},
		"home path no fd":      {verb: "up", raw: `{"target":"~/Demo.app"}`},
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
