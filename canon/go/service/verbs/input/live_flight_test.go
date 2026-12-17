package inputverbs

import (
	"context"
	"testing"
	"time"

	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
	"frostline/service/journal"
	tapservice "frostline/service/tap"
)

// liveHarness is a Live whose lines run through a real runner to the device wrap makes of a fake one (its receipt names plan),
// on a device session at scale, with typist's files.
func liveHarness(t *testing.T, scale model.TimeScale, plan model.PlanID, wrap func(*fake.Device) ports.Device, typist ports.Typist) *Live {
	t.Helper()
	snap := domaintest.Snapshot()
	snap.TimeScale = scale
	store := fake.NewStore(0)
	if swapped, err := store.CompareAndSwap(t.Context(), nil, &snap); !swapped || err != nil {
		t.Fatalf("seed device: %v, %v", swapped, err)
	}
	clock := fake.NewClock(100)
	receipt := domaintest.Receipt()
	receipt.RequestID = "c/live-1"
	receipt.InjectorPlan = plan
	device := wrap(fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: receipt}}))
	target := func(context.Context, *service.Request) (Device, error) {
		return Device{Send: func(steps []byte, _ time.Duration, salt []byte) (ports.Device, string) {
			return device, tapservice.Digest(steps, salt)
		}, Call: tapservice.Call{Owner: snap.Owner, Snapshot: snap, Budget: model.Budget{Deadline: 1e12}, Mode: model.ModeControl,
			Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait},
			Recheck:  func(context.Context) error { return nil }, Render: ports.NoRender}}, nil
	}
	open := func(context.Context, model.DeviceID) (ports.Typist, error) { return typist, nil }
	return &Live{verbs: New(tapservice.New(journal.New(store, clock), clock), target, nil, nil).WithTyping(Typing{Open: open})}
}

// heldInject is a device whose injection waits until released: the line is still playing.
type heldInject struct {
	*fake.Device
	playing, release chan struct{}
}

func (d *heldInject) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID, b model.Budget) (model.ActionReceipt, error) {
	close(d.playing)
	<-d.release
	return d.Device.Inject(ctx, plan, id, b)
}

// heldForget is a typist whose removal of a plan's files waits until released.
type heldForget struct {
	ports.Typist
	forgetting, release chan struct{}
	forgot              []model.PlanID
}

func (f *heldForget) ForgetPlan(_ context.Context, plan model.PlanID) {
	f.forgot = append(f.forgot, plan)
	close(f.forgetting)
	<-f.release
}
func (f *heldForget) Close() {}

// SEC-3350 T-gap 3: a live line is in flight, so a take or give-back waits for it, for as long as it plays, and no longer: a
// typed plan whose number is known ends its flight before its files are removed; one whose number is not known (a sweep of
// every plan) stays in flight until the sweep is done, so it never takes the next person's plan.
func TestALiveLineIsInFlightUntilItHasPlayed(t *testing.T) {
	for _, tc := range []struct {
		name string
		in   liveInput
		plan model.PlanID
	}{
		{"a tap", liveInput{Kind: "tap", X: ptr(10), Y: ptr(20)}, 0},
		{"a key, its plan known", liveInput{Kind: "key", Name: "return"}, 7},
		{"a key, its plan not known", liveInput{Kind: "key", Name: "return"}, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx := t.Context()
			device := &heldInject{playing: make(chan struct{}), release: make(chan struct{})}
			typist := &heldForget{forgetting: make(chan struct{}), release: make(chan struct{})}
			h := liveHarness(t, 8, tc.plan, func(d *fake.Device) ports.Device { device.Device = d; return device }, typist)
			people := &service.Holds{}
			people.Hold("b", "L1", time.Minute)
			in := tc.in
			in.Owner = "L1"
			var pin model.SessionKey
			sent := make(chan error, 1)
			go func() {
				sent <- h.send(ctx, Request{Call: &service.Request{Device: "b", RequestID: "c", People: people}}, &in, 1, &pin)
			}()
			landed := func() bool {
				short, cancel := context.WithTimeout(ctx, 50*time.Millisecond)
				defer cancel()
				return people.Landed(short, "b", "")
			}
			select {
			case <-device.playing:
			case err := <-sent:
				t.Fatalf("the line never played: %v", err)
			case <-typist.forgetting:
				close(typist.release)
				t.Fatalf("the line never played: %v", <-sent)
			}
			if landed() {
				t.Fatal("a give-back would answer while the line is still playing")
			}
			close(device.release)
			if in.Kind == "tap" {
				if err := <-sent; err != nil {
					t.Fatal(err)
				}
			} else {
				<-typist.forgetting
				if got := landed(); got != (tc.plan != 0) {
					t.Fatalf("while plan %d's files are removed, landed = %v", tc.plan, got)
				}
				close(typist.release)
				if err := <-sent; err != nil {
					t.Fatal(err)
				}
				if len(typist.forgot) != 1 || typist.forgot[0] != tc.plan {
					t.Fatalf("forgot %v, want plan %d", typist.forgot, tc.plan)
				}
			}
			if !landed() {
				t.Fatal("the line ended and is still in flight")
			}
		})
	}
}

// SEC-3350 N1f: a touch that plays exactly livePlayMax goes; at twice the time scale it is refused.
func TestALiveTouchOfExactlyThePlayLimitGoes(t *testing.T) {
	limit := float64(livePlayMax.Milliseconds())
	for _, tc := range []struct {
		scale model.TimeScale
		goes  bool
	}{{1, true}, {2, false}} {
		h := liveHarness(t, tc.scale, 0, func(d *fake.Device) ports.Device { return d }, &forgetTypist{})
		in := &liveInput{Kind: "touch", Fingers: [][][3]float64{{{0, 10, 10}, {limit, 10, 10}}}}
		var pin model.SessionKey
		err := h.send(t.Context(), Request{Call: &service.Request{Device: "b", RequestID: "c"}}, in, 1, &pin)
		if (err == nil) != tc.goes {
			t.Fatalf("a %v ms touch at time scale %d: %v", limit, tc.scale, err)
		}
	}
}
