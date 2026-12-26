package hostfacts

import "testing"

func TestConditionsKnowWhoseLocalhostTheDeviceHas(t *testing.T) {
	for variant, own := range map[string]bool{"lean+ownlocalhost": true, "lean+machinelocalhost": false, "lean": false} {
		got := conditioned(&ControlSession{Unit: "ios-linux-app-x", Variant: variant}, "/c", "dn-0", "/n")
		if want := (ConditionedDevice{Unit: "ios-linux-app-x.service", Cgroup: "/c", Space: "dn-0", Names: "/n", Scale: 1, OwnLocalhost: own}); got != want {
			t.Errorf("%s: %+v, want %+v", variant, got, want)
		}
	}
}
