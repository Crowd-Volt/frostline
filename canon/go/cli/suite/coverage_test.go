package suite

import (
	"bytes"
	"context"
	"encoding/binary"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// program writes a small Mach-O file at PATH, with a map of its lines or without one.
func program(t *testing.T, path string, mapped bool) {
	t.Helper()
	var b bytes.Buffer
	word := func(v ...any) {
		for _, x := range v {
			_ = binary.Write(&b, binary.LittleEndian, x)
		}
	}
	name := func(s string) { b.Write(append([]byte(s), make([]byte, 16-len(s))...)) }
	section := "__other"
	if mapped {
		section = "__llvm_covmap"
	}
	word(uint32(0xfeedfacf), uint32(0x0100000c), uint32(0), uint32(6), uint32(1), uint32(72+80), uint32(0), uint32(0))
	word(uint32(0x19), uint32(72+80))
	name("__LLVM_COV")
	word(uint64(0), uint64(0), uint64(0), uint64(0), uint32(1), uint32(1), uint32(1), uint32(0))
	name(section)
	name("__LLVM_COV")
	word(uint64(0), uint64(0), uint32(0), uint32(0), uint32(0), uint32(0), uint32(0), uint32(0), uint32(0), uint32(0))
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, b.Bytes(), 0o600); err != nil {
		t.Fatal(err)
	}
}

// script writes a program of the shell: the tools of LLVM, as far as the words they get go.
func script(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"+text+"\n"), 0o700); err != nil { //nolint:gosec // a program
		t.Fatal(err)
	}
}

const lcovReport = `SF:/src/Shop/List.swift
FN:3,add
DA:3,2
DA:4,0
DA:5,18446744073709551615
LF:9
LH:9
end_of_record
SF:/src/Shop/Empty.swift
end_of_record`

// covered is a split run whose devices brought counts back, and its products.
func covered(t *testing.T) (r *testRun, s *TestSummary, products string) {
	t.Helper()
	l := bundle(20)
	b := &xcbox{l: l}
	o := &TestOptions{Devices: 2, Shards: 1, Name: "r", Output: t.TempDir(), Coverage: true, Command: []string{"test", "xctest", "--profiles", "p"}}
	if err := freshOutput(o.Output); err != nil {
		t.Fatal(err)
	}
	r = runParts(t.Context(), o, newTestPlan(l, 1, nil), Env{Say: func(string) {}, Now: time.Now, UpPause: time.Millisecond, RoomWait: 40 * time.Millisecond, RoomAdmitted: time.Millisecond, Call: func(ctx context.Context, device string, args []string, w io.Writer) (int, []byte) {
		if i := slices.Index(args, "--evidence-dir"); i >= 0 {
			if err := os.WriteFile(filepath.Join(args[i+1], "coverage-1.profraw"), []byte(args[i+1]), 0o600); err != nil {
				t.Error(err)
			}
		}
		return b.call(ctx, device, args, w)
	}})
	products = t.TempDir()
	program(t, filepath.Join(products, "Debug", "Shop.app", "Shop"), true)
	program(t, filepath.Join(products, "Debug", "Shop.app", "Plain"), false)
	program(t, filepath.Join(products, "Debug", "Shop.app.dSYM", "Shop"), true)
	program(t, filepath.Join(products, "Debug", "Shop.app", "PlugIns", "OtherTests.xctest", "OtherTests"), true)
	program(t, filepath.Join(products, "Debug", "Shop.app", "PlugIns", l.Target+".xctest", l.Target), true)
	rep := r.report(l, false)
	return r, rep, products
}

// The counts of every device go into one report, with the programs that count and the test bundle that ran.
func TestTheCoverageOfAllDevicesIsOneReport(t *testing.T) {
	r, s, products := covered(t)
	bin := t.TempDir()
	script(t, filepath.Join(bin, "llvm-profdata"), `echo "$@" > "$0.said"; while [ "$1" != -o ]; do shift; done; echo merged > "$2"`)
	script(t, filepath.Join(bin, "llvm-cov"), `echo "$@" > "$0.said"; cat <<'X'
`+lcovReport+"\nX")
	tools, have := findLLVM(bin, "")
	c, note := r.coverage(t.Context(), s, products, tools, have)
	if note != "" || c == nil || c.Files != 2 || c.Lines != 3 || c.Covered != 2 || c.Percent != 66.6 {
		t.Fatalf("%+v %q", c, note)
	}
	if got, err := os.ReadFile(c.LCOV); err != nil || strings.TrimSpace(string(got)) != lcovReport {
		t.Errorf("%s %v", got, err)
	}
	said, _ := os.ReadFile(tools.profdata + ".said")
	if n := strings.Count(string(said), ".profraw"); n != len(s.Parts) || n < 2 {
		t.Errorf("%d files of %d parts: %s", n, len(s.Parts), said)
	}
	said, _ = os.ReadFile(tools.cov + ".said")
	for word, in := range map[string]bool{"Shop.app/Shop": true, s.Target + ".xctest": true, "OtherTests": false, "Plain": false, "dSYM": false} {
		if strings.Contains(string(said), word) != in {
			t.Errorf("%s: %t, in %s", word, !in, said)
		}
	}
	if left, _ := filepath.Glob(filepath.Join(s.TestDir, "parts", "*", "*.profraw")); len(left) != 0 {
		t.Errorf("left: %s", left)
	}
	s.Coverage = c
	if text := strings.Join(TestLines(s), "\n"); !strings.Contains(text, "code coverage: 66.6 % of 3 lines in 2 files: "+c.LCOV) {
		t.Errorf("not told: %s", text)
	}
}

// Without LLVM's tools, or when they refuse, the tests have their results and the counts stay.
func TestNoReportOfTheCoverageIsSaidAndKeepsTheCounts(t *testing.T) {
	r, s, products := covered(t)
	bin := t.TempDir()
	tools, have := findLLVM(bin+":", "")
	if c, note := r.coverage(t.Context(), s, products, tools, have); have || c != nil || !strings.Contains(note, "llvm-profdata") || !strings.Contains(note, "coverage-*.profraw") {
		t.Errorf("%+v %q", c, note)
	}
	script(t, filepath.Join(bin, "llvm-profdata"), `echo "raw profile version mismatch" >&2; exit 1`)
	script(t, filepath.Join(bin, "llvm-cov"), "")
	tools, have = findLLVM(bin, "")
	if c, note := r.coverage(t.Context(), s, products, tools, have); !have || c != nil || !strings.Contains(note, "raw profile version mismatch") {
		t.Errorf("%+v %q", c, note)
	}
	if left, _ := filepath.Glob(filepath.Join(s.TestDir, "parts", "*", "*.profraw")); len(left) != len(s.Parts) {
		t.Errorf("left: %s", left)
	}
	if c, note := r.coverage(t.Context(), s, t.TempDir(), tools, have); c != nil || !strings.Contains(note, "no program") {
		t.Errorf("%+v %q", c, note)
	}
}

func TestTheNewestLLVMOfAPackageIsTaken(t *testing.T) {
	bin, kit := t.TempDir(), t.TempDir()
	for _, name := range []string{"llvm-cov-9", "llvm-profdata-9", "llvm-cov-21", "llvm-profdata-21", "llvm-cov-22", "llvm-cov-old", "llvm-profdata-old"} {
		script(t, filepath.Join(bin, name), "")
	}
	if got, have := findLLVM(bin, ""); !have || filepath.Base(got.cov) != "llvm-cov-21" || filepath.Base(got.profdata) != "llvm-profdata-21" {
		t.Errorf("%+v %t", got, have)
	}
	script(t, filepath.Join(kit, "swift", "usr", "bin", "llvm-cov"), "")
	script(t, filepath.Join(kit, "swift", "usr", "bin", "llvm-profdata"), "")
	if got, have := findLLVM(bin, kit); !have || filepath.Base(got.cov) != "llvm-cov" {
		t.Errorf("%+v %t", got, have)
	}
}

// The word alone takes the same way as --devices, on one device, and the box gets its own word for it.
func TestCoverageAloneIsARunOnOneDevice(t *testing.T) {
	o, problem := parseCall(t, `{"target":"/p","enable_code_coverage":true,"output":"/r"}`)
	if problem != nil || !o.Coverage || o.Devices != 1 || !slices.Contains(o.Command, "--profiles") || slices.Contains(o.Command, "--enable-code-coverage") {
		t.Fatalf("%+v %+v", o, problem)
	}
	dir, file := t.TempDir(), "a.xctestrun"
	for _, a := range []testArgs{{Target: &dir}, {Xctestrun: &file}} {
		if got := productsFolder(&a, dir); got != dir {
			t.Errorf("%s", got)
		}
	}
	o, problem = parseCall(t, `{"target":"/p","devices":2}`)
	if problem != nil || o.Coverage || slices.Contains(o.Command, "--profiles") {
		t.Fatalf("%+v %+v", o, problem)
	}
}
