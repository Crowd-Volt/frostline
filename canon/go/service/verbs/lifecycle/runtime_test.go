package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"

	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/service"
)

// specRecorder keeps the launch spec the runtime was handed.
type specRecorder struct {
	ports.Booter
	spec *ports.BootSpec
}

func (b *specRecorder) Boot(_ context.Context, _ ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	b.spec = spec
	return ports.Launch{}, stepErr("busy", "booted", nil)
}

// kitRuntimes is a kit with the 26.5 default, an opt-in 99.0 this box derived, an opt-in 98.0 it did not and a partial 27.2.
func kitRuntimes() ([]lifecycle.Runtime, error) {
	return []lifecycle.Runtime{
		{Key: "ios-26.5-23F77", SetupKey: "ios-26.5-23F77-arm64", Version: "26.5", Build: "23F77", Status: "complete", Default: true, Derived: true},
		{Key: "ios-99.0-99Z99", SetupKey: "ios-99.0-99Z99-arm64", Version: "99.0", Build: "99Z99", Status: "opt-in", Derived: true},
		{Key: "ios-98.0-98Z98", SetupKey: "ios-98.0-98Z98-arm64", Version: "98.0", Build: "98Z98", Status: "opt-in"},
		{Key: "ios-27.2-24B8117", SetupKey: "ios-27.2-24B8117-arm64", Version: "27.2", Build: "24B8117", Status: "partial"},
	}, nil
}

// kitTypes: the default phone runs any iOS; the fold needs iOS 99.0.
func kitTypes() ([]lifecycle.DeviceType, error) {
	return []lifecycle.DeviceType{
		{ID: "iphone-17-pro", Name: "iPhone 17 Pro", Default: true, Points: []int{402, 874}},
		{ID: "fold", Name: "Fold", Points: []int{600, 900}, RequiresRuntime: json.RawMessage(`"99.0"`)},
	}, nil
}

func runtimeUp(t *testing.T, reads *Reads, args string) (service.Reply, map[string]any, *specRecorder) {
	t.Helper()
	boot := &specRecorder{}
	var out strings.Builder
	reply, err := (&Up{Runtime: boot, Reads: *reads}).Handle(t.Context(), requiresUp(t, args, &out))
	if err != nil {
		t.Fatalf("%s: %v", args, err)
	}
	obj := map[string]any{}
	if boot.spec == nil {
		if json.Unmarshal([]byte(out.String()), &obj) != nil {
			t.Fatalf("%s: %q", args, out.String())
		}
	}
	return reply, obj, boot
}

// up --runtime hands the launch the setup key of an opt-in runtime this box derived, by version, build or either key, and no
// key at all for the default runtime or a launch without --runtime: the default launch is the one it always was.
func TestUpRuntimeAdmitsByVersionBuildOrKey(t *testing.T) {
	t.Parallel()
	reads := Reads{Runtimes: kitRuntimes, Types: kitTypes}
	for _, want := range []string{"99.0", "99Z99", "ios-99.0-99Z99", "ios-99.0-99Z99-arm64"} {
		_, obj, boot := runtimeUp(t, &reads, fmt.Sprintf(`{"target":"Demo","runtime":%q}`, want))
		if boot.spec == nil || boot.spec.Runtime == nil || *boot.spec.Runtime != "ios-99.0-99Z99-arm64" {
			t.Fatalf("%s: %v %+v", want, obj, boot.spec)
		}
	}
	for _, args := range []string{`{"target":"Demo","runtime":"26.5"}`, `{"target":"Demo","runtime":"ios-26.5-23F77-arm64"}`, `{"target":"Demo"}`} {
		_, obj, boot := runtimeUp(t, &reads, args)
		if boot.spec == nil || boot.spec.Runtime != nil {
			t.Fatalf("%s: %v %+v", args, obj, boot.spec)
		}
	}
	// a core that reads no runtimes launches as before when no --runtime is given
	if _, obj, boot := runtimeUp(t, &Reads{}, `{"target":"Demo"}`); boot.spec == nil {
		t.Fatalf("no runtimes read: %v", obj)
	}
}

// Each refusal comes before anything starts and names what to run next; no other runtime stands in for the one named.
func TestUpRuntimeRefusesWithNext(t *testing.T) {
	t.Parallel()
	reads := Reads{Runtimes: kitRuntimes, Types: kitTypes}
	for _, tc := range []struct {
		name, args string
		class      service.Class
		message    string
		next       string
	}{
		{"unknown", `{"target":"Demo","runtime":"27.3"}`, service.ClassUsage, `no iOS runtime "27.3"`, "frostline setup --list"},
		{"partial", `{"target":"Demo","runtime":"27.2"}`, service.ClassUnsupported, "iOS 27.2 (24B8117) is data only", "frostline setup --list"},
		{"not derived", `{"target":"Demo","runtime":"98.0"}`, service.ClassUnsupported, "iOS 98.0 (98Z98) is not set up",
			"frostline setup --key ios-98.0-98Z98-arm64"},
		{"device floor", `{"target":"Demo","runtime":"26.5","device_type":"fold"}`, service.ClassUnsupported,
			"The fold device type needs iOS 99.0 or later; --runtime 26.5 is iOS 26.5.", "a --runtime of iOS 99.0 or later"},
		{"token", `{"target":"Demo","variant":"lean+runtime.ios-99.0-99Z99-arm64"}`, service.ClassUsage, "--variant takes no runtime. token",
			"--runtime VERSION"},
		{"standby", `{"target":"Demo","runtime":"iOS 26.5","standby":true}`, service.ClassUsage, "drop --runtime from up --standby",
			"--runtime 'iOS 26.5' (a normal up)"},
		{"types unreadable", `{"target":"Demo","runtime":"99.0"}`, service.ClassUnsupported, "The device types could not be read",
			"frostline doctor"},
		{"no reader", `{"target":"Demo","runtime":"99.0"}`, service.ClassUnsupported, "reads no iOS runtimes", ""},
	} {
		r := reads
		if tc.name == "no reader" {
			r = Reads{}
		}
		if tc.name == "types unreadable" { // the profiles folder cannot be read
			r.Types = func() ([]lifecycle.DeviceType, error) { return nil, errors.New("profiles folder unreadable") }
		}
		reply, obj, boot := runtimeUp(t, &r, tc.args)
		if boot.spec != nil || reply.Code != service.ExitFor(tc.class) || obj["error"] != string(tc.class) ||
			!strings.Contains(fmt.Sprint(obj["message"]), tc.message) || !strings.Contains(fmt.Sprint(obj["next"]), tc.next) {
			t.Fatalf("%s: %+v %v", tc.name, reply, obj)
		}
	}
	// the fold runs on the runtime it needs
	if _, obj, boot := runtimeUp(t, &reads, `{"target":"Demo","runtime":"99.0","device_type":"Fold"}`); boot.spec == nil || *boot.spec.Runtime != "ios-99.0-99Z99-arm64" {
		t.Fatalf("fold on 99.0: %v", obj)
	}
}
