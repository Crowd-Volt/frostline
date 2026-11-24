package fake

import (
	"errors"
	"reflect"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/ports"
)

func TestInMemoryStoreContract(t *testing.T) {
	StateStoreContract(t, func(_ *testing.T, opts StoreOptions) ports.StateStore {
		return NewStoreWithTombstones(opts.Capacity, opts.Tombstones)
	})
}

// TestScriptedDeviceAndHostPorts ports PortTest.test_scripted_device_and_host_ports.
func TestScriptedDeviceAndHostPorts(t *testing.T) {
	ctx := t.Context()
	obs := domaintest.Observed(170)
	clock := NewClock(110)
	device := NewDevice(clock, []ObserveStep{{Observation: *obs}},
		[]ReceiptStep{{Receipt: domaintest.Receipt()}})
	var _ ports.Device = device
	var handoffPort ports.ServiceHandoff = NewHandoff(device, nil)
	opened, openErr := handoffPort.Open(ctx, "owner", "d1")
	if openErr != nil || opened != ports.Device(device) {
		t.Fatalf("handoff %v %v", opened, openErr)
	}
	plan := domaintest.Plan()
	receipt, injectErr := device.Inject(ctx, &plan, "request", domaintest.Budget())
	if injectErr != nil || receipt != model.ActionReceipt(domaintest.Receipt()) {
		t.Fatalf("inject %v %v", receipt, injectErr)
	}
	if _, err := device.Inject(ctx, &plan, "request", domaintest.Budget()); !errors.Is(err, ErrDuplicateInjection) ||
		device.Duplicates() != 1 || len(device.Injections()) != 1 {
		t.Fatalf("duplicate injection: %v", err)
	}
	var clockPort ports.Clock = clock
	if err := clockPort.WaitUntil(ctx, obs.Sample.At); err != nil {
		t.Fatal(err)
	}
	if err := clockPort.WaitUntil(ctx, domaintest.Receipt().At); err != nil || clock.Now() != obs.Sample.At {
		t.Fatalf("clock went back: %d", clock.Now())
	}
	evidence := ports.EvidenceRequest{Session: domaintest.Session(), AppEpoch: 2,
		Channels: ports.ChannelSet(ports.ChannelPixelDiff), Render: ports.RenderOnDemand}
	if got, err := device.Observe(ctx, evidence, domaintest.Budget()); err != nil || !reflect.DeepEqual(got, *obs) {
		t.Fatalf("observe %#v %v", got, err)
	}
	if err := clock.WaitUntil(ctx, 201); err != nil {
		t.Fatal(err)
	}
	var refused model.CommandError
	if _, err := device.Observe(ctx, evidence, domaintest.Budget()); !errors.As(err, &refused) {
		t.Fatalf("observe past the budget: %v", err)
	}
	if _, err := device.Inject(ctx, &plan, "other", domaintest.Budget()); !errors.As(err, &refused) {
		t.Fatalf("inject past the budget: %v", err)
	}
	var processes ports.ProcessHost = NewProcesses(Exit{Status: 0, Exited: true})
	process, startErr := processes.Start(ctx, domaintest.Session(), []string{"frostline"})
	if startErr != nil {
		t.Fatal(startErr)
	}
	if err := processes.Stop(ctx, domaintest.Session(), process); err != nil {
		t.Fatal(err)
	}
	if status, exited, err := processes.Wait(ctx, domaintest.Session(), process, model.Budget{Deadline: 230}); err != nil ||
		!exited || status != 0 {
		t.Fatalf("wait %d %v %v", status, exited, err)
	}
	var artifacts ports.ArtifactStore = &Artifacts{}
	handle, publishErr := artifacts.Publish(ctx, domaintest.Session(), ports.Artifact{Handle: "image",
		Format: "image/png", MaxBytes: 400})
	if publishErr != nil || handle != "image" {
		t.Fatalf("publish %q %v", handle, publishErr)
	}
}
