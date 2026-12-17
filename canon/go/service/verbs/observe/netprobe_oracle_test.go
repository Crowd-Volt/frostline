package observeverbs

import (
	"testing"
)

// SEC-3339: the probe refusals for a box's own address, an origin the administrator listed and an unobserved origin are told
// apart here, for a member on the CLI, before the device is asked. A script must not tell them apart: codemode/run's
// probeReasons maps these exact sentences to one, so a reworded sentence must change there too (this test names them).
func TestSEC3339ProbeRefusalSentencesAreTheOnesTheBrokerMerges(t *testing.T) {
	device := probeDevice()
	device.observed = map[string]bool{}
	rig := newRig(device)
	rig.facts.own = []string{"192.0.2.4", "100.90.1.2"}
	rig.facts.admin = map[string]struct{}{"http://192.0.2.9": {}}
	const (
		restricted = "The box administrator must authorize probes to this restricted origin."
		own        = "A probe never reaches this box's own tailnet address."
		unobserved = "Probes require an origin observed on this device."
	)
	for url, want := range map[string]string{
		"http://192.0.2.3/": restricted, "http://192.0.2.4/": own, "http://192.0.2.9/": unobserved,
		"http://100.90.1.2/": own, "http://192.0.2.3/": restricted,
	} {
		got := rig.serve(t, "net", `{"action":"probe","url":"`+url+`"}`)
		if got.str("error") != "usage" || got.str("message") != want || len(device.asked) != 0 {
			t.Errorf("%s: %s, want usage %q with no device call", url, got.stdout, want)
		}
	}
}
