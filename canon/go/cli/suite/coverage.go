package suite

import (
	"bufio"
	"bytes"
	"context"
	"debug/macho"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
)

// Coverage is what the tests reached of the code: of every line that a program counts, whether it ran.
type Coverage struct {
	LCOV    string  `json:"lcov"`    // the report that other tools read
	Profile string  `json:"profile"` // the merged counts, for llvm-cov
	Files   int     `json:"files"`
	Lines   int     `json:"lines"`   // lines with code
	Covered int     `json:"covered"` // of them, those that ran
	Percent float64 `json:"percent"`
}

// llvmTools are the two programs that read the counts. They are the caller's: the counts of one compiler are read by its own version or a newer one.
type llvmTools struct{ profdata, cov string }

// findLLVM looks along PATH for the plain names, then for those of a Linux package (llvm-cov-21), the newest first, and then in the folder of the build tools.
func findLLVM(path, kit string) (llvmTools, bool) {
	dirs := filepath.SplitList(path)
	if kit != "" {
		dirs = append(dirs, filepath.Join(kit, "swift", "usr", "bin"))
	}
	var found llvmTools
	newest := 0
	for _, dir := range dirs {
		if !filepath.IsAbs(dir) {
			continue
		}
		plain := llvmTools{filepath.Join(dir, "llvm-profdata"), filepath.Join(dir, "llvm-cov")}
		if runnable(plain.profdata) && runnable(plain.cov) {
			return plain, true
		}
		named, _ := filepath.Glob(filepath.Join(dir, "llvm-cov-*"))
		for _, cov := range named {
			version := strings.TrimPrefix(filepath.Base(cov), "llvm-cov-")
			n, err := strconv.Atoi(version)
			if profdata := filepath.Join(dir, "llvm-profdata-"+version); err == nil && n > newest && runnable(cov) && runnable(profdata) {
				newest, found = n, llvmTools{profdata, cov}
			}
		}
	}
	return found, newest != 0
}

func runnable(file string) bool {
	info, err := os.Stat(file)
	return err == nil && info != nil && info.Mode().IsRegular() && info.Mode()&0o111 != 0
}

// coverage merges the counts that the parts brought back and writes the report. What keeps it from being whole, or from being there, is a note: the tests have their results all the same.
func (r *testRun) coverage(ctx context.Context, s *TestSummary, products string, tools llvmTools, have bool) (*Coverage, string) {
	var raw []string
	for i := range s.Parts {
		found, _ := filepath.Glob(filepath.Join(s.Parts[i].Dir, "coverage-*.profraw"))
		raw = append(raw, found...)
	}
	if len(raw) == 0 {
		return nil, "no code coverage: no program of this run wrote its counts"
	}
	objects := countingPrograms(products, s.Target)
	if len(objects) == 0 {
		return nil, "no code coverage: no program in " + products + " counts its lines"
	}
	c := &Coverage{LCOV: filepath.Join(s.TestDir, "lcov.info"), Profile: filepath.Join(s.TestDir, "coverage.profdata")}
	merge := append([]string{"merge", "-sparse", "-o", c.Profile}, raw...)
	export := append([]string{"export", "-arch=arm64", "-format=lcov", "-instr-profile=" + c.Profile, objects[0]}, withObject(objects[1:])...)
	if !have {
		return nil, "no report of the code coverage: LLVM's llvm-profdata and llvm-cov are not on this machine (the folder of the Swift that built the tests has them). " +
			"The counts are kept: parts/*/coverage-*.profraw in " + s.TestDir
	}
	if _, err := runTool(ctx, tools.profdata, merge); err != nil {
		return nil, "no report of the code coverage: " + err.Error()
	}
	report, err := runTool(ctx, tools.cov, export)
	if err != nil {
		return nil, "no report of the code coverage: " + err.Error()
	}
	c.Files, c.Lines, c.Covered = countLines(report)
	if c.Lines == 0 {
		return nil, "no report of the code coverage: llvm-cov found no line in the programs that ran"
	}
	c.Percent = float64(c.Covered*1000/c.Lines) / 10            // rounded down: 100 is every line
	if err := os.WriteFile(c.LCOV, report, 0o644); err != nil { //nolint:gosec // the caller's results
		return nil, "no report of the code coverage: " + err.Error()
	}
	for _, file := range raw { // the merged counts have all of them
		_ = os.Remove(file)
	}
	missing := 0
	for i := range s.Parts {
		if s.Parts[i].sum == nil {
			missing++
		}
	}
	if missing != 0 {
		return c, fmt.Sprintf("the code coverage lacks %d of %d parts, which ended without results", missing, len(s.Parts))
	}
	return c, ""
}

func withObject(files []string) []string {
	out := make([]string, 0, len(files))
	for _, f := range files {
		out = append(out, "-object="+f)
	}
	return out
}

func runTool(ctx context.Context, tool string, args []string) ([]byte, error) {
	var out, said bytes.Buffer
	cmd := exec.CommandContext(ctx, tool, args...) // #nosec G204 -- LLVM's own tool of the caller's PATH, on files of the results folder and the products
	cmd.Stdout, cmd.Stderr = &out, &said
	if err := cmd.Run(); err != nil {
		return nil, fmt.Errorf("%s: %w: %s", filepath.Base(tool), err, clip(strings.TrimSpace(said.String()), 300))
	}
	return out.Bytes(), nil
}

// countingPrograms are the programs and libraries in PRODUCTS that were built to count their lines. Of the test bundles only TARGET's own counts: the lines of the others
// would all look as if no test reached them.
func countingPrograms(products, target string) []string {
	var all, others []string
	own := false
	_ = filepath.WalkDir(products, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil //nolint:nilerr // a folder that cannot be read has no program of this run
		}
		if d.IsDir() {
			if filepath.Ext(path) == ".dSYM" {
				return fs.SkipDir
			}
			return nil
		}
		if !d.Type().IsRegular() || !countsLines(path) {
			return nil
		}
		if at := strings.Index(path, ".xctest"+string(filepath.Separator)); at < 0 {
			all = append(all, path)
		} else if filepath.Base(path[:at]) == target {
			own, all = true, append(all, path)
		} else {
			others = append(others, path)
		}
		return nil
	})
	if !own { // a bundle that is not called as its target
		all = append(all, others...)
	}
	return all
}

// countsLines is whether FILE is a program or library for arm64 with a map of its lines.
func countsLines(file string) bool {
	if one, err := macho.Open(file); err == nil {
		defer func() { _ = one.Close() }()
		return one.Cpu == macho.CpuArm64 && one.Section("__llvm_covmap") != nil
	}
	fat, err := macho.OpenFat(file)
	if err != nil {
		return false
	}
	defer func() { _ = fat.Close() }()
	return slices.ContainsFunc(fat.Arches, func(a macho.FatArch) bool { return a.Cpu == macho.CpuArm64 && a.Section("__llvm_covmap") != nil })
}

// countLines reads an lcov report: its files, its lines and those that ran. The report's own sums (LF, LH) count a line again for every closure in it.
func countLines(report []byte) (files, lines, covered int) {
	for in := bufio.NewScanner(bytes.NewReader(report)); in.Scan(); {
		switch line := in.Text(); {
		case strings.HasPrefix(line, "SF:"):
			files++
		case strings.HasPrefix(line, "DA:"):
			_, passes, _ := strings.Cut(strings.TrimPrefix(line, "DA:"), ",")
			lines++
			if passes != "0" {
				covered++
			}
		}
	}
	return files, lines, covered
}

// productsFolder is the folder that holds the .xctestrun a call names.
func productsFolder(a *testArgs, cwd string) string {
	path := cwd
	if a.Target != nil {
		path = absolute(*a.Target, cwd)
	}
	if a.Xctestrun != nil && *a.Xctestrun != "" {
		path = absolute(*a.Xctestrun, cwd)
	}
	if info, err := os.Stat(path); err == nil && info.IsDir() {
		return path
	}
	return filepath.Dir(path)
}
