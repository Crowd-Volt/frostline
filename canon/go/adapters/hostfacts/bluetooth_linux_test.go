package hostfacts

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const bluetoothGood = "seq=1796907538817000000 outcome=done state=on peripherals=2 clients=1 scanning=1 connected=1 subscribed=2 " +
	"discovered=3 reads=4 writes=5 notifies=6"

// The stand-in writes the status line, and the guest can write any file in its frames folder: only the exact shape is an answer.
func TestBluetoothStatusReadsOnlyTheStandInsExactLine(t *testing.T) {
	t.Parallel()
	good, seq, ok := parseBluetoothStatus(bluetoothGood)
	if !ok || seq != 1796907538817000000 || !good.Answered || good.Outcome != "done" || good.Radio != "on" || good.Peripherals != 2 ||
		good.Clients != 1 || good.Scanning != 1 || good.Connected != 1 || good.Subscribed != 2 || good.Discovered != 3 ||
		good.Reads != 4 || good.Writes != 5 || good.Notifies != 6 {
		t.Fatalf("good line: %+v %d %v", good, seq, ok)
	}
	if none, _, ok := parseBluetoothStatus(strings.Replace(bluetoothGood, "state=on", "state=none", 1)); !ok || none.Radio != "none" {
		t.Fatalf("state none: %+v %v", none, ok)
	}
	for _, line := range []string{
		"", "seq=7 outcome=done state=on", strings.Replace(bluetoothGood, "state=on", "state=up", 1),
		strings.Replace(bluetoothGood, "outcome=done", "outcome=Done", 1), strings.Replace(bluetoothGood, "outcome=done", "outcome=../x", 1),
		strings.Replace(bluetoothGood, "seq=1796907538817000000", "seq=01", 1), strings.Replace(bluetoothGood, "seq=1796907538817000000", "seq=+7", 1),
		strings.Replace(bluetoothGood, "reads=4", "reads=-4", 1), strings.Replace(bluetoothGood, "reads=4", "reads=04", 1),
		strings.Replace(bluetoothGood, "reads=4", "reads=4294967296", 1), strings.Replace(bluetoothGood, "reads=4", "writes=4", 1),
		strings.Replace(bluetoothGood, " clients", "  clients", 1), strings.Replace(bluetoothGood, " clients", "\tclients", 1),
		bluetoothGood + " extra=1", bluetoothGood + "\r", "outcome=done seq=7" + strings.TrimPrefix(bluetoothGood, "seq=1796907538817000000 outcome=done"),
	} {
		if got, _, ok := parseBluetoothStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakeBluetoothStandIn answers each new request in frames as bluetooth_sim.m does, until the test ends; each request it read goes
// on the channel it returns, as "<file>:<content>".
func fakeBluetoothStandIn(t *testing.T, frames, outcome string) <-chan string {
	t.Helper()
	done, stopped := make(chan struct{}), make(chan struct{})
	t.Cleanup(func() { close(done); <-stopped }) // joined: nothing of it runs after the test (a t.Error then panics under -race)
	got := make(chan string, 8)
	go func() {
		defer close(stopped)
		seen := map[string]string{}
		for {
			select {
			case <-done:
				return
			case <-time.After(5 * time.Millisecond):
			}
			for _, name := range []string{bluetoothRadioFile, bluetoothNotifyFile} {
				raw, err := os.ReadFile(filepath.Join(frames, name)) //nolint:gosec // a test folder
				if err != nil || string(raw) == seen[name] {
					continue
				}
				seen[name] = string(raw)
				select {
				case got <- name + ":" + seen[name]:
				case <-done:
					return
				}
				seq, _, _ := strings.Cut(seen[name], "\n")
				line := strings.Replace(bluetoothGood, "seq=1796907538817000000 outcome=done", "seq="+seq+" outcome="+outcome, 1) + "\n"
				stage := filepath.Join(frames, ".bluetooth")
				if os.WriteFile(stage, []byte(line), 0o600) == nil {
					_ = os.Rename(stage, filepath.Join(frames, bluetoothStatusFile))
				}
			}
		}
	}()
	return got
}

// The radio and a notification go to their own files, each answered under its own seq; status publishes nothing and reads the
// last answer.
func TestBluetoothRequestsGoToTheirFilesAndTakeOnlyTheirOwnAnswer(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sent := fakeBluetoothStandIn(t, frames, "done")
	set, err := askBluetooth(t.Context(), dir, "set", []byte(`[{"name":"Heart"}]`), 5*time.Second)
	if err != nil || !set.Answered || set.Outcome != "done" || set.Radio != "on" {
		t.Fatalf("set: %+v %v", set, err)
	}
	notify, err := askBluetooth(t.Context(), dir, "notify", []byte("4865617274 2A37 0048"), 5*time.Second)
	if err != nil || !notify.Answered || notify.Outcome != "done" {
		t.Fatalf("notify: %+v %v", notify, err)
	}
	first, second := <-sent, <-sent
	if seq, rest, _ := strings.Cut(strings.TrimPrefix(first, bluetoothRadioFile+":"), "\n"); !strings.HasPrefix(first, bluetoothRadioFile+":") ||
		!canonicalSeq(seq) || rest != "set\n[{\"name\":\"Heart\"}]" {
		t.Fatalf("radio request %q", first)
	}
	if seq, rest, _ := strings.Cut(strings.TrimPrefix(second, bluetoothNotifyFile+":"), "\n"); !strings.HasPrefix(second, bluetoothNotifyFile+":") ||
		!canonicalSeq(seq) || rest != "4865617274 2A37 0048\n" {
		t.Fatalf("notify request %q", second)
	}
	status, err := askBluetooth(t.Context(), dir, "status", nil, time.Second)
	if err != nil || !status.Answered || status.Reads != 4 {
		t.Fatalf("status: %+v %v", status, err)
	}
	select {
	case extra := <-sent:
		t.Fatalf("status published %q", extra)
	case <-time.After(50 * time.Millisecond):
	}
}

func canonicalSeq(text string) bool {
	_, ok := canonicalUint(text, 64)
	return ok
}

// With no stand-in running (no app made a Bluetooth manager), the radio stays in the device for the one that starts later and the
// request is Answered false, not an error; an answer under another seq is not taken.
func TestBluetoothRadioWaitsInTheDeviceWhenNoStandInRuns(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	stale := strings.Replace(bluetoothGood, "seq=1796907538817000000", "seq=7", 1) + "\n"
	if err := os.WriteFile(filepath.Join(frames, bluetoothStatusFile), []byte(stale), 0o600); err != nil {
		t.Fatal(err)
	}
	state, err := askBluetooth(t.Context(), dir, "set", []byte(`[]`), 100*time.Millisecond)
	if err != nil || state.Answered {
		t.Fatalf("no stand-in: %+v %v, want unanswered and no error", state, err)
	}
	raw, err := os.ReadFile(filepath.Join(frames, bluetoothRadioFile)) //nolint:gosec // a test folder
	if err != nil || !strings.HasSuffix(string(raw), "\nset\n[]") {
		t.Fatalf("the radio left in the device: %q %v", raw, err)
	}
	notified, err := askBluetooth(t.Context(), dir, "notify", []byte("4865617274 2A37 0050"), 100*time.Millisecond)
	if err != nil || notified.Answered {
		t.Fatalf("notify with no stand-in: %+v %v, want unanswered and no error", notified, err)
	}
	if _, err := os.Lstat(filepath.Join(frames, bluetoothNotifyFile)); !os.IsNotExist(err) {
		t.Fatalf("a notification nobody took stays for a later stand-in: %v", err)
	}
	empty, _ := sceneFrames(t)
	if none, err := askBluetooth(t.Context(), empty, "status", nil, time.Second); err != nil || none.Answered {
		t.Fatalf("status with no answer file: %+v %v", none, err)
	}
}

// What the guest can put at bluetooth-status: a link (to a host file with the exact line) and a folder are no answer, and an
// over-long file is not read past the cap.
func TestNoPlantAtBluetoothStatusIsAnAnswer(t *testing.T) {
	t.Parallel()
	outside := t.TempDir()
	target := filepath.Join(outside, "status")
	if err := os.WriteFile(target, []byte(bluetoothGood+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	plants := map[string]func(path string) error{
		"a link to a host file": func(path string) error { return os.Symlink(target, path) },
		"a folder":              func(path string) error { return os.Mkdir(path, 0o700) },
		"an over-long line": func(path string) error {
			return os.WriteFile(path, []byte(bluetoothGood+strings.Repeat(" x=1", bluetoothLineMax)+"\n"), 0o600)
		},
	}
	for name, plant := range plants {
		dir, frames := sceneFrames(t)
		if err := plant(filepath.Join(frames, bluetoothStatusFile)); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if state, err := askBluetooth(t.Context(), dir, "status", nil, time.Second); err != nil || state.Answered {
			t.Errorf("%s: %+v %v", name, state, fmt.Errorf("want no answer: %w", err))
		}
	}
}
