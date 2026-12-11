//go:build linux

package appstore

// The device-build conversion against crafted input (SEC-2638: F1 Info.plist amplification, F2 retained load commands, F3
// FairPlay in the folders the conversion leaves alone). The crafted shapes are the security reviewer's.

import (
	"archive/tar"
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
)

// binaryPlist lays out a bplist00 whose first object is the top, with 2-byte references and 4-byte offsets.
func binaryPlist(objs [][]byte) []byte {
	out := []byte("bplist00")
	var offsets []byte
	for _, o := range objs {
		offsets = binary.BigEndian.AppendUint32(offsets, uint32(len(out))) //nolint:gosec // a test file
		out = append(out, o...)
	}
	table := len(out)
	out = append(out, offsets...)
	trailer := make([]byte, 32)
	trailer[6], trailer[7] = 4, 2
	binary.BigEndian.PutUint64(trailer[8:], uint64(len(objs)))
	binary.BigEndian.PutUint64(trailer[24:], uint64(table)) //nolint:gosec // a test file
	return append(out, trailer...)
}

func asciiObject(s string) []byte {
	switch {
	case len(s) < 15:
		return append([]byte{0x50 | byte(len(s))}, s...)
	case len(s) < 256:
		return append([]byte{0x5f, 0x10, byte(len(s))}, s...)
	}
	return append([]byte{0x5f, 0x11, byte(len(s) >> 8), byte(len(s))}, s...)
}

func ref2(i int) []byte { return []byte{byte(i >> 8), byte(i)} }

// devicePlistWith is a binary Info.plist that says iPhoneOS and holds, under "X", an array of n references to strings of k
// copies of c: one string shared by every reference when shared, else n strings of their own.
func devicePlistWith(id, exe string, n, k int, c byte, shared bool) []byte {
	objs := [][]byte{nil}
	add := func(b []byte) int { objs = append(objs, b); return len(objs) - 1 }
	keys := []int{add(asciiObject("CFBundleIdentifier")), add(asciiObject("CFBundleExecutable")), add(asciiObject("CFBundleSupportedPlatforms")), add(asciiObject("X"))}
	values := []int{add(asciiObject(id)), add(asciiObject(exe))}
	values = append(values, add(append([]byte{0xa1}, ref2(add(asciiObject("iPhoneOS")))...)))
	text := strings.Repeat(string(c), k)
	one := add(asciiObject(text))
	list := []byte{0xaf, 0x11, byte(n >> 8), byte(n)}
	for i := range n {
		r := one
		if !shared && i > 0 {
			r = add(asciiObject(text))
		}
		list = append(list, ref2(r)...)
	}
	values = append(values, add(list))
	top := []byte{0xd4}
	for _, k := range keys {
		top = append(top, ref2(k)...)
	}
	for _, v := range values {
		top = append(top, ref2(v)...)
	}
	objs[0] = top
	return binaryPlist(objs)
}

func withFrameworks(t *testing.T, plists ...[]byte) []byte {
	t.Helper()
	app := deviceApp(t, deviceSpec())
	for i, p := range plists {
		dir := fmt.Sprintf("Frameworks/A%d.framework", i)
		app = append(app, entry{name: dir, typeflag: tar.TypeDir, mode: 0o755}, entry{name: dir + "/Info.plist", body: string(p)})
	}
	return ipaOf(t, app)
}

// One binary Info.plist of 60 KB referencing one string of carriage returns 60,000 times wrote 22 MB of XML (each \r is
// "&#xD;"), and six of them staged 131 MB from a 10 KB .ipa with nothing charged.
func TestAnInfoPlistThatBlowsUpAsXMLIsRefused(t *testing.T) {
	ipa := withFrameworks(t, devicePlistWith("com.example.A", "A", 60000, 69, '\r', true))
	l := &ledger{cap: 1 << 40}
	st, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, ipa)), Shown: "Demo.ipa", Grow: l.grow})
	if err == nil {
		_ = st.Close()
		t.Fatal("staged")
	}
	var appErr *ports.AppError
	if !errors.As(err, &appErr) || !strings.Contains(appErr.What, "Frameworks/A0.framework/Info.plist") {
		t.Fatalf("refusal %v", err)
	}
}

// Everything the conversion writes is charged to the add's budget, as the unpack is: the grant covers the staged tree. These
// Info.plists honestly grow about five times as XML ('&' is "&amp;"), under the refusal ratio, by about 5 MB in all.
func TestTheBudgetCoversWhatTheConversionWrites(t *testing.T) {
	var plists [][]byte
	for range 8 {
		plists = append(plists, devicePlistWith("com.example.A", "A", 2400, 60, '&', false))
	}
	l := &ledger{cap: 1 << 40}
	st, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, withFrameworks(t, plists...))), Shown: "Demo.ipa", Grow: l.grow})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = st.Close() }()
	staged, ok := st.(*Staged)
	if !ok {
		t.Fatalf("staged %T", st)
	}
	if n := treeBytes(staged.app); n > l.asked {
		t.Fatalf("the staged tree holds %d bytes; the budget was asked for %d", n, l.asked)
	}
	t.Run("and refuses when the box has no room for it", func(t *testing.T) {
		tight := &ledger{cap: l.asked - 3<<20}
		st, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, withFrameworks(t, plists...))), Shown: "Demo.ipa", Grow: tight.grow})
		if err == nil {
			_ = st.Close()
			t.Fatal("staged")
		}
		if !strings.Contains(err.Error(), "more than this box has room for") {
			t.Fatalf("refusal %v", err)
		}
	})
}

// A valid image may declare 4 MiB of load commands that compress to almost nothing; listing 48 of them held 192 MiB of heads
// at once. The list keeps none.
func TestListingImagesHoldsNoLoadCommands(t *testing.T) {
	const files, cmds = 48, 4 << 20
	app := filepath.Join(t.TempDir(), "Demo.app")
	if err := os.MkdirAll(app, 0o755); err != nil { //nolint:gosec // a test folder
		t.Fatal(err)
	}
	le := binary.LittleEndian
	for i := range files {
		h := make([]byte, 40)
		le.PutUint32(h[0:], machMagic64)
		le.PutUint32(h[4:], cpuARM64)
		le.PutUint32(h[12:], mhDylib)
		le.PutUint32(h[16:], 1)
		le.PutUint32(h[20:], cmds)
		le.PutUint32(h[32:], 0x99) // one unknown command spanning all of sizeofcmds
		le.PutUint32(h[36:], cmds)
		p := filepath.Join(app, fmt.Sprintf("lib%d.dylib", i))
		if err := os.WriteFile(p, h, 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Truncate(p, 32+cmds); err != nil { // sparse
			t.Fatal(err)
		}
	}
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	images, _, err := deviceFiles(app)
	if err != nil || len(images) != files {
		t.Fatalf("%d images, %v", len(images), err)
	}
	runtime.GC()
	runtime.ReadMemStats(&after)
	if grew := int64(after.HeapAlloc) - int64(before.HeapAlloc); grew > 32<<20 { //nolint:gosec // heap sizes
		t.Fatalf("listing %d images holds %d MiB", files, grew>>20)
	}
	runtime.KeepAlive(images)
}

// The conversion leaves Watch/ and every _CodeSignature/ as they are, but an App Store download is refused wherever its
// encrypted code sits: a thin image, or any slice of a fat one, whatever its CPU.
func TestAnEncryptedImageInAFolderLeftAloneIsRefused(t *testing.T) {
	enc := deviceSpec()
	enc.fileType, enc.cryptid, enc.entitlements = mhDylib, 1, ""
	encWatch := deviceSpec()
	encWatch.cpu, encWatch.platform, encWatch.cryptid = cpuARM64_32, 4, 1
	plainWatch := deviceSpec()
	plainWatch.cpu, plainWatch.platform = cpuARM64_32, 4
	fat := fatOf([][]byte{buildMachO(t, plainWatch), buildMachO(t, encWatch)}, [][2]uint32{{cpuARM64_32, 1}, {cpuARM64_32, 1}})
	for where, body := range map[string][]byte{
		"Watch/enc.dylib":                     buildMachO(t, enc),
		"Watch/W.app/W":                       buildMachO(t, encWatch),
		"Watch/W.app/Fat":                     fat,
		"Frameworks/_CodeSignature/enc.dylib": buildMachO(t, enc),
	} {
		// No ".app" in a test's name: its temporary folders are named after it, and findApp skips an .app inside another.
		t.Run(strings.ReplaceAll(where, ".app", ""), func(t *testing.T) {
			app := deviceApp(t, deviceSpec())
			if strings.HasPrefix(where, "Frameworks/_CodeSignature") {
				app = append(app, entry{name: "Frameworks/_CodeSignature", typeflag: tar.TypeDir, mode: 0o755})
			}
			app = slices.DeleteFunc(app, func(e entry) bool { return e.name == where })
			app = append(app, entry{name: where, body: string(body), mode: 0o755})
			st, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, ipaOf(t, app))), Shown: "Demo.ipa"})
			if err == nil {
				_ = st.Close()
				t.Fatal("staged")
			}
			if !strings.Contains(err.Error(), "encrypted by the App Store") {
				t.Fatalf("refusal %v", err)
			}
		})
	}
	t.Run("an unencrypted watch app is still left as it is", func(t *testing.T) {
		app := deviceApp(t, deviceSpec())
		app = append(app, entry{name: "Watch/W.app/Fat", body: string(fatOf([][]byte{buildMachO(t, plainWatch)}, [][2]uint32{{cpuARM64_32, 1}})), mode: 0o755})
		st, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, ipaOf(t, app))), Shown: "Demo.ipa"})
		if err != nil {
			t.Fatal(err)
		}
		_ = st.Close()
	})
}
