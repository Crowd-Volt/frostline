package pyruntime

import (
	"slices"
	"strings"
	"testing"
)

// canary 11-30: an up's step runs in a reset environment, so FROSTLINE_MAX_DEVICES set on the core's unit never reached the
// launch and the box kept its default, then 5 devices per 8 CPUs; the typing proof at 8 devices was refused as `full`.
func TestTheBoxLimitsOfTheCoresOwnEnvironmentReachEveryStep(t *testing.T) {
	r := &Runner{Home: "/opt/frostline", State: "/var/lib/frostline", Account: "me", UserHome: "/h", RuntimeDir: "/run/user/9",
		Knobs: Knobs([]string{"PATH=/x", "FROSTLINE_MAX_DEVICES=8", "FROSTLINE_MIN_FREE_GB=", "FROSTLINE_CPUS=0-3", "FROSTLINE_HOME=/elsewhere", "HOME=/root",
			"FROSTLINE_GC_AUTO=0", "FROSTLINE_GC_PIN=keep", "FROSTLINE_RUNS_MAX_GB=9", "FROSTLINE_RUNS_MAX_AGE_H=48"})}
	env := r.Environ(&Request{Output: "json", Env: map[string]string{"FROSTLINE_MAX_DEVICES": "99"}})
	for _, want := range []string{"FROSTLINE_MAX_DEVICES=8", "FROSTLINE_CPUS=0-3", "FROSTLINE_HOME=/opt/frostline",
		"FROSTLINE_GC_AUTO=0", "FROSTLINE_GC_PIN=keep", "FROSTLINE_RUNS_MAX_GB=9", "FROSTLINE_RUNS_MAX_AGE_H=48"} {
		if !slices.Contains(env, want) {
			t.Errorf("%s missing from %v", want, env)
		}
	}
	for _, entry := range env {
		if strings.HasPrefix(entry, "FROSTLINE_MIN_FREE_GB=") || entry == "FROSTLINE_MAX_DEVICES=99" || entry == "HOME=/root" {
			t.Errorf("%s must not reach the step", entry)
		}
	}
}
