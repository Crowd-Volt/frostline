package simctl

import "testing"

// A flow reads the same identifier as ${MAESTRO_DEVICE_UDID}: canon/stack/tools/tests/test_flow_maestro_names.py has the same two.
func TestTheIdentifierOfADeviceStays(t *testing.T) {
	for name, want := range map[string]string{"": "6B9DB43D-675B-59EE-BD12-90CE7E4C571B", "suite-2": "A373CCAE-2D72-5D03-AF75-A37BF535CBDD"} {
		if got := udid(name); got != want {
			t.Errorf("the device %q is %s, want %s", name, got, want)
		}
	}
}
