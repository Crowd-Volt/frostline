//go:build linux

package appstore

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/internal/plist"
	"frostline/ports"
)

// convertBytes runs the conversion of one file on its own: inspect, then write.
func convertBytes(t *testing.T, in []byte, plan signPlan) ([]byte, error) {
	t.Helper()
	p := filepath.Join(t.TempDir(), "image")
	if err := os.WriteFile(p, in, 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(p) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	img, err := inspectDevice(f, int64(len(in)))
	if err != nil {
		return nil, err
	}
	var out bytes.Buffer
	if err := writeImage(f, img, &out, plan); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

func TestADeviceImageIsRetaggedForTheSimulatorAndSignedAgain(t *testing.T) {
	in := buildMachO(t, deviceSpec())
	out, err := convertBytes(t, in, signPlan{identifier: "com.example.demo", entitlements: simulatorEntitlements([]byte(deviceSpec().entitlements))})
	if err != nil || out == nil {
		t.Fatalf("convert: %v", err)
	}
	got := verifySimulatorImage(t, out)
	if got.platform != platformIOSSim || got.minos != v(17, 0) || got.sdk != v(26, 5) {
		t.Fatalf("platform %d minos %s sdk %s", got.platform, dotted(got.minos), dotted(got.sdk))
	}
	if got.identifier != "com.example.demo" || got.execFlags != csExecSegMainBinary {
		t.Fatalf("identifier %q exec flags %#x", got.identifier, got.execFlags)
	}
	// Only the platform word and the signature's sizes change in the header; the code is the same bytes.
	same := bytes.Equal(out[fixtureText:fixtureLinkedit+0x80], in[fixtureText:fixtureLinkedit+0x80]) //nolint:nilaway // buildMachO returns at least its header pages
	if !same {
		t.Fatal("the image's code or tables changed")
	}
	ents := string(got.entitlements)
	for _, kept := range []string{"application-identifier", "com.apple.developer.team-identifier", "keychain-access-groups", "group.com.example"} {
		if !strings.Contains(ents, kept) {
			t.Errorf("entitlement %s was dropped:\n%s", kept, ents)
		}
	}
	for _, dropped := range []string{"com.apple.private", "platform-application"} {
		if strings.Contains(ents, dropped) {
			t.Errorf("entitlement %s was kept", dropped)
		}
	}
	again, err := convertBytes(t, in, signPlan{identifier: "com.example.demo", entitlements: simulatorEntitlements([]byte(deviceSpec().entitlements))})
	if err != nil || !bytes.Equal(again, out) {
		t.Fatal("the conversion is not deterministic")
	}
}

func TestAnOldVersionMinCommandBecomesASimulatorBuildVersion(t *testing.T) {
	s := deviceSpec()
	s.versionMin, s.minos, s.sdk = true, v(10, 0), v(12, 1)
	out, err := convertBytes(t, buildMachO(t, s), signPlan{identifier: "x"})
	if err != nil {
		t.Fatal(err)
	}
	if got := verifySimulatorImage(t, out); got.platform != platformIOSSim || got.minos != v(10, 0) || got.sdk != v(12, 1) {
		t.Fatalf("got %+v", got)
	}
	s.headerPadBytes = 4 // the linker left 4 bytes: not enough to grow by 8
	if _, err = convertBytes(t, buildMachO(t, s), signPlan{identifier: "x"}); err == nil || !strings.Contains(err.Error(), "no room") {
		t.Fatalf("no padding: %v", err)
	}
}

func TestAnUnsignedDeviceImageGetsASignature(t *testing.T) {
	s := deviceSpec()
	s.unsigned = true
	out, err := convertBytes(t, buildMachO(t, s), signPlan{identifier: "com.example.demo"})
	if err != nil {
		t.Fatal(err)
	}
	if got := verifySimulatorImage(t, out); got.platform != platformIOSSim || got.identifier != "com.example.demo" {
		t.Fatalf("got %+v", got)
	}
}

func TestAFatFileKeepsOnlyItsArm64Image(t *testing.T) {
	arm64 := buildMachO(t, deviceSpec())
	e := deviceSpec()
	e.subtype = cpuSubtypeARM64E
	arm64e := buildMachO(t, e)
	for name, fat := range map[string][]byte{
		"arm64e then arm64": fatOf([][]byte{arm64e, arm64}, [][2]uint32{{cpuARM64, cpuSubtypeARM64E}, {cpuARM64, 0}}),
		"armv7 then arm64":  fatOf([][]byte{thin32(mhDylib), arm64}, [][2]uint32{{cpuARM, 9}, {cpuARM64, 0}}),
	} {
		t.Run(name, func(t *testing.T) {
			out, err := convertBytes(t, fat, signPlan{identifier: "x"})
			if err != nil {
				t.Fatal(err)
			}
			want, _ := convertBytes(t, arm64, signPlan{identifier: "x"})
			if !bytes.Equal(out, want) {
				t.Fatal("the fat file did not become its converted arm64 image")
			}
		})
	}
	// A fat file whose arm64 image is already a simulator one is cut down and otherwise left as it is.
	sim := deviceSpec()
	sim.platform = platformIOSSim
	simImage := buildMachO(t, sim)
	out, err := convertBytes(t, fatOf([][]byte{arm64e, simImage}, [][2]uint32{{cpuARM64, cpuSubtypeARM64E}, {cpuARM64, 0}}), signPlan{identifier: "x"})
	if err != nil || !bytes.Equal(out, simImage) {
		t.Fatalf("simulator slice: %v", err)
	}
}

// thin32 is a 32-bit armv7 image header of the given file type.
func thin32(fileType uint32) []byte {
	b := make([]byte, 64)
	binary.LittleEndian.PutUint32(b, machMagic32)
	binary.LittleEndian.PutUint32(b[4:], cpuARM)
	binary.LittleEndian.PutUint32(b[8:], 9)
	binary.LittleEndian.PutUint32(b[12:], fileType)
	return b
}

func TestImagesWithNoArm64CodeAreRefused(t *testing.T) {
	e := deviceSpec()
	e.subtype = cpuSubtypeARM64E
	w := deviceSpec()
	w.cpu = cpuARM64_32
	for name, c := range map[string]struct {
		want string
		in   []byte
	}{
		"thin arm64e":          {"is built only for arm64e", buildMachO(t, e)},
		"fat arm64e":           {"is built only for arm64e", fatOf([][]byte{buildMachO(t, e)}, [][2]uint32{{cpuARM64, cpuSubtypeARM64E}})},
		"fat armv7 and arm64e": {"is built only for arm64e", fatOf([][]byte{thin32(mhDylib), buildMachO(t, e)}, [][2]uint32{{cpuARM, 9}, {cpuARM64, cpuSubtypeARM64E}})},
		"thin arm64_32":        {"arm64_32", buildMachO(t, w)},
		"fat arm64_32":         {"arm64_32", fatOf([][]byte{buildMachO(t, w)}, [][2]uint32{{cpuARM64_32, 1}})},
		"thin armv7":           {"32-bit", thin32(mhExecute)},
		"fat armv7 only":       {"32-bit", fatOf([][]byte{thin32(mhDylib)}, [][2]uint32{{cpuARM, 9}})},
	} {
		t.Run(name, func(t *testing.T) {
			if _, err := convertBytes(t, c.in, signPlan{identifier: "x"}); err == nil || !strings.Contains(err.Error(), c.want) {
				t.Fatalf("got %v, want %q", err, c.want)
			}
		})
	}
}

// bplist is a binary property list of one dictionary of string, string-array and boolean values, written here byte by byte.
func bplist(t *testing.T, keys []string, values []any) []byte {
	t.Helper()
	var objs [][]byte
	add := func(b []byte) int { objs = append(objs, b); return len(objs) - 1 }
	str := func(s string) int {
		if len(s) >= 15 {
			return add(append([]byte{0x5f, 0x10, byte(len(s))}, s...))
		}
		return add(append([]byte{0x50 | byte(len(s))}, s...))
	}
	top := add(nil)
	var refs []byte
	for _, k := range keys {
		refs = append(refs, byte(str(k)))
	}
	for _, val := range values {
		switch x := val.(type) {
		case string:
			refs = append(refs, byte(str(x)))
		case bool:
			refs = append(refs, byte(add([]byte{map[bool]byte{false: 0x08, true: 0x09}[x]})))
		case []string:
			var items []byte
			for _, s := range x {
				items = append(items, byte(str(s)))
			}
			refs = append(refs, byte(add(append([]byte{0xa0 | byte(len(items))}, items...))))
		}
	}
	objs[top] = append([]byte{0xd0 | byte(len(keys))}, refs...) //nolint:nilaway // add(nil) made objs[top]
	out := []byte("bplist00")
	var offsets []byte
	for _, o := range objs {
		offsets = append(offsets, byte(len(out)))
		out = append(out, o...)
	}
	if len(out) > 250 {
		t.Fatal("fixture too large for 1-byte offsets")
	}
	table := len(out)
	out = append(out, offsets...)
	trailer := make([]byte, 32)
	copy(trailer[6:], []byte{1, 1}) // offset and reference sizes
	binary.BigEndian.PutUint64(trailer[8:], uint64(len(objs)))
	binary.BigEndian.PutUint64(trailer[24:], uint64(table)) //nolint:gosec // a test file
	return append(out, trailer...)
}

func devicePlistBinary(t *testing.T, id, exe string) []byte {
	t.Helper()
	return bplist(t, []string{"CFBundleIdentifier", "CFBundleExecutable", "CFBundleSupportedPlatforms", "DTPlatformName", "DTSDKName", "UIRequiresFullScreen"},
		[]any{id, exe, []string{"iPhoneOS"}, "iphoneos", "iphoneos26.5", true})
}

func TestADeviceInfoPlistSaysSimulatorAndKeepsEverythingElse(t *testing.T) {
	out, changed, err := simulatorPlist(devicePlistBinary(t, "com.example.demo", "Demo"))
	if err != nil || !changed {
		t.Fatalf("changed %v err %v", changed, err)
	}
	top, err := plist.Decode(out)
	d, ok := top.(*plist.Dict)
	if err != nil || !ok {
		t.Fatalf("the rewritten plist does not read back: %v", err)
	}
	want := map[string]plist.Value{"CFBundleIdentifier": plist.String("com.example.demo"), "CFBundleExecutable": plist.String("Demo"),
		"DTPlatformName": plist.String("iphonesimulator"), "DTSDKName": plist.String("iphonesimulator26.5"), "UIRequiresFullScreen": plist.Bool(true)}
	for k, w := range want {
		if got, _ := d.Get(k); got != w {
			t.Errorf("%s = %v, want %v", k, got, w)
		}
	}
	if got, _ := d.Get("CFBundleSupportedPlatforms"); !reflect.DeepEqual(got, plist.Array{plist.String("iPhoneSimulator")}) {
		t.Errorf("CFBundleSupportedPlatforms = %v", got)
	}
	if strings.Join(d.Keys, ",") != "CFBundleIdentifier,CFBundleExecutable,CFBundleSupportedPlatforms,DTPlatformName,DTSDKName,UIRequiresFullScreen" {
		t.Errorf("key order %v", d.Keys)
	}
	if _, changed, _ = simulatorPlist([]byte(plistXML)); changed {
		t.Error("a simulator Info.plist was rewritten")
	}
}

// deviceApp is a device build's bundle: Info.plist (binary, as Xcode writes it), the executable, a framework, an extension, a
// watchOS companion, the provisioning profile and the resource seal.
func deviceApp(t *testing.T, exe machoSpec) []entry {
	t.Helper()
	fw, appex, watch := deviceSpec(), deviceSpec(), deviceSpec()
	fw.fileType, fw.encryption, fw.entitlements, fw.identifier = mhDylib, false, "", "com.example.Kit"
	appex.identifier = "com.example.demo.share"
	watch.cpu, watch.platform = cpuARM64_32, 4
	return []entry{
		{name: "Info.plist", body: string(devicePlistBinary(t, "com.example.demo", "Demo"))},
		{name: "Demo", body: string(buildMachO(t, exe)), mode: 0o755},
		{name: "embedded.mobileprovision", body: "profile"},
		{name: "_CodeSignature", typeflag: tar.TypeDir, mode: 0o755},
		{name: "_CodeSignature/CodeResources", body: "seal"},
		{name: "Frameworks", typeflag: tar.TypeDir, mode: 0o755},
		{name: "Frameworks/Kit.framework", typeflag: tar.TypeDir, mode: 0o755},
		{name: "Frameworks/Kit.framework/Info.plist", body: string(devicePlistBinary(t, "com.example.Kit", "Kit"))},
		{name: "Frameworks/Kit.framework/Kit", body: string(buildMachO(t, fw)), mode: 0o755},
		{name: "PlugIns", typeflag: tar.TypeDir, mode: 0o755},
		{name: "PlugIns/Share.appex", typeflag: tar.TypeDir, mode: 0o755},
		{name: "PlugIns/Share.appex/Info.plist", body: string(devicePlistBinary(t, "com.example.demo.share", "Share"))},
		{name: "PlugIns/Share.appex/Share", body: string(buildMachO(t, appex)), mode: 0o755},
		{name: "Watch", typeflag: tar.TypeDir, mode: 0o755},
		{name: "Watch/W.app", typeflag: tar.TypeDir, mode: 0o755},
		{name: "Watch/W.app/W", body: string(buildMachO(t, watch)), mode: 0o755},
		{name: "Base.lproj", typeflag: tar.TypeDir, mode: 0o755},
		{name: "Base.lproj/Main.strings", body: "x"},
	}
}

func ipaOf(t *testing.T, entries []entry) []byte {
	t.Helper()
	var b bytes.Buffer
	zw := zip.NewWriter(&b)
	_, _ = zw.Create("Payload/")
	_, _ = zw.Create("Payload/Demo.app/")
	for _, e := range entries {
		if e.typeflag == tar.TypeDir {
			_, _ = zw.Create("Payload/Demo.app/" + e.name + "/")
			continue
		}
		h := &zip.FileHeader{Name: "Payload/Demo.app/" + e.name, Method: zip.Deflate}
		mode := os.FileMode(0o644)
		if e.mode != 0 {
			mode = os.FileMode(e.mode) //nolint:gosec // a test file's mode
		}
		h.SetMode(mode)
		w, err := zw.CreateHeader(h)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = w.Write([]byte(e.body))
	}
	zipFile(t, zw, "SwiftSupport/iphoneos/README", "x")
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

func xcarchiveOf(entries []entry) []entry {
	out := []entry{{name: "Info.plist", body: "<plist><dict/></plist>"}, {name: "Products", typeflag: tar.TypeDir, mode: 0o755},
		{name: "Products/Applications", typeflag: tar.TypeDir, mode: 0o755}, {name: "Products/Applications/Demo.app", typeflag: tar.TypeDir, mode: 0o755},
		{name: "dSYMs", typeflag: tar.TypeDir, mode: 0o755}, {name: "dSYMs/Demo.app.dSYM", typeflag: tar.TypeDir, mode: 0o755}}
	for _, e := range entries {
		e.name = "Products/Applications/Demo.app/" + e.name
		out = append(out, e)
	}
	return out
}

func checkInstalledDeviceApp(t *testing.T, app string) {
	t.Helper()
	read := func(rel string) []byte {
		b, err := os.ReadFile(filepath.Join(app, rel)) //nolint:gosec // the test's registry
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	info := read("Info.plist")
	if !bytes.Contains(info, []byte("<string>iPhoneSimulator</string>")) || !bytes.Contains(info, []byte("<string>iphonesimulator</string>")) {
		t.Fatalf("Info.plist still says device:\n%s", info)
	}
	exe := verifySimulatorImage(t, read("Demo"))
	infoSum := sha256.Sum256(info)
	if exe.identifier != "com.example.demo" || !bytes.Equal(exe.infoHash, infoSum[:]) || !bytes.Contains(exe.entitlements, []byte("keychain-access-groups")) ||
		bytes.Contains(exe.entitlements, []byte("com.apple.private")) {
		t.Fatalf("executable signature %+v", exe)
	}
	if kit := verifySimulatorImage(t, read("Frameworks/Kit.framework/Kit")); kit.identifier != "com.example.Kit" || kit.entitlements != nil || kit.execFlags != 0 {
		t.Fatalf("framework signature %+v", kit)
	}
	if share := verifySimulatorImage(t, read("PlugIns/Share.appex/Share")); share.identifier != "com.example.demo.share" || share.entitlements == nil {
		t.Fatalf("extension signature %+v", share)
	}
	if !bytes.Contains(read("Frameworks/Kit.framework/Info.plist"), []byte("iPhoneSimulator")) {
		t.Fatal("the framework's Info.plist still says device")
	}
	watch := read("Watch/W.app/W")
	if binary.LittleEndian.Uint32(watch[4:]) != cpuARM64_32 {
		t.Fatal("the watchOS companion was changed")
	}
	for _, gone := range []string{"embedded.mobileprovision", "_CodeSignature"} {
		if _, err := os.Lstat(filepath.Join(app, gone)); err == nil {
			t.Errorf("%s was kept", gone)
		}
	}
	if st, err := os.Stat(filepath.Join(app, "Demo")); err != nil || st.Mode().Perm()&0o100 == 0 {
		t.Fatalf("the executable lost its mode: %v", err)
	}
}

func TestADeviceBuildIsAddedAsASimulatorBuild(t *testing.T) {
	cases := map[string]func(t *testing.T, s Store) (ports.StagedApp, error){
		"an .ipa": func(t *testing.T, s Store) (ports.StagedApp, error) {
			return s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, ipaOf(t, deviceApp(t, deviceSpec())))), Shown: "Demo.ipa"})
		},
		"an .xcarchive folder": func(t *testing.T, s Store) (ports.StagedApp, error) {
			return stage(t, s, tarOf(t, xcarchiveOf(deviceApp(t, deviceSpec()))), "Demo.xcarchive")
		},
		"a device .app folder": func(t *testing.T, s Store) (ports.StagedApp, error) {
			return stage(t, s, tarOf(t, deviceApp(t, deviceSpec())), "Demo.app")
		},
	}
	for name, stageIt := range cases {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			st, err := stageIt(t, s)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = st.Close() }()
			added, err := s.Install(st, &ports.AppPlan{})
			if err != nil {
				t.Fatalf("install: %v", err)
			}
			if added.Name != "Demo" || added.Info == nil || *added.Info.BundleID != "com.example.demo" {
				t.Fatalf("added %+v", added)
			}
			checkInstalledDeviceApp(t, added.Path)
		})
	}
}

func TestDeviceBuildsThatCannotRunAreRefusedWithTheReason(t *testing.T) {
	const runtime = `{"kind": "frostline-machine", "generation": {"runtime_version": "26.5"}}`
	encrypted := deviceSpec()
	encrypted.cryptid = 1
	arm64e := deviceSpec()
	arm64e.subtype = cpuSubtypeARM64E
	newer := deviceSpec()
	newer.minos = v(27, 0)
	for name, c := range map[string]struct { //nolint:govet // a test table
		app        []entry
		what, next string
	}{
		"an App Store download (FairPlay)": {deviceApp(t, encrypted), "Demo.app is encrypted by the App Store (FairPlay), so it cannot run here.", "an Xcode archive or export"},
		"an arm64e-only executable":        {deviceApp(t, arm64e), "Demo.app: Demo is built only for arm64e.", "ARCHS=arm64"},
		"built for a newer iOS":            {deviceApp(t, newer), "Demo.app is built for iOS 27.0 or later; this Frostline runs iOS 26.5.", "IPHONEOS_DEPLOYMENT_TARGET"},
		"an encrypted framework": {func() []entry {
			app := deviceApp(t, deviceSpec())
			fw := deviceSpec()
			fw.fileType, fw.cryptid = mhDylib, 1
			app[8].body = string(buildMachO(t, fw))
			return app
		}(), "Demo.app is encrypted by the App Store (FairPlay), so it cannot run here.", "never"},
		"an executable that is no Mach-O": {[]entry{{name: "Info.plist", body: string(devicePlistBinary(t, "com.example.demo", "Demo"))}, {name: "Demo", body: "x", mode: 0o755}},
			"Demo.app is a device build (iPhoneOS), and its executable Demo is not an arm64 Mach-O file.", "simulator build"},
	} {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			write(t, filepath.Join(s.State, "machine.json"), runtime)
			st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, ipaOf(t, c.app))), Shown: "Demo.ipa"})
			if err == nil { // the deployment target is checked at install, the rest while staged
				defer func() { _ = st.Close() }()
				_, err = s.Install(st, &ports.AppPlan{})
			}
			e := refusal(t, err)
			if e.What != c.what || !strings.Contains(e.Step.Said("").Hint+e.Why, c.next) {
				t.Fatalf("got %q / %q / %+v", e.What, e.Why, e.Step.Said(""))
			}
			if _, ok := s.Existing("Demo"); ok {
				t.Fatal("a refused build was filed")
			}
		})
	}
}

func TestASimulatorBuildIsFiledByteForByte(t *testing.T) {
	sim := deviceSpec()
	sim.platform, sim.encryption = platformIOSSim, false
	exe := buildMachO(t, sim)
	app := []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: string(exe), mode: 0o755},
		{name: "_CodeSignature", typeflag: tar.TypeDir, mode: 0o755}, {name: "_CodeSignature/CodeResources", body: "seal"}}
	s := testStore(t)
	st := mustStage(t, s, tarOf(t, app))
	defer func() { _ = st.Close() }()
	added, err := s.Install(st, &ports.AppPlan{})
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range app {
		if e.typeflag == tar.TypeDir {
			continue
		}
		got, err := os.ReadFile(filepath.Join(added.Path, e.name)) //nolint:gosec // the test's registry
		if err != nil || string(got) != e.body {
			t.Fatalf("%s changed: %v", e.name, err)
		}
	}
}

// Files a device never runs are left as they are, whatever their CPU: they must not refuse the app.
func TestFilesTheLoaderNeverMapsAreLeftAlone(t *testing.T) {
	x86 := deviceSpec()
	x86.cpu = 0x01000007
	object := deviceSpec()
	object.subtype, object.fileType = cpuSubtypeARM64E, 1 // an arm64e object file
	java := make([]byte, 64)
	binary.BigEndian.PutUint32(java, fatMagic)
	binary.BigEndian.PutUint32(java[4:], 0x00000034) // a class file's version: 52 "architectures"
	for name, in := range map[string][]byte{
		"an x86_64 dylib":         buildMachO(t, x86),
		"an arm64e object file":   buildMachO(t, object),
		"a 32-bit object file":    thin32(1),
		"a Java class file":       java,
		"a fat x86_64-only image": fatOf([][]byte{buildMachO(t, x86)}, [][2]uint32{{0x01000007, 3}}),
	} {
		t.Run(name, func(t *testing.T) {
			if _, err := convertBytes(t, in, signPlan{identifier: "x"}); !errors.Is(err, errLeaveAlone) {
				t.Fatalf("got %v, want it left alone", err)
			}
		})
	}
}

// A device build that `up PATH` uploads again is the build already in the registry (SameBuild), not a new one to install.
func TestADeviceBuildUploadedAgainIsTheSameBuild(t *testing.T) {
	s := testStore(t)
	app := deviceApp(t, deviceSpec())
	st := mustStage(t, s, tarOf(t, app))
	added, err := s.Install(st, &ports.AppPlan{})
	_ = st.Close()
	if err != nil {
		t.Fatal(err)
	}
	again := mustStage(t, s, tarOf(t, app))
	defer func() { _ = again.Close() }()
	if same := s.SameBuild(added.Name, again); same == nil {
		t.Fatal("the same device build staged again is not the installed build")
	}
}

func TestADeviceBuildWhoseInfoPlistCannotBeRewrittenIsRefused(t *testing.T) {
	dup := strings.Replace(plistXML, "<string>iPhoneSimulator</string>", "<string>iPhoneOS</string>", 1)
	dup = strings.Replace(dup, "</dict>", "<key>CFBundleShortVersionString</key><string>1.3</string></dict>", 1) // a key twice
	s := testStore(t)
	st, err := stage(t, s, tarOf(t, []entry{{name: "Info.plist", body: dup}, {name: "Demo", body: string(buildMachO(t, deviceSpec())), mode: 0o755}}), "Demo.app")
	if e := refusal(t, err); st != nil || !strings.Contains(e.What, "its Info.plist cannot be read") {
		t.Fatalf("got %+v", e)
	}
}
