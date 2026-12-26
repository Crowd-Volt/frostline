package observeverbs

import (
	"errors"
	"slices"
	"syscall"
	"testing"

	"frostline/ports"
)

const lockAnswer = `{"status":"ok","locked":1}`

// lockDevice is a device whose observer has the lock path and whose app names its key window once it is back.
func lockDevice() *fakeDevice {
	return toolDevice(map[string]string{"lockstate": lockAnswer, "window-context": `{"status":"ok","context":3939755087}`})
}

// A lock tells the app first, then sends it to the background and records the lock; while it holds, Home, the return and a
// second lock change nothing, and an unlock tells the app and brings it back.
func TestLockTellsTheAppThenHoldsItUntilUnlock(t *testing.T) {
	t.Parallel()
	device := lockDevice()
	rig := newRig(device)
	got := rig.serve(t, "device lock", `{}`)
	if !got.flag("ok") || !got.flag("locked") || !got.flag("background") || got.str("next") != "frostline --device d1 device unlock" || got.code != 0 {
		t.Fatalf("lock: %s", got.stdout)
	}
	if !slices.Equal(device.asked, []string{"lockstate 1"}) || !slices.Equal(device.scenes, []bool{false}) || device.hold != ports.SceneLocked ||
		!device.lockShown {
		t.Fatalf("asked %v, scenes %v, hold %v", device.asked, device.scenes, device.hold)
	}
	if again := rig.serve(t, "device lock", `{}`); !again.flag("ok") || !again.flag("already") || len(device.asked) != 1 {
		t.Fatalf("second lock: %s (asked %v)", again.stdout, device.asked)
	}
	for _, verb := range []string{"device home", "device foreground"} {
		refused := rig.serve(t, verb, `{}`)
		if refused.flag("ok") || refused.str("why") != "locked" || refused.str("next") != "frostline --device d1 device unlock" {
			t.Fatalf("%s while locked: %s", verb, refused.stdout)
		}
	}
	if len(device.scenes) != 1 {
		t.Fatalf("scene requests while locked: %v", device.scenes)
	}
	device.presented = []ports.Presented{{Count: 4}, {Count: 5}}
	back := rig.serve(t, "device unlock", `{}`)
	if !back.flag("ok") || back.flag("locked") || !back.flag("foreground") || !back.flag("frame_returned") || back.code != 0 {
		t.Fatalf("unlock: %s", back.stdout)
	}
	if !slices.Equal(device.asked, []string{"lockstate 1", "lockstate 0", "window-context "}) || !slices.Equal(device.scenes, []bool{false, true}) ||
		device.hold != ports.SceneShown {
		t.Fatalf("asked %v, scenes %v, hold %v", device.asked, device.scenes, device.hold)
	}
	if again := rig.serve(t, "device unlock", `{}`); !again.flag("ok") || !again.flag("already") || len(device.asked) != 3 {
		t.Fatalf("unlock of an unlocked device: %s (asked %v)", again.stdout, device.asked)
	}
}

// Locked from `device home`, an unlock goes back to where the lock found the app: the background.
func TestALockFromHomeUnlocksToHome(t *testing.T) {
	t.Parallel()
	device := lockDevice()
	device.hold = ports.SceneHome
	rig := newRig(device)
	if got := rig.serve(t, "device lock", `{}`); !got.flag("locked") || len(device.scenes) != 0 || device.hold != ports.SceneLocked {
		t.Fatalf("lock from home: %s (scenes %v)", got.stdout, device.scenes)
	}
	back := rig.serve(t, "device unlock", `{}`)
	if !back.flag("ok") || !back.flag("background") || back.flag("foreground") || back.str("next") != "frostline --device d1 device foreground" ||
		len(device.scenes) != 0 || device.hold != ports.SceneHome {
		t.Fatalf("unlock to home: %s (scenes %v, hold %v)", back.stdout, device.scenes, device.hold)
	}
}

// A kit whose observer has no lock path refuses before the scene moves; a scene the host refuses tells the app the lock is over.
func TestALockThatCannotHoldLeavesTheAppAsItWas(t *testing.T) {
	t.Parallel()
	old := toolDevice(map[string]string{"lockstate": `{"status":"unknown-verb"}`})
	got := newRig(old).serve(t, "device lock", `{}`)
	if got.flag("ok") || got.str("error") != "unsupported" || len(old.scenes) != 0 || old.hold != ports.SceneShown {
		t.Fatalf("old kit: %s (scenes %v)", got.stdout, old.scenes)
	}
	refused := lockDevice()
	refused.errno = int(syscall.EAGAIN)
	got = newRig(refused).serve(t, "device lock", `{}`)
	if got.flag("ok") || !slices.Equal(refused.asked, []string{"lockstate 1", "lockstate 0"}) || refused.hold == ports.SceneLocked {
		t.Fatalf("refused scene: %s (asked %v, hold %v)", got.stdout, refused.asked, refused.hold)
	}
}

// A lock whose record cannot be written tells the app the lock is over again (SEC F1): no record holds it, so nothing would
// ever unlock it, and the device does not read as locked.
func TestALockThatCannotBeRecordedTellsTheAppItIsOver(t *testing.T) {
	t.Parallel()
	device := lockDevice()
	device.lockErr = errors.New("publish the lock record: no space left on device")
	got := newRig(device).serve(t, "device lock", `{}`)
	if got.flag("ok") || got.str("error") != "device-failed" || got.str("next") != "frostline --device d1 device foreground" {
		t.Fatalf("lock: %s", got.stdout)
	}
	if !slices.Equal(device.asked, []string{"lockstate 1", "lockstate 0"}) || device.hold == ports.SceneLocked {
		t.Fatalf("asked %v, hold %v", device.asked, device.hold)
	}
}
