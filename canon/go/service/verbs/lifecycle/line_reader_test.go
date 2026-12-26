package lifecycleverbs

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/private"
	"frostline/service"
)

// Who waits in line is shown to everybody of the account, and why in words. The words are made for the call that waits: it may hold the key of
// the private phone it waits for, and stand on this machine. Whoever lists the phones may have neither.
func TestTheLineSaysToEachReaderWhatThatReaderMayKnow(t *testing.T) {
	quickLine(t)
	book := private.Open(t.TempDir())
	if _, err := book.Give("safe", testKey, time.Now()); err != nil {
		t.Fatal(err)
	}
	if !isPrivate(t, book, "safe") {
		t.Fatal("the phone is not private")
	}
	p := newPhones("safe")
	h := p.up()
	c := &service.Request{Output: wire.OutputJSON, Stdout: &syncText{}, Stderr: &syncText{}, Args: queueUpArgs(t, 600)}
	c.SetKey(book, testKey)
	go func() { _, _ = h.Handle(t.Context(), c) }()
	p.inLine(t, h, 1)
	other := &service.Request{}
	other.SetKey(book, "")
	rows := h.Line.rows(other, time.Now(), func(int, uint64) bool { return true })
	if len(rows) != 1 {
		t.Fatalf("rows: %v", rows)
	}
	if text := fmt.Sprint(rows[0]); strings.Contains(text, "safe") || strings.Contains(text, "Settings") {
		t.Errorf("a call without the key reads of the private phone: %s", text)
	}
	own := &service.Request{}
	own.SetKey(book, testKey)
	if rows = h.Line.rows(own, time.Now(), func(int, uint64) bool { return true }); len(rows) != 1 || !strings.Contains(fmt.Sprint(rows[0]), "Settings on safe") {
		t.Errorf("the holder of the key reads %v", rows)
	}
	p.end("safe")
}

func TestTheLineKeepsAFolderOnItsMachine(t *testing.T) {
	quickLine(t)
	p := newPhones(soloKey)
	h := p.up()
	_, _ = callUp(t, h, "d4")
	p.inLine(t, h, 1)
	guest := &service.Request{Caller: service.Caller{Origin: wire.OriginServe}}
	rows := h.Line.rows(guest, time.Now(), func(int, uint64) bool { return true })
	if len(rows) != 1 || strings.Contains(fmt.Sprint(rows[0]), "/home/me/shop") {
		t.Errorf("a caller on another machine reads a folder of this one: %v", rows)
	}
	p.end(soloKey)
}

// The runtime's own refusal of a phone that is up names its folder too; a caller on another machine is not told it.
func TestARefusalKeepsAFolderOnItsMachine(t *testing.T) {
	for _, origin := range []wire.Origin{wire.OriginCLI, wire.OriginServe} {
		told := origin == wire.OriginCLI
		h := newPhones().up()
		h.Runtime = &fake.Runtime{BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
			return ports.Launch{}, &ports.StopFailure{Class: "busy", Message: "d1 is in use", Fields: map[string]json.RawMessage{
				"holders": json.RawMessage(`[{"device":"d1","started_by":{"folder":"/home/me/shop"}}]`)}}
		}}
		c := &service.Request{Caller: service.Caller{Origin: origin}, Output: wire.OutputJSON, Stdout: &syncText{}, Stderr: &syncText{}, Args: upArgs(t), Device: "d1"}
		reply, err := h.Handle(t.Context(), c)
		if err != nil || reply.Err == nil {
			t.Fatalf("%+v, %v", reply, err)
		}
		if strings.Contains(string(reply.Err.Data), "/home/me/shop") != told {
			t.Errorf("%s reads %s", origin, reply.Err.Data)
		}
	}
}
