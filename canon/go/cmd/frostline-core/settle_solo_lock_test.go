package main

// REVIEW-1810b B1b: a call that names no device (single-user box, root, the service user) must hold the settle lock in the solo
// folder the Python CLI reads, not look for a devices/-UID folder that does not exist.

import (
	"context"
	"encoding/json"
	"log/slog"
	"maps"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/api/local"
	"frostline/internal/statelayout"
	"frostline/service"
	"frostline/service/calllog"
)

func TestASwipeNamingNoDeviceHoldsTheSoloSettleLock(t *testing.T) {
	gate := make(chan struct{})
	defer close(gate)
	swipe := func(_ context.Context, c *service.Request) (service.Reply, error) {
		c.Track(func(ctx context.Context) *service.Tail {
			select {
			case <-gate:
			case <-ctx.Done():
			}
			return nil
		})
		_, _ = c.Stdout.Write([]byte(`{"ok":true,"settled":false}` + "\n"))
		return service.Reply{Result: json.RawMessage(`{"ok":true,"settled":false}`)}, nil
	}
	natives, err := service.NewNatives(service.Native{Name: "swipe", Handle: swipe, Repeat: service.Journaled, Gate: service.GrantRequired})
	must(t, err)
	uid, _, _ := me(t)
	cat := catalog()
	verbs, err := service.ManifestFromSchema(cat)
	must(t, err)
	keep, err := service.ParseEnvKeep([]byte(`["NO_COLOR"]`))
	must(t, err)
	decoders := service.SchemaDecoders(cat)
	maps.Copy(decoders, service.NativeDecoders(cat))
	state := t.TempDir()
	solo := statelayout.DeviceRoot(state, "")
	named := statelayout.DeviceRoot(state, "d1")
	must(t, os.MkdirAll(named, 0o700))
	srv, err := service.NewServer(&service.Config{Admission: local.NewAdmission(local.StaticPolicy(local.Policy{SvcUID: uid}), local.SystemAccounts()),
		Facts: hostfacts.Host{State: state}, Reads: newStatusDeps("", state, hostfacts.Host{State: state}, testOwners(t)), Verbs: verbs, Decoders: decoders, EnvKeep: keep, Natives: natives,
		CallLog: calllog.New(&walkRuns{}), Log: slog.New(slog.NewTextHandler(&lockedBuffer{}, nil)), SettleHold: hostfacts.SettleHolder(state)})
	if err != nil || srv == nil {
		t.Fatal(err)
	}
	sock := shortSocket(t)
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: sock, Net: "unix"})
	must(t, err)
	must(t, local.PassSenders(l))
	must(t, srv.Step(service.EvOpened))
	must(t, srv.Step(service.EvProbed))
	go func() { _ = srv.Serve(l) }()
	t.Cleanup(func() { srv.Stop(); _ = l.Close() })

	locks := func(dir string) []string {
		found, _ := filepath.Glob(filepath.Join(dir, statelayout.SettleHoldPrefix+"*"))
		return found
	}
	r := answered(t, sock, call("swipe", "d1", swipeArgs, nil))
	t.Logf("swipe --device d1: exit %d; lock files in devices/d1: %d", r.exit.Code, len(locks(named)))
	r = answered(t, sock, call("swipe", "", swipeArgs, nil))
	time.Sleep(50 * time.Millisecond)
	all, _ := filepath.Glob(filepath.Join(state, "frostline-agent", "*", "*", statelayout.SettleHoldPrefix+"*"))
	t.Logf("swipe (no device, solo): exit %d; lock files in the solo folder %s: %d; anywhere under devices/: %v", r.exit.Code, solo, len(locks(solo)), all)
	if len(locks(solo)) == 0 {
		t.Errorf("a call that names no device leaves no settle lock where the Python CLI's solo STATE looks: ocr/motion/frame after it do not wait")
	}
}
