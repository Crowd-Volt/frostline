package devicehub

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/service"
)

// openPanel is one T3 panel's helper socket on device alpha, past its admitted and screen messages.
func openPanel(t *testing.T, h *testHub) *wsClient {
	t.Helper()
	c, _ := dialHelper(t, h, deviceUUID("alpha"), nil)
	c.next(t)
	c.next(t)
	return c
}

func tapOn(t *testing.T, c *wsClient) {
	t.Helper()
	c.send(t, msgTouch, map[string]any{"type": "begin", "x": 0.5, "y": 0.5})
	c.send(t, msgTouch, map[string]any{"type": "end", "x": 0.5, "y": 0.5})
}

// ownerOf is the owner a live line was sent under.
func ownerOf(t *testing.T, line string) string {
	t.Helper()
	var l liveLine
	if err := json.Unmarshal([]byte(line), &l); err != nil || !strings.HasPrefix(l.Owner, "panel-") {
		t.Fatalf("line %s: %v", line, err)
	}
	return l.Owner
}

// noLine fails when a line reaches live within a moment.
func noLine(t *testing.T, live *fakeLive, why string) {
	t.Helper()
	select {
	case line := <-live.lines:
		t.Fatalf("%s: %s reached live", why, line)
	case <-time.After(300 * time.Millisecond):
	}
}

// drives says whether a live line of owner's would go to device alpha now (live checks each line so).
func drives(people *service.Holds, owner string) bool {
	end, ok := people.Drive("alpha", owner)
	if ok {
		end()
	}
	return ok
}

func eventually(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatal(what)
		}
		<-time.After(5 * time.Millisecond)
	}
}

func TestAPanelsInputHoldsTheDeviceSoAnAgentsCallsAreRefused(t *testing.T) {
	h := startHub(t, "")
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	if _, held := h.box.people.Held("alpha"); held {
		t.Fatal("a panel that sent nothing holds the device")
	}
	tapOn(t, c)
	owner := ownerOf(t, live.line(t))
	if _, held := h.box.people.Held("alpha"); !held {
		t.Fatal("the panel's input did not hold the device")
	}
	// The core refuses an agent's call (RunOwnerOnly) of a verb HoldApplies to on a held device: person-driving.
	if !service.HoldApplies(&service.Verb{Name: "tap"}) || service.PersonDriving != "person-driving" {
		t.Fatal("an agent's tap is not one the hold refuses")
	}
	if drives(h.box.people, "") {
		t.Fatal("an agent's live line would still go while the panel holds the device")
	}
	if !drives(h.box.people, owner) {
		t.Fatal("the panel's own lines do not go under its hold")
	}
	if !h.log.has("a panel holds alpha") {
		t.Fatal("the take was not traced")
	}
}

func TestAPanelGivesTheDeviceBackWhenItClosesAndWhenIdle(t *testing.T) {
	h := startHub(t, "")
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	tapOn(t, c)
	live.line(t)
	c.sendRaw(t, 0x80|opClose, nil, true)
	eventually(t, "the hold outlived the panel's socket", func() bool { _, held := h.box.people.Held("alpha"); return !held })

	idle := startHubWith(t, "", func(s *server) { s.holdIdle = 100 * time.Millisecond })
	c = openPanel(t, idle)
	live = idle.box.nextLive(t)
	tapOn(t, c)
	live.line(t)
	eventually(t, "the hold outlived the panel's idle time", func() bool { _, held := idle.box.people.Held("alpha"); return !held })
	if !idle.log.has("gave alpha back (no input for a while)") {
		t.Fatal("the idle give-back was not traced")
	}
	tapOn(t, c) // input after an idle give-back holds again
	ownerOf(t, live.line(t))
	if _, held := idle.box.people.Held("alpha"); !held {
		t.Fatal("input after the idle give-back did not hold the device again")
	}
}

func TestASecondPanelNeverTakesTheFirstOnesDevice(t *testing.T) {
	h := startHubWith(t, "", func(s *server) { s.holdRenew = time.Millisecond })
	first := openPanel(t, h)
	live := h.box.nextLive(t)
	second := openPanel(t, h)
	tapOn(t, first)
	owner := ownerOf(t, live.line(t))
	tapOn(t, second)
	noLine(t, live, "the second panel's tap while the first holds the device")
	if !drives(h.box.people, owner) {
		t.Fatal("the second panel took the first one's hold")
	}
	if !h.log.has("someone else is driving it") {
		t.Fatal("the dropped input was not traced")
	}
	first.sendRaw(t, 0x80|opClose, nil, true)
	eventually(t, "the first panel's hold outlived it", func() bool { _, held := h.box.people.Held("alpha"); return !held })
	tapOn(t, second)
	if next := ownerOf(t, live.line(t)); next == owner {
		t.Fatal("the second panel sent under the first one's owner")
	}
}

func TestThePanelAndTheBrowserViewShareOneBookOfWhoDrives(t *testing.T) {
	h := startHubWith(t, "", func(s *server) { s.holdRenew = time.Millisecond })
	people := h.box.people
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	people.Hold("alpha", "L1", time.Minute) // a person took it in the browser view
	tapOn(t, c)
	noLine(t, live, "the panel's tap while the browser view holds the device")
	if !drives(people, "L1") {
		t.Fatal("the panel took the device from the browser view")
	}
	people.Release("alpha", "L1")
	tapOn(t, c)
	ownerOf(t, live.line(t))
	people.Hold("alpha", "L1", time.Minute) // the browser view's take still works while a panel holds
	if !drives(people, "L1") {
		t.Fatal("the browser view could not take the device from the panel")
	}
	<-time.After(2 * time.Millisecond) // past holdRenew: the panel asks the core again
	tapOn(t, c)
	noLine(t, live, "the panel's tap after the browser view took the device")
	if !drives(people, "L1") {
		t.Fatal("the panel took the device back from the browser view")
	}
}

func TestAPanelNeverPressesHomeOnADeviceSomeoneElseTook(t *testing.T) {
	h := startHub(t, "") // the real renewal interval: a tap right after the take is not asked again, a button always is
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	tapOn(t, c)
	live.line(t)
	h.box.people.Hold("alpha", "L1", time.Minute) // the browser view takes it
	c.send(t, msgButton, map[string]any{"button": "home"})
	c.send(t, msgOrientation, map[string]any{"orientation": "landscape_left"})
	asks := func() int { // the tap's take, then Home's and rotation's fresh asks
		n := 0
		for _, call := range h.box.called() {
			if strings.Contains(call, "|device hold|") {
				n++
			}
		}
		return n
	}
	eventually(t, "Home and rotation did not ask the core", func() bool { return asks() >= 3 })
	for _, call := range h.box.called() {
		if strings.Contains(call, "|device home|") || strings.Contains(call, "|device rotate|") {
			t.Fatalf("%s ran on a device the browser view holds", call)
		}
	}
	if !drives(h.box.people, "L1") {
		t.Fatal("the panel took the device back")
	}
}

// SEC-3492 F1: a panel's give-back never ends a person's hold from a shell (no owner) that replaced the panel's.
func TestAPanelsGiveBackLeavesAShellsHold(t *testing.T) {
	h := startHubWith(t, "", func(s *server) { s.holdIdle = 200 * time.Millisecond })
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	tapOn(t, c)
	live.line(t)
	h.box.people.Hold("alpha", "", time.Minute) // a person's `device hold` from a shell
	eventually(t, "the panel did not go idle", func() bool { return h.log.has("gave alpha back") })
	if _, held := h.box.people.Held("alpha"); !held {
		t.Fatal("the panel's idle give-back ended the shell's hold")
	}
	c.sendRaw(t, 0x80|opClose, nil, true)
	if _, held := h.box.people.Held("alpha"); !held {
		t.Fatal("the panel's close ended the shell's hold")
	}
}

// SEC-3492 N1 (P2): a panel's give-back after the browser view took the device leaves the browser view's hold.
func TestAPanelsCloseLeavesTheBrowserViewsHold(t *testing.T) {
	h := startHub(t, "")
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	tapOn(t, c)
	live.line(t)
	h.box.people.Hold("alpha", "L1", time.Minute)
	c.sendRaw(t, 0x80|opClose, nil, true)
	eventually(t, "no give-back", func() bool { return h.log.has("gave alpha back") || h.log.has("give-back of alpha failed") })
	if !drives(h.box.people, "L1") {
		t.Fatal("the panel's close ended the browser view's hold")
	}
}

// SEC-3492 N1 (P3): steady input keeps the hold past the idle time, also when it is answered from the last ask.
func TestSteadyInputKeepsThePanelsHold(t *testing.T) {
	h := startHubWith(t, "", func(s *server) { s.holdIdle = 300 * time.Millisecond; s.holdRenew = time.Hour })
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	for range 10 {
		tapOn(t, c)
		live.line(t)
		<-time.After(100 * time.Millisecond)
		if _, held := h.box.people.Held("alpha"); !held {
			t.Fatal("the hold was given back while the panel was sending input")
		}
	}
}

// SEC-3492 N1 (P5): panels' owner ids are distinct and 16 hex.
func TestPanelOwnerIDsAreDistinct(t *testing.T) {
	seen := map[string]bool{}
	for range 100000 {
		o := newOwner()
		if len(o) != len("panel-")+16 || seen[o] {
			t.Fatalf("owner %q", o)
		}
		seen[o] = true
	}
}

// SEC-3492 F2: a Home queued behind a slow one asks for the hold again when its turn comes, and is dropped when another
// person took the device meanwhile.
func TestAQueuedHomeNeverRunsAfterAnotherPersonTookTheDevice(t *testing.T) {
	h := startHub(t, "")
	gate := make(chan struct{})
	h.box.mu.Lock()
	h.box.homeGate = gate
	h.box.mu.Unlock()
	c := openPanel(t, h)
	live := h.box.nextLive(t)
	tapOn(t, c)
	live.line(t)
	count := func(verb string) int {
		n := 0
		for _, call := range h.box.called() {
			if strings.Contains(call, "|"+verb+"|") {
				n++
			}
		}
		return n
	}
	c.send(t, msgButton, map[string]any{"button": "home"})
	eventually(t, "the first Home did not start", func() bool { return count("device home") == 1 })
	c.send(t, msgButton, map[string]any{"button": "home"}) // waits behind the first
	h.box.people.Hold("alpha", "L1", time.Minute)          // the browser view takes the device meanwhile
	close(gate)
	eventually(t, "the second Home did not ask for the hold", func() bool { return count("device hold") >= 3 })
	<-time.After(100 * time.Millisecond)
	if n := count("device home"); n != 1 {
		t.Fatalf("%d Homes ran; the second ran on a device the browser view holds", n)
	}
	if !drives(h.box.people, "L1") {
		t.Fatal("the panel took the device back")
	}
}
