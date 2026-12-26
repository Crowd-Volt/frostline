package rn

import (
	"fmt"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

const (
	soloHeld = `{"ok":true,"state":"none","session":null,"free":false,"why_busy":"Settings (started 19:21 from a shell in /home/me/shop, ends by 19:44) ` +
		`runs without a device name, so it has the whole machine; others start when it ends","holders":[{"device":null,"app":"Settings","until":%d}]}`
	namesHeld = `{"ok":true,"state":"none","session":null,"free":false,"why_busy":"a phone without a name needs the whole machine, and 1 phone runs: ` +
		`Settings on d1","holders":[{"device":"d1","app":"Settings","until":%d}]}`
	soloRuns = `{"ok":true,"state":"ready","supervisor_alive":true,"session":"s-9","free":false,"remaining_s":900.0,"why_busy":"Settings (started 19:21 by claude-code in fern) runs here"%s}`
	lineFree = `{"ok":true,"state":"none","session":null,"free":true}`
)

// For `rn up`: a machine that another phone holds is said at once, before a forward is armed, with who holds it, and the
// next step is this same command, in line or on a phone of its own. It names a way to end a phone only when that is the caller's own.
func TestRnUpSaysWhoHoldsTheMachine(t *testing.T) {
	until := time.Now().Add(20 * time.Minute).Unix()
	for _, c := range []struct {
		name, device, status, message, next, or string
	}{
		{"a phone without a name has it", "d4", fmt.Sprintf(soloHeld, until), "from a shell in /home/me/shop", "frostline --device d4 rn up MyApp --port %d --queue 1260", ""},
		{"phones with names run", "", fmt.Sprintf(namesHeld, until), "Settings on d1", "frostline --device second rn up MyApp --port %d", "frostline rn up MyApp --port %d --queue 1260"},
		{"it runs here, somebody's", "", fmt.Sprintf(soloRuns, ""), "is already up: Settings (started 19:21 by claude-code in fern)", "frostline rn up MyApp --port %d --queue 960", ""},
		{"it runs here, another session's", "", fmt.Sprintf(soloRuns, `,"mine":false`), "is already up", "frostline rn up MyApp --port %d --queue 960", ""},
		{"it runs here, with a name", "d1", fmt.Sprintf(soloRuns, ""), "is already up", "frostline --device d1-2 rn up MyApp --port %d", "frostline --device d1 rn up MyApp --port %d --queue 960"},
		{"it is the caller's own", "d1", fmt.Sprintf(soloRuns, `,"mine":true`), "is already up", "frostline --device d1 down", "frostline --device d1 rn up MyApp --port %d"},
	} {
		box := newFakeBox(t, false)
		box.env.Device, box.env.CLI.Env = c.device, append(box.env.CLI.Env, "RN_FAKE_DEVICE="+c.device)
		writeFile(t, filepath.Join(box.dir, "status"), c.status)
		result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
		port := func(line string) string {
			if strings.Contains(line, "%d") {
				return fmt.Sprintf(line, box.metroTCP)
			}
			return line
		}
		if code != 1 || result["error"] != "busy" || !strings.Contains(text(result, "message"), c.message) || text(result, "next") != port(c.next) {
			t.Errorf("%s: %v (%d)", c.name, result, code)
		}
		if or := nextIn(result).Or; (c.or == "") != (len(or) == 0) || len(or) == 1 && or[0] != port(c.or) {
			t.Errorf("%s: or %v", c.name, or)
		}
		if strings.Contains(fmt.Sprint(result["next"], result["hint"]), " down") != (c.name == "it is the caller's own") {
			t.Errorf("%s: offers an end: %v, %v", c.name, result["next"], result["hint"])
		}
		if log := readAll(filepath.Join(box.dir, "up.log")) + readAll(filepath.Join(box.dir, "down.log")) + readAll(filepath.Join(box.dir, "agent.log")); log != "" {
			t.Errorf("%s: it began all the same: %q", c.name, log)
		}
	}
}

// For `rn up`: with --queue it waits until the machine is free, says once for whom, and starts by itself; a launch that another one
// overtook goes back into the line, and a wait that is over says how long it was.
func TestRnUpWaitsInLine(t *testing.T) {
	look := lineLook
	lineLook = 20 * time.Millisecond
	t.Cleanup(func() { lineLook = look })
	held := fmt.Sprintf(soloHeld, time.Now().Add(20*time.Minute).Unix())
	overtaken := `{"ok":false,"error":"busy","waits_for":"machine","message":"Demo runs","next":"frostline up MyApp --queue 1260","holders":[{"device":null}]}`

	box := newFakeBox(t, false)
	var said strings.Builder
	box.env.IO.Stderr = &said
	writeFile(t, filepath.Join(box.dir, "status"), strings.Join([]string{held, held, held, lineFree}, "\n"))
	writeFile(t, filepath.Join(box.dir, "up-says"), overtaken+"\n"+`{"ok":true,"session":"s-1"}`)
	result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP), "--queue", "60")
	if code != 0 || !ok(result) {
		t.Fatalf("%v (%d)", result, code)
	}
	if strings.Count(said.String(), "waits in line, at most until") != 1 || !strings.Contains(said.String(), "from a shell in /home/me/shop") {
		t.Errorf("said %q", said.String())
	}
	if ups := readAll(filepath.Join(box.dir, "up.log")); strings.Count(ups, "--queue=45") != 2 {
		t.Errorf("up: %q", ups)
	}
	box.run(t, "down")

	box = newFakeBox(t, false)
	writeFile(t, filepath.Join(box.dir, "status"), held)
	result, code = box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP), "--queue", "1")
	if code != 1 || result["error"] != "busy" || !strings.Contains(text(result, "message"), "It waited 1 s in line") || !strings.HasSuffix(text(result, "next"), " --queue 1260") {
		t.Errorf("%v (%d)", result, code)
	}
	if ups := readAll(filepath.Join(box.dir, "up.log")); ups != "" {
		t.Errorf("up: %q", ups)
	}
}

// What the box's own `up` refuses for the machine is answered with this `rn up`, never with the plain `up` inside it.
func TestARefusedLaunchNamesThisCommand(t *testing.T) {
	box := newFakeBox(t, false)
	writeFile(t, filepath.Join(box.dir, "status"), lineFree)
	writeFile(t, filepath.Join(box.dir, "up-says"), `{"ok":false,"error":"busy","waits_for":"machine","message":"Demo runs","next":"frostline up MyApp --queue 1260",`+
		`"or":["frostline --device auto up MyApp"],"holders":[{"device":null,"app":"Demo"}]}`)
	result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP), "--wait-for", "Home")
	want := fmt.Sprintf("frostline --device d1 rn up MyApp --port %d --wait-for Home --queue 600", box.metroTCP)
	if code != 1 || text(result, "next") != want || result["message"] != "Demo runs" || result["or"] != nil {
		t.Errorf("%v (%d), want %s", result, code, want)
	}
}
