package main

// clock-hold PAGE CONTROL LOCK NOTE: run.py's TimePage.start_warden starts it beside a phone's runner, with the time page, the
// frame-step control page (-1: none) and a second open of the time page as descriptors, and the folder for its note ("": none).
// It waits for the runner's lock on the page. The kernel drops that lock however the runner ends, and then this process gives
// a held clock and a parked display back by itself: until it has written, every process of the phone stands still. The page's
// layout is run.py's (TimePage); TimePage.WARDEN is the same work in Python, for a kit without this helper.

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strconv"
	"syscall"
	"unsafe"
)

const (
	pageMagic = 0x3247415053544632
	pagePend  = 16 // two words: MONOTONIC, REALTIME
	pageSlot  = 40 // two slots of five words: n, h_mono, a_mono, h_real, a_real
	pageWords = 5

	ctlReq, ctlTake, ctlBound, ctlGateNS, ctlGateSeq, ctlLiveN = 8, 12, 16, 24, 32, 40

	clockNote = "frostline-time-page.warden.json"
)

func clockHoldMain(args []string) int {
	if len(args) != 4 {
		return usage()
	}
	var fd [3]int
	for i := range fd {
		n, err := strconv.Atoi(args[i])
		if err != nil {
			return usage()
		}
		fd[i] = n
	}
	for {
		err := syscall.Flock(fd[2], syscall.LOCK_EX)
		if err == nil {
			break
		}
		if !errors.Is(err, syscall.EINTR) {
			logf("clock-hold: %v", err)
			return 1
		}
	}
	out := map[string]any{}
	if err := giveBack(fd[0], fd[1], out); err != nil {
		out["error"] = err.Error()
	}
	if len(out) > 0 && args[3] != "" {
		out["runner"], out["t_ns"] = "gone", clockNS(0)
		if err := writeClockNote(args[3], out); err != nil {
			logf("clock-hold: no note: %v", err)
		}
	}
	return 0
}

// giveBack puts a held or pending clock back to live time at the live scale, from where its readers are, and frees a parked display.
func giveBack(page, ctl int, out map[string]any) error {
	b := make([]byte, 160)
	if n, err := syscall.Pread(page, b, 0); err != nil || n != len(b) {
		return fmt.Errorf("time page: %d bytes: %w", n, orShort(err))
	}
	seq := binary.LittleEndian.Uint64(b)
	pm, pr := word(b, pagePend), word(b, pagePend+8)
	if binary.LittleEndian.Uint64(b[8:]) == pageMagic && (pm != 0 || pr != 0) {
		at := pageSlot + 8*pageWords*int(seq&1)
		n, hm, am, hr, ar := word(b, at), word(b, at+8), word(b, at+16), word(b, at+24), word(b, at+32)
		live := int64(0)
		if ctl >= 0 {
			v, err := ctlWord(ctl, ctlLiveN)
			if err != nil {
				return err
			}
			live = int64(v)
		}
		if live < 1 || live > 1000 {
			live = max(1, min(n, 1000))
		}
		tm, tr := clockNS(1), clockNS(0)
		vm, vr := deviceTime(tm, pm, n, hm, am), deviceTime(tr, pr, n, hr, ar)
		// the order of TimePage's own switch: readers wait, the other slot, the slot in force, readers go on
		for _, w := range []struct {
			words []int64
			off   int
		}{
			{[]int64{-1, -1}, pagePend},
			{[]int64{live, tm, vm, tr, vr}, pageSlot + 8*pageWords*int((seq+1)&1)},
			{[]int64{int64(seq + 1)}, 0}, //nolint:gosec // the page's counter, written back as its 64 bits
			{[]int64{0, 0}, pagePend},
		} {
			if err := putWords(page, w.off, w.words...); err != nil {
				return err
			}
		}
		out["clock"], out["n"], out["held_ns"] = "live", live, vm
	}
	return freeDisplay(ctl, out)
}

// freeDisplay hands DisplayHost's parked link and the input gate back when a take was on.
func freeDisplay(ctl int, out map[string]any) error {
	if ctl < 0 {
		return nil
	}
	if take, err := ctlWord(ctl, ctlTake); err != nil || take == 0 {
		return err
	}
	for _, w := range []struct {
		data []byte
		off  int
	}{{make([]byte, 4), ctlTake}, {make([]byte, 4), ctlBound}, {make([]byte, 8), ctlGateNS}} {
		if err := putAt(ctl, w.data, w.off); err != nil {
			return err
		}
	}
	for _, off := range []int{ctlGateSeq, ctlReq} { // DisplayHost's step thread reads req again within 1 s, sees no take and releases
		v, err := ctlWord(ctl, off)
		if err != nil {
			return err
		}
		if err := putAt(ctl, binary.LittleEndian.AppendUint32(nil, v+1), off); err != nil {
			return err
		}
	}
	out["display"] = "released"
	return nil
}

// deviceTime is what a reader of the slot sees at host time T, held at PEND.
func deviceTime(t, pend, n, h, a int64) int64 {
	if pend > 0 {
		t = min(t, pend)
	}
	return a + max(0, t-h)/max(1, n)
}

func word(b []byte, off int) int64 {
	return int64(binary.LittleEndian.Uint64(b[off:])) //nolint:gosec // the page's words are signed 64-bit
}

func putWords(fd, off int, words ...int64) error {
	b := make([]byte, 0, 8*len(words))
	for _, w := range words {
		b = binary.LittleEndian.AppendUint64(b, uint64(w)) //nolint:gosec // see word
	}
	return putAt(fd, b, off)
}

func putAt(fd int, b []byte, off int) error {
	if n, err := syscall.Pwrite(fd, b, int64(off)); err != nil || n != len(b) {
		return fmt.Errorf("write at %d: %w", off, orShort(err))
	}
	return nil
}

func ctlWord(fd, off int) (uint32, error) {
	b := make([]byte, 4)
	if n, err := syscall.Pread(fd, b, int64(off)); err != nil || n != len(b) {
		return 0, fmt.Errorf("control page at %d: %w", off, orShort(err))
	}
	return binary.LittleEndian.Uint32(b), nil
}

func orShort(err error) error {
	if err == nil {
		return errors.New("short")
	}
	return err
}

// clockNS reads the host's CLOCK_REALTIME (0) or CLOCK_MONOTONIC (1).
func clockNS(id uintptr) int64 {
	var ts syscall.Timespec
	_, _, _ = syscall.Syscall(syscall.SYS_CLOCK_GETTIME, id, uintptr(unsafe.Pointer(&ts)), 0)
	return ts.Nano()
}

// writeClockNote says in the run's control folder (host-owned) what was given back.
func writeClockNote(folder string, out map[string]any) error {
	b, err := json.Marshal(out)
	if err != nil {
		return err
	}
	dir, err := syscall.Open(folder, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return err
	}
	defer func() { _ = syscall.Close(dir) }()
	fd, err := syscall.Openat(dir, clockNote, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_TRUNC|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return err
	}
	f := os.NewFile(uintptr(fd), clockNote)
	_, err = f.Write(b)
	return errors.Join(err, f.Close())
}
