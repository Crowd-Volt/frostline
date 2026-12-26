package lifecycleverbs

import (
	"testing"
	"time"

	"frostline/ports"
)

type agedHost struct{ ports.LifecycleHost }

func (agedHost) AppsDir() string                    { return "" }
func (agedHost) ProcessAge(pid int32) time.Duration { return time.Duration(pid) * time.Second }

// The host that knows since when a command runs is the one that is asked.
func TestTheHostSaysHowLongACommandRuns(t *testing.T) {
	t.Parallel()
	reads := ReadsOf(agedHost{}, 0)
	if got := reads.ProcessAge(7); got != 7*time.Second {
		t.Errorf("%v", got)
	}
	if age := time.Since(reads.Born); age < 0 || age > time.Minute {
		t.Errorf("this service began %v ago", age)
	}
}
