package main

import (
	"os"
	"strconv"
	"strings"
	"syscall"
	"testing"
)

func TestHandoffRoundTrip(t *testing.T) {
	fd, sum, err := writeHandoff(map[string]any{"kind": "supervise", "v": 1, "sid": "s1"})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(fd) }()
	rec, _, err := readHandoff(fd, sum, "supervise")
	if err != nil {
		t.Fatal(err)
	}
	if rStr(rec, "sid") != "s1" {
		t.Fatalf("record %v", rec)
	}
}

// dnssd-hold writes the event into the record it read: that record is never nil, since a `null` one is refused here.
func TestANullHandoffRecordIsRefused(t *testing.T) {
	fd, sum, err := writeHandoff(nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(fd) }()
	if rec, _, err := readHandoff(fd, sum, "dnssd-hold"); err == nil {
		t.Fatalf("accepted a null record: %v", rec)
	}
}

func TestHandoffRefusals(t *testing.T) {
	fd, sum, err := writeHandoff(map[string]any{"kind": "supervise", "v": 1})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(fd) }()
	if _, _, err := readHandoff(fd, strings.Repeat("0", 64), "supervise"); err == nil {
		t.Fatal("accepted a record whose digest differs")
	}
	if _, _, err := readHandoff(fd, sum, "dnssd-hold"); err == nil {
		t.Fatal("accepted another personality's record")
	}
	// an unsealed memfd of the same name
	name := []byte(handoffName + "\x00")
	r, _, e := syscall.Syscall(sysMemfdCreate, uintptr(unsafePtr(&name[0])), mfdSealing, 0)
	if e != 0 {
		t.Fatal(e)
	}
	defer func() { _ = syscall.Close(int(r)) }()
	_, _ = syscall.Write(int(r), []byte(`{"kind":"supervise","v":1}`))
	if _, _, err := readHandoff(int(r), sum, "supervise"); err == nil || !strings.Contains(err.Error(), "sealed") {
		t.Fatalf("accepted an unsealed record: %v", err)
	}
	// a regular file
	f, _ := os.CreateTemp(t.TempDir(), "rec")
	_, _ = f.WriteString(`{"kind":"supervise","v":1}`)
	if _, _, err := readHandoff(int(f.Fd()), sum, "supervise"); err == nil || !strings.Contains(err.Error(), "not a handoff memfd") {
		t.Fatalf("accepted a file: %v", err)
	}
	_ = f.Close()
	if _, _, err := readHandoff(9999, sum, "supervise"); err == nil {
		t.Fatal("accepted a closed fd " + strconv.Itoa(9999))
	}
}

func TestCloexecToggle(t *testing.T) {
	f, _ := os.Open(os.DevNull)
	defer func() { _ = f.Close() }()
	fd := int(f.Fd())
	_ = setCloexec(fd, false)
	if v, _ := fcntl(fd, syscall.F_GETFD, 0); v&syscall.FD_CLOEXEC != 0 {
		t.Fatal("still close-on-exec")
	}
	_ = setCloexec(fd, true)
	if v, _ := fcntl(fd, syscall.F_GETFD, 0); v&syscall.FD_CLOEXEC == 0 {
		t.Fatal("not close-on-exec")
	}
}
