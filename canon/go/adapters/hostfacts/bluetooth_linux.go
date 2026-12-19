package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The Bluetooth stand-in (`device bluetooth`, runtime/linux-bluetooth/bluetooth_sim.m), a demand job that runs once an app makes a
// Bluetooth manager. The core publishes the radio as "<seq>\n<set|on|off|clear>\n<body>" in bluetoothRadioFile, where it stays
// for a stand-in that starts later, and one notification as "<seq>\n<name hex> <characteristic> <value hex>\n" in
// bluetoothNotifyFile. The stand-in answers in bluetoothStatusFile with one line: "seq=<seq> outcome=<word> state=<word>" and its
// counts, rewritten when they change.
const (
	bluetoothRadioFile  = "bluetooth-radio"
	bluetoothNotifyFile = "bluetooth-notify"
	bluetoothStatusFile = "bluetooth-status"
	bluetoothLineMax    = 384
)

// bluetoothCounts are the status line's count keys after seq, outcome and state, in the order the stand-in writes them.
var bluetoothCounts = [...]string{"peripherals", "clients", "scanning", "connected", "subscribed", "discovered", "reads", "writes", //nolint:gochecknoglobals // a fixed list
	"notifies"}

func (o observer) Bluetooth(ctx context.Context, change string, body []byte, wait time.Duration) (ports.BluetoothState, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return ports.BluetoothState{}, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return askBluetooth(ctx, dir, change, body, wait)
}

// askBluetooth publishes one request in dir (none for "status") and waits up to wait for the stand-in's answer to it. No answer by
// then is Answered false: no stand-in is running yet.
func askBluetooth(ctx context.Context, dir *guest.Directory, change string, body []byte, wait time.Duration) (ports.BluetoothState, error) {
	if change == "status" {
		line, ok := readGuestLine(ctx, dir, bluetoothStatusFile, bluetoothLineMax)
		if !ok {
			return ports.BluetoothState{}, nil
		}
		state, _, _ := parseBluetoothStatus(line) // not the shape: no answer
		return state, nil
	}
	name, payload := bluetoothRadioFile, append([]byte(change+"\n"), body...)
	if change == "notify" {
		name, payload = bluetoothNotifyFile, append(append([]byte(nil), body...), '\n')
	}
	watch, err := dir.Watch()
	if err != nil {
		return ports.BluetoothState{}, ClassifyRead(err)
	}
	defer func() { _ = watch.Close() }()
	seq := uint64(time.Now().UnixNano()) //nolint:gosec // the wall clock in ns is positive until 2262
	// Publish never replaces a name, so the last request goes first; the stand-in sees no file in between and waits for the next
	if err = dir.Remove(ctx, name); err != nil && !guest.IsMissing(err) {
		return ports.BluetoothState{}, ClassifyRead(fmt.Errorf("clear the last Bluetooth request: %w", err))
	}
	if err = dir.Publish(ctx, name, append(fmt.Appendf(nil, "%d\n", seq), payload...)); err != nil {
		return ports.BluetoothState{}, ClassifyRead(fmt.Errorf("publish the Bluetooth request: %w", err))
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for {
		if line, ok := readGuestLine(waitCtx, dir, bluetoothStatusFile, bluetoothLineMax); ok {
			if state, answerSeq, ok := parseBluetoothStatus(line); ok && answerSeq == seq {
				return state, nil
			}
		}
		if err = watch.Wait(waitCtx); err != nil {
			if ctx.Err() == nil && errors.Is(err, context.DeadlineExceeded) {
				if change == "notify" { // a value nobody took is not sent to a stand-in that starts later
					if err = dir.Remove(ctx, name); err != nil && !guest.IsMissing(err) {
						return ports.BluetoothState{}, ClassifyRead(fmt.Errorf("take back the Bluetooth notification: %w", err))
					}
				}
				return ports.BluetoothState{}, nil // no stand-in running: the radio waits in the device for one
			}
			return ports.BluetoothState{}, ClassifyRead(err)
		}
	}
}

// parseBluetoothStatus reads the stand-in's answer. The guest writes it, so any field that is not exactly the shape is no answer;
// even the exact shape is only the device's own report.
func parseBluetoothStatus(line string) (ports.BluetoothState, uint64, bool) {
	fields := strings.Split(line, " ") // one space each: no tab, no run of spaces
	if len(fields) != 3+len(bluetoothCounts) {
		return ports.BluetoothState{}, 0, false
	}
	value := func(i int, key string) (string, bool) {
		return strings.CutPrefix(fields[i], key+"=")
	}
	seqText, seqOK := value(0, "seq")
	outcome, outcomeOK := value(1, "outcome")
	radio, radioOK := value(2, "state")
	if !seqOK || !outcomeOK || !radioOK || !privacyWord.MatchString(outcome) || (radio != "on" && radio != "off" && radio != "none") {
		return ports.BluetoothState{}, 0, false
	}
	seq, ok := canonicalUint(seqText, 64)
	if !ok {
		return ports.BluetoothState{}, 0, false
	}
	var counts [len(bluetoothCounts)]int
	for i, key := range bluetoothCounts {
		text, found := value(3+i, key)
		n, ok := canonicalUint(text, 31)
		if !found || !ok {
			return ports.BluetoothState{}, 0, false
		}
		counts[i] = int(n) //nolint:gosec // canonicalUint took at most 31 bits
	}
	return ports.BluetoothState{Answered: true, Outcome: outcome, Radio: radio, Peripherals: counts[0], Clients: counts[1],
		Scanning: counts[2], Connected: counts[3], Subscribed: counts[4], Discovered: counts[5], Reads: counts[6], Writes: counts[7],
		Notifies: counts[8]}, seq, true
}

// canonicalUint reads a decimal of at most bits bits with no sign and no leading zero.
func canonicalUint(text string, bits int) (uint64, bool) {
	n, err := strconv.ParseUint(text, 10, bits)
	return n, err == nil && strconv.FormatUint(n, 10) == text
}
