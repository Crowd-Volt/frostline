package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
)

const (
	loadUnitD1 = "ios-linux-app-h85-I-20261214T072541Z-f82adb"
	loadUnitBg = "ios-linux-app-h85-I-20261214T071954Z-a48e9c"
)

func loadSessions() map[string]string {
	live := `"state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5`
	return map[string]string{
		"d1":      `{"id":"s-1","device":"d1","unit":"` + loadUnitD1 + `",` + live + `}`,
		"bgcache": `{"id":"bgcache-20261214T071953","device":"bgcache","unit":"` + loadUnitBg + `",` + live + `}`,
		"gone":    `{"id":"s-2","device":"gone","unit":"ios-linux-app-h85-I-20261214T000000Z-000000","state":"ended"}`,
	}
}

func doctorLoad(t *testing.T, sample func(context.Context, []load.Unit) (load.Sample, error)) (map[string]any, map[string]any) {
	t.Helper()
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
	reads := psReads(t, loadSessions())
	reads.State, reads.BgFrozen, reads.Load = rec, func() *lifecycle.BgPause { return nil }, sample
	var out statusOut
	if _, err := (&Doctor{Reads: reads}).Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
		t.Fatal(err)
	}
	obj := jsonOut(t, &out)
	checks, _ := obj["checks"].([]any)
	for _, c := range checks {
		if r, _ := c.(map[string]any); r["name"] == "load" {
			return obj, r
		}
	}
	t.Fatalf("no load row in %v", obj["checks"])
	return nil, nil
}

// DESIGN-density-6-admission PR 1: doctor samples the live launch units with their role (the bgcache-* session is the
// shared-cache build; an ended one is not sampled) and shows the readout. A box over the knee is no fault: the row stays ok,
// and the readout says it decides nothing.
func TestDoctorShowsTheLoadReadoutAndNeverWarnsForIt(t *testing.T) {
	var asked []load.Unit
	obj, row := doctorLoad(t, func(_ context.Context, units []load.Unit) (load.Sample, error) {
		asked = units
		return load.Sample{
			Host: load.Host{VCPUs: 8, WindowS: 1, Busy: 0.98, CPUSome: 86, MemTotal: 31 << 30, MemAvailable: 16 << 30},
			Units: []load.UnitSample{
				{Unit: units[0], Cores: 0.6, AnonBytes: 700 << 20},
				{Unit: units[1], Cores: 1.5, AnonBytes: 1 << 30, FileBytes: 7 << 30},
			},
		}, nil
	})
	if len(asked) != 2 || asked[0].Device != "bgcache" || asked[0].Role != load.RoleBuild || asked[1].Device != "d1" ||
		asked[1].Role != load.RoleDevice || asked[1].Name != loadUnitD1 {
		t.Fatalf("units asked %+v", asked)
	}
	if row["status"] != "ok" {
		t.Fatalf("a busy box warned: %v", row)
	}
	saw, _ := row["saw"].(string)
	for _, want := range []string{"1 active, 0 idle, 0 paused, 1 background", "over the knee", "the shared cache is building"} {
		if !strings.Contains(saw, want) {
			t.Errorf("row %q lacks %q", saw, want)
		}
	}
	l, _ := obj["load"].(map[string]any)
	if l["readout_only"] != true || l["under_knee"] != false || l["shared_cache_building"] != true || l["demand_cores"] != 0.79 {
		t.Fatalf("load %v", l)
	}
}

// A build under a CPU limit beside idle CPUs: the row shows the box's pressure and says that it holds no device.
func TestDoctorSaysWhichPressureHoldsNoDevice(t *testing.T) {
	obj, row := doctorLoad(t, func(context.Context, []load.Unit) (load.Sample, error) {
		return load.Sample{Host: load.Host{VCPUs: 16, WindowS: 1, Busy: 0.33, CPUSome: 85, DevicesCPUSome: 0.04, MemTotal: 62 << 30, MemAvailable: 40 << 30}}, nil
	})
	saw, _ := row["saw"].(string)
	l, _ := obj["load"].(map[string]any)
	if !strings.Contains(saw, "psi cpu some 85 (knee 83); busy 0.33") || !strings.Contains(saw, "that pressure holds no device") ||
		strings.Contains(saw, "over the knee") || l["under_knee"] != true || l["cpu_pressure"] != 0.04 {
		t.Fatalf("%q\n%v", saw, l)
	}
}

// The row says how many CPUs the devices may use, and the limit when these are not all.
func TestDoctorSaysHowManyCPUsTheDevicesMayUse(t *testing.T) {
	for name, tc := range map[string]struct {
		why, want, not string
		cpus           float64
	}{
		"under a limit": {cpus: 1.5, why: "a CPU limit: this container may use 1.5 of 16 CPUs",
			want: "at the knee of 1.5 CPUs; psi", not: "of 16 CPUs; psi"},
		"all of them": {cpus: 16, want: "at the knee of 16 CPUs; psi", not: "limit"},
	} {
		_, row := doctorLoad(t, func(context.Context, []load.Unit) (load.Sample, error) {
			return load.Sample{Host: load.Host{VCPUs: 16, CPUs: tc.cpus, CPUsWhy: tc.why, WindowS: 1, MemTotal: 62 << 30, MemAvailable: 40 << 30}}, nil
		})
		saw, _ := row["saw"].(string)
		if !strings.Contains(saw, tc.want) || !strings.Contains(saw, tc.why) || strings.Contains(saw, tc.not) {
			t.Errorf("%s: %q", name, saw)
		}
	}
}

// A reading that fails is said in the row, with no readout, and is no fault either.
func TestDoctorSaysWhenTheLoadCannotBeRead(t *testing.T) {
	obj, row := doctorLoad(t, func(context.Context, []load.Unit) (load.Sample, error) {
		return load.Sample{}, errors.New("open stat: no such file")
	})
	saw, _ := row["saw"].(string)
	if _, ok := obj["load"]; ok || row["status"] != "ok" || !strings.Contains(saw, "not read (open stat") {
		t.Fatalf("%v / %v", row, obj["load"])
	}
}

// The box's load knows which devices sleep between their calls from their session records: one that is starting does not yet, and one
// without the setting never does.
func TestTheLoadKnowsWhichDevicesSleepBetweenCalls(t *testing.T) {
	docs := map[string]string{}
	for dev, more := range map[string]string{
		"asks":     `"state":"ready","sleep_idle_s":3`,
		"starting": `"state":"relaunching","sleep_idle_s":3`,
		"off":      `"state":"ready","sleep_idle_s":0`,
		"plain":    `"state":"ready"`,
	} {
		docs[dev] = `{"id":"s-` + dev + `","device":"` + dev + `","unit":"` + loadUnitD1 + `","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,` + more + `}`
	}
	reads := psReads(t, docs)
	all, err := reads.load(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	units := reads.loadUnits(t.Context(), all)
	if len(units) != 4 {
		t.Fatalf("%+v", units)
	}
	for _, u := range units {
		if u.Sleeps != (u.Device == "asks") {
			t.Errorf("%s sleeps: %v", u.Device, u.Sleeps)
		}
	}
}
