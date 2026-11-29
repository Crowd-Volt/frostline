package hostfacts

// REVIEW-1787 probe (goes in canon/go/adapters/hostfacts/): the lock `down` takes is not the lock `up --warm` holds.
//   go test -race -count=1 -run TestProbe1787 -v ./adapters/hostfacts/

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/statelayout"
)

func TestProbe1787DownTakesTheStandbyClaimLockOfTheDevice(t *testing.T) {
	state := t.TempDir() // FROSTLINE_STATE, what main.go hands StandbyClaimer
	for _, dev := range []string{"", "alice1"} {
		dir := filepath.Join(state, "frostline-agent") // frostline_core.STATE: R/frostline-agent, set_device: .../devices/NAME
		if dev != "" {
			dir = filepath.Join(dir, "devices", dev)
		}
		if got := filepath.Dir(statelayout.StandbyClaimLock(state, dev)); got != dir {
			t.Fatalf("the helper names %s, Python's STATE is %s", got, dir)
		}
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
		fd, err := unix.Open(filepath.Join(dir, "standby-claim.lock"), unix.O_RDWR|unix.O_CREAT, 0o600)
		if err != nil {
			t.Fatal(err)
		}
		if lerr := unix.Flock(fd, unix.LOCK_EX); lerr != nil { // an `up --warm` claim in progress (frostline_warm_pool._standby_lock)
			t.Fatal(lerr)
		}
		t0 := time.Now()
		release, err := StandbyClaimer(state)(t.Context(), dev, 300*time.Millisecond)
		t.Logf("device %q: claim held at %s; down's Claim answered after %v: err=%v (Go locked %s)", dev, dir,
			time.Since(t0).Round(time.Millisecond), err, statelayout.StandbyClaimLock(state, dev))
		if release != nil {
			release()
		}
		_ = unix.Close(fd)
		if err == nil {
			t.Errorf("B2: down took its claim lock while up --warm held the device's: the stop does not wait for the claim (device %q)", dev)
		}
	}
}
