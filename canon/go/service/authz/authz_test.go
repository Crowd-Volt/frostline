package authz

import "testing"

func TestDeviceNameError(t *testing.T) {
	for name, ok := range map[string]bool{"": true, "alice": true, "a-1": true, "auto": true, "abcdefghijklmnop": true,
		"abcdefghijklmnopq": false, "-x": false, "../x": false, "a_b": false, "a.b": false, "solo": false} {
		if (DeviceNameError(name, true) == "") != ok {
			t.Errorf("%q", name)
		}
	}
	if DeviceNameError("auto", false) == "" {
		t.Fatal("auto allowed where it is not")
	}
	if DeviceNameError("solo", false) == "" { // fork's new name too: solo names the session started without --device
		t.Fatal("solo allowed as a device name")
	}
}

// A verb that changes state is not a read, and the verbs the manifests call reads are.
func TestIsRead(t *testing.T) {
	for verb, want := range map[string]bool{"status": true, "look": true, "_ps": true, "device list": true, "app list": true, "receipt": false, "up": false, "down": false, "tap": false} {
		if IsRead(verb) != want {
			t.Errorf("IsRead(%q) = %v, want %v", verb, !want, want)
		}
	}
}
