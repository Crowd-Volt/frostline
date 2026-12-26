//go:build linux

package appstore

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/nextstep"
	"frostline/ports"
)

// thinImage is an arm64 MH_EXECUTE header with one LC_BUILD_VERSION (or none when platform is 0), packed versions as given.
func thinImage(cpu, platform, minos, sdk uint32) []byte {
	le := binary.LittleEndian
	var cmds []byte
	ncmds := uint32(0)
	if platform != 0 {
		cmd := make([]byte, 24)
		le.PutUint32(cmd[0:], lcBuildVersion)
		le.PutUint32(cmd[4:], 24)
		le.PutUint32(cmd[8:], platform)
		le.PutUint32(cmd[12:], minos)
		le.PutUint32(cmd[16:], sdk)
		cmds, ncmds = append(cmds, cmd...), 1
	}
	head := make([]byte, machHeader64)
	le.PutUint32(head[0:], machMagic64)
	le.PutUint32(head[4:], cpu)
	le.PutUint32(head[12:], 2) // MH_EXECUTE
	le.PutUint32(head[16:], ncmds)
	le.PutUint32(head[20:], uint32(len(cmds))) //nolint:gosec // a test image
	return append(append(head, cmds...), make([]byte, 64)...)
}

// fatImage is a fat file of an x86_64 stand-in and the given arm64 image.
func fatImage(arm64 []byte) []byte {
	be := binary.BigEndian
	const off = 256
	out := make([]byte, off)
	be.PutUint32(out[0:], fatMagic)
	be.PutUint32(out[4:], 2)
	be.PutUint32(out[8:], 0x01000007) // CPU_TYPE_X86_64, pointing at nothing useful
	be.PutUint32(out[16:], off)
	be.PutUint32(out[28:], cpuARM64)
	be.PutUint32(out[36:], off)
	be.PutUint32(out[40:], uint32(len(arm64))) //nolint:gosec // a test image
	return append(out, arm64...)
}

func v(major, minor uint32) uint32 { return major<<16 | minor<<8 }

// optIn is a machine record of the 26.5 default derived for kit recipe "k", with an opt-in iOS 27.2 derived for kit recipe its.
func optIn(its string) string {
	return `{"kind": "frostline-machine", "kit_recipe_sha256": "k", "generation": {"runtime_version": "26.5"}, "runtimes": ` +
		`{"ios-27.2-24B8117-arm64": {"kit_recipe_sha256": "` + its + `", "generation": {"runtime_version": "27.2"}}}}`
}

func TestAnAppBuiltForANewerIOSThanTheRuntimeIsRefused(t *testing.T) {
	const runtime = `{"kind": "frostline-machine", "generation": {"runtime_version": "26.5", "runtime_build": "23F77"}}`
	for name, c := range map[string]struct { //nolint:govet // a test table
		exe     []byte
		machine string
		refused string
	}{
		"built for iOS 27": {thinImage(cpuARM64, platformIOSSim, v(27, 0), v(27, 2)), runtime,
			"Demo.app is built for iOS 27.0 or later; this Frostline runs iOS 26.5."},
		"fat, the arm64 slice built for iOS 26.6": {fatImage(thinImage(cpuARM64, platformIOSSim, v(26, 6), v(26, 6))), runtime,
			"Demo.app is built for iOS 26.6 or later; this Frostline runs iOS 26.5."},
		"a patch release above the runtime": {thinImage(cpuARM64, platformIOSSim, v(26, 5)|1, v(26, 5)), runtime,
			"Demo.app is built for iOS 26.5.1 or later; this Frostline runs iOS 26.5."},
		"built for exactly the runtime":         {thinImage(cpuARM64, platformIOSSim, v(26, 5), v(26, 5)), runtime, ""},
		"a newer SDK, an older target":          {thinImage(cpuARM64, platformIOSSim, v(17, 0), v(27, 2)), runtime, ""},
		"no LC_BUILD_VERSION":                   {thinImage(cpuARM64, 0, 0, 0), runtime, ""},
		"another platform (macOS)":              {thinImage(cpuARM64, 1, v(27, 0), v(27, 0)), runtime, ""},
		"no processor we know":                  {thinImage(0x01000063, platformIOSSim, v(27, 0), v(27, 0)), runtime, ""},
		"not a Mach-O":                          {[]byte("binary"), runtime, ""},
		"a state that names no runtime":         {thinImage(cpuARM64, platformIOSSim, v(27, 0), v(27, 2)), "", ""},
		"a machine record without a generation": {thinImage(cpuARM64, platformIOSSim, v(27, 0), v(27, 2)), `{"kind": "frostline-machine"}`, ""},
		// only the default runtime counts, which a plain up launches; no opt-in derived beside it widens app add
		"an opt-in iOS 27.2 for this kit": {thinImage(cpuARM64, platformIOSSim, v(27, 0), v(27, 2)), optIn("k"),
			"Demo.app is built for iOS 27.0 or later; this Frostline runs iOS 26.5."},
		"an opt-in iOS 27.2 for another kit": {thinImage(cpuARM64, platformIOSSim, v(27, 0), v(27, 2)), optIn("old"),
			"Demo.app is built for iOS 27.0 or later; this Frostline runs iOS 26.5."},
	} {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			if c.machine != "" {
				write(t, filepath.Join(s.State, "machine.json"), c.machine)
			}
			st, err := stage(t, s, tarOf(t, []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: string(c.exe), mode: 0o755}}), "Demo.app")
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = st.Close() }()
			_, err = s.Install(st, &ports.AppPlan{Source: "/x y/Demo.app", Start: startsUp})
			if c.refused == "" {
				if err != nil {
					t.Fatalf("refused: %v", err)
				}
				return
			}
			e := refusal(t, err)
			if e.Class != "usage" || e.What != c.refused {
				t.Fatalf("got %+v, want %q", e, c.refused)
			}
			said := e.Step.Said("d3")
			if c.machine == optIn("k") { // the iOS it needs is set up here
				if said.Next != "frostline --device d3 up '/x y/Demo.app' --runtime 27.2" {
					t.Fatalf("next %q", said.Next)
				}
			} else if said.Next != "" || !strings.Contains(said.Hint, "IPHONEOS_DEPLOYMENT_TARGET") || !strings.Contains(said.Hint, "26.5 or lower") {
				t.Fatalf("%+v names no build setting", said)
			}
			if !strings.Contains(e.Why, "LC_BUILD_VERSION minos") {
				t.Fatalf("why %q", e.Why)
			}
			if _, ok := s.Existing("Demo"); ok {
				t.Fatal("a refused bundle was filed")
			}
		})
	}
}

// startsUp is what an up says to start its app on the iOS it needs.
func startsUp(app string, flag ...string) nextstep.Step {
	return nextstep.Frostline(append([]string{"up", app}, flag...)...)
}

// A build with no arm64 code is refused before the start, naming what it is built for and what runs here: by the add,
// and by a launch of one that is filed already.
func TestABuildWithoutARM64CodeIsRefused(t *testing.T) {
	const x86, i386 = 0x01000007, 7
	intel := thinImage(x86, platformIOSSim, v(17, 0), v(26, 0))
	both := fatImage(intel)
	binary.BigEndian.PutUint32(both[16:], 256)
	binary.BigEndian.PutUint32(both[20:], uint32(len(intel))) //nolint:gosec // a test image
	binary.BigEndian.PutUint32(both[8:], i386)
	binary.BigEndian.PutUint32(both[28:], x86)
	universal := fatImage(thinImage(cpuARM64, platformIOSSim, v(17, 0), v(26, 0)))
	binary.BigEndian.PutUint32(universal[20:], 8)
	for name, c := range map[string]struct {
		only string
		exe  []byte
	}{
		"Intel only":                 {only: "x86_64", exe: intel},
		"two Intel processors":       {only: "i386 and x86_64", exe: both},
		"Intel and arm64":            {exe: universal},
		"arm64":                      {exe: thinImage(cpuARM64, platformIOSSim, v(17, 0), v(26, 0))},
		"no Mach-O":                  {exe: []byte("#!/bin/sh\n")},
		"a Java class's magic":       {exe: []byte{0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 61, 0, 1, 2, 3}},
		"a header cut in the middle": {exe: intel[:6]},
	} {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			st, err := stage(t, s, tarOf(t, []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: string(c.exe), mode: 0o755}}), "Demo.app")
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = st.Close() }()
			_, err = s.Install(st, &ports.AppPlan{})
			if c.only == "" {
				if err != nil {
					t.Fatalf("refused: %v", err)
				}
				return
			}
			want := "Demo.app is built for " + c.only + " only; this device runs arm64."
			if e := refusal(t, err); e.Class != "usage" || e.What != want || !strings.Contains(e.Step.Said("").Hint, "ARCHS=arm64") {
				t.Fatalf("got %+v, want %q", e, want)
			}
			if _, ok := s.Existing("Demo"); ok {
				t.Fatal("a build that cannot run was filed")
			}
			filed := filepath.Join(s.apps(), "Old.app") // one an earlier build filed
			if err := os.MkdirAll(filed, 0o700); err != nil {
				t.Fatal(err)
			}
			write(t, filepath.Join(filed, "Info.plist"), plistXML)
			write(t, filepath.Join(filed, "Demo"), string(c.exe))
			if e := s.CheckRuns("Old", "", startsUp); e == nil || !strings.HasPrefix(e.What, "Old.app is built for "+c.only) {
				t.Fatalf("a launch of the filed one: %+v", e)
			}
		})
	}
}

// An `up --runtime` files an app that needs that runtime, and only that one: the default still refuses it, at the install and when it
// is filed already.
func TestAnAppIsCheckedAgainstTheRuntimeAsked(t *testing.T) {
	const its = "ios-27.2-24B8117-arm64"
	for name, c := range map[string]struct { //nolint:govet // a test table
		minos   uint32
		runtime string
		refused string
	}{
		"for 27.2 on 27.2":                 {v(27, 2), its, ""},
		"for 17 on 27.2":                   {v(17, 0), its, ""},
		"for 28 on 27.2":                   {v(28, 0), its, "Demo.app is built for iOS 28.0 or later; --runtime chose iOS 27.2."},
		"for 27.2 on the default":          {v(27, 2), "", "Demo.app is built for iOS 27.2 or later; this Frostline runs iOS 26.5."},
		"a runtime this state never holds": {v(27, 2), "ios-99.0-99Z99-arm64", ""}, // up refused it before; nothing is known here
	} {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			write(t, filepath.Join(s.State, "machine.json"), optIn("k"))
			st, err := stage(t, s, tarOf(t, []entry{{name: "Info.plist", body: plistXML},
				{name: "Demo", body: string(thinImage(cpuARM64, platformIOSSim, c.minos, v(27, 2))), mode: 0o755}}), "Demo.app")
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = st.Close() }()
			_, err = s.Install(st, &ports.AppPlan{Runtime: c.runtime, Source: "/x y/Demo.app", Start: startsUp})
			if c.refused != "" {
				next, hint := "", "Set the target's iOS Deployment Target"
				if c.minos <= v(27, 2) { // the runtime it needs is set up here
					next, hint = "frostline --device d3 up '/x y/Demo.app' --runtime 27.2", ""
				}
				if e := refusal(t, err); e.Class != "usage" || e.What != c.refused || e.Step.Said("d3").Next != next || !strings.HasPrefix(e.Step.Said("d3").Hint, hint) {
					t.Fatalf("got %+v, want %q, %q", e, c.refused, next)
				}
				return
			}
			if err != nil {
				t.Fatalf("refused: %v", err)
			}
			if e := s.CheckRuns("Demo", c.runtime, startsUp); e != nil {
				t.Fatalf("filed and then refused: %+v", e)
			}
			if e := s.CheckRuns("Demo", "", startsUp); (e != nil) != (c.minos > v(26, 5)) || (e != nil && e.Step.Said("").Next != "frostline up Demo --runtime 27.2") {
				t.Fatalf("on the default: %+v", e)
			}
		})
	}
	if e := testStore(t).CheckRuns("Nothing", "", startsUp); e != nil {
		t.Fatalf("an app that is not there: %+v", e)
	}
}

// The copy that a launch made is measured by its own files, whatever is filed under its name now.
func TestACopyIsCheckedAgainstTheRuntimeAsked(t *testing.T) {
	s := testStore(t)
	write(t, filepath.Join(s.State, "machine.json"), optIn("k"))
	dir := filepath.Join(s.State, "frostline-apps", "com.example.demo-0123456789ab")
	app := filepath.Join(dir, "expanded", "Demo.app")
	if err := os.MkdirAll(app, 0o700); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(app, "Info.plist"), plistXML)
	if err := os.WriteFile(filepath.Join(app, "Demo"), thinImage(cpuARM64, platformIOSSim, v(27, 2), v(27, 2)), 0o755); err != nil { //nolint:gosec // an executable
		t.Fatal(err)
	}
	filed := filepath.Join(s.State, "apps", "Demo.app") // nothing lies there
	if e := s.CopyRuns(dir, filed, "ios-27.2-24B8117-arm64", startsUp); e != nil {
		t.Fatalf("on the runtime it needs: %+v", e)
	}
	if e := s.CopyRuns(dir, filed, "", startsUp); e == nil || e.Step.Said("").Next != "frostline up "+filed+" --runtime 27.2" {
		t.Fatalf("on the default: %+v", e)
	}
}

// The refusal names the oldest runtime set up here that the app runs on: the default one without a flag, never one another kit derived.
func TestTheRuntimeAnAppRunsOn(t *testing.T) {
	const beside = `{"kit_recipe_sha256": "k", "generation": {"runtime_version": "26.5"}, "runtimes": {` +
		`"a": {"kit_recipe_sha256": "k", "generation": {"runtime_version": "28.1"}}, "b": {"kit_recipe_sha256": "k", "generation": {"runtime_version": "27.2"}},` +
		`"c": {"kit_recipe_sha256": "old", "generation": {"runtime_version": "27.0"}}, "d": {"kit_recipe_sha256": "k", "generation": {"runtime_version": "x"}}}}`
	s := testStore(t)
	if flag, ok := runtimeFor(s.State, v(17, 0)); ok || flag != nil {
		t.Fatalf("a state without a record: %q", flag)
	}
	write(t, filepath.Join(s.State, "machine.json"), beside)
	for minos, want := range map[uint32]string{v(26, 5): "", v(27, 0): "--runtime 27.2", v(27, 2): "--runtime 27.2", v(28, 0): "--runtime 28.1"} {
		if flag, ok := runtimeFor(s.State, minos); !ok || strings.Join(flag, " ") != want {
			t.Errorf("%s: %q %v, want %q", dotted(minos), flag, ok, want)
		}
	}
	if flag, ok := runtimeFor(s.State, v(29, 0)); ok {
		t.Errorf("29.0: %q", flag)
	}
}

func TestPackedVersions(t *testing.T) {
	for in, want := range map[string]uint32{"26.5": v(26, 5), "26.5.1": v(26, 5) | 1, "27.0": v(27, 0), "18.4": v(18, 4)} {
		if got, ok := packedVersion(in); !ok || got != want {
			t.Fatalf("%q = %#x %v, want %#x", in, got, ok, want)
		}
	}
	for _, bad := range []string{"", "26", "26.x", "26.5.1.2", "26.256", "-1.0"} {
		if _, ok := packedVersion(bad); ok {
			t.Fatalf("%q read as a version", bad)
		}
	}
	if dotted(v(27, 0)) != "27.0" || dotted(v(26, 5)|3) != "26.5.3" {
		t.Fatal("dotted")
	}
}

func TestAnExecutableThatIsNoFileIsUnknown(t *testing.T) {
	dir := t.TempDir()
	if _, ok := readBuildVersion(filepath.Join(dir, "missing")); ok {
		t.Fatal("a missing file read")
	}
	if err := os.Mkdir(filepath.Join(dir, "d"), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, ok := readBuildVersion(filepath.Join(dir, "d")); ok {
		t.Fatal("a folder read")
	}
}

// Malformed executables are unknown, never a refusal and never a panic.
func TestMalformedExecutablesAreUnknown(t *testing.T) {
	be, le := binary.BigEndian, binary.LittleEndian
	good := thinImage(cpuARM64, platformIOSSim, v(27, 0), v(27, 0))
	fat64 := func(off uint64) []byte {
		out := make([]byte, 8+32)
		be.PutUint32(out[0:], fatMagic64)
		be.PutUint32(out[4:], 1)
		be.PutUint32(out[8:], cpuARM64)
		be.PutUint64(out[16:], off)
		return out
	}
	withCmd := func(cmdsize uint32, ncmds uint32) []byte {
		img := append([]byte(nil), good...)
		le.PutUint32(img[16:], ncmds)
		le.PutUint32(img[machHeader64+4:], cmdsize)
		return img
	}
	hugeCmds := append([]byte(nil), good...)
	le.PutUint32(hugeCmds[20:], maxLoadCommands+1)
	pastEnd := append([]byte(nil), good...)
	le.PutUint32(pastEnd[20:], uint32(len(good))) //nolint:gosec // a test image
	manyArchs := make([]byte, 8)
	be.PutUint32(manyArchs[0:], fatMagic)
	be.PutUint32(manyArchs[4:], maxFatArchs+1)
	for name, data := range map[string][]byte{
		"empty":                             {},
		"three bytes":                       {0xcf, 0xfa, 0xed},
		"a header cut short":                good[:20],
		"fat without an arm64 slice":        fatImage(thinImage(0x01000007, platformIOSSim, v(27, 0), v(27, 0)))[:256],
		"fat64, the slice past the end":     fat64(1 << 40),
		"fat64, a negative offset":          fat64(1 << 63),
		"fat, more archs than allowed":      manyArchs,
		"load commands over the cap":        hugeCmds,
		"load commands past the end":        pastEnd,
		"a zero cmdsize":                    withCmd(0, 1),
		"a cmdsize past the commands":       withCmd(1<<20, 1),
		"a build version command too short": withCmd(16, 1),
	} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "Demo")
			if err := os.WriteFile(path, data, 0o600); err != nil {
				t.Fatal(err)
			}
			if bv, ok := readBuildVersion(path); ok {
				t.Fatalf("read %+v from a malformed file", bv)
			}
		})
	}
	// A count of commands above what the bytes hold ends the walk at the bytes; the command that is there still reads.
	path := filepath.Join(t.TempDir(), "Demo")
	if err := os.WriteFile(path, withCmd(24, 1000), 0o600); err != nil {
		t.Fatal(err)
	}
	if bv, ok := readBuildVersion(path); !ok || bv.minos != v(27, 0) {
		t.Fatalf("got %+v %v", bv, ok)
	}
}
