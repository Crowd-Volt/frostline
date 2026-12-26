package hostfacts

import (
	"os/exec"
	"testing"
	"time"
)

// A process is as old as the time since it was started; one that is gone, and no process at all, have no age.
func TestProcessAge(t *testing.T) {
	t.Parallel()
	host := &Lifecycle{}
	before := time.Now()
	child := exec.CommandContext(t.Context(), "sleep", "60")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	pid, started := int32(child.Process.Pid), time.Now() //nolint:gosec // a pid
	time.Sleep(300 * time.Millisecond)
	const tick = 10 * time.Millisecond
	least := time.Since(started) - tick
	age := host.ProcessAge(pid)
	if most := time.Since(before) + tick; age < least || age > most {
		t.Errorf("%v old, want %v to %v", age, least, most)
	}
	_ = child.Process.Kill()
	_ = child.Wait() //nolint:errcheck // killed
	for _, none := range []int32{pid, 0, -1} {
		if age := host.ProcessAge(none); age != 0 {
			t.Errorf("process %d is %v old", none, age)
		}
	}
}
