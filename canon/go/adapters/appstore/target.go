//go:build linux

package appstore

// The app's deployment target against the runtime's iOS version. The idea, answering an app's {platform, minos, sdk} at install,
// is x86sim's (https://github.com/x86sim/x86sim/commit/881103dd, GPL-3.0-or-later); this is a reimplementation.

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"

	"frostline/domain/lifecycle"
	"frostline/ports"
)

// Mach-O constants (mach-o/loader.h, mach-o/fat.h).
const (
	machMagic64     = 0xfeedfacf // MH_MAGIC_64, read little-endian
	fatMagic        = 0xcafebabe // FAT_MAGIC, read big-endian
	fatMagic64      = 0xcafebabf // FAT_MAGIC_64
	cpuARM64        = 0x0100000c // CPU_TYPE_ARM64
	lcBuildVersion  = 0x32       // LC_BUILD_VERSION
	platformIOS     = 2          // PLATFORM_IOS
	platformIOSSim  = 7          // PLATFORM_IOSSIMULATOR
	machHeader64    = 32
	maxLoadCommands = 4 << 20 // a header that says more is not one a linker wrote
	maxFatArchs     = 64
)

// buildVersion is the LC_BUILD_VERSION of one Mach-O image: versions are packed xxxx.yy.zz as the linker writes them.
type buildVersion struct {
	platform, minos, sdk uint32
}

// readBuildVersion reads the LC_BUILD_VERSION of the arm64 image in exe (thin, or the arm64 slice of a fat file). ok is false when
// the file is no arm64 Mach-O or carries no such command: nothing is then known, and nothing is refused.
func readBuildVersion(exe string) (buildVersion, bool) {
	f, err := os.OpenFile(exe, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) //nolint:gosec // a staged bundle's executable
	if err != nil {
		return buildVersion{}, false
	}
	defer func() { _ = f.Close() }()
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() {
		return buildVersion{}, false
	}
	var magic [4]byte
	if _, err = f.ReadAt(magic[:], 0); err != nil {
		return buildVersion{}, false
	}
	switch binary.BigEndian.Uint32(magic[:]) {
	case fatMagic, fatMagic64:
		off, found := arm64Slice(f, binary.BigEndian.Uint32(magic[:]) == fatMagic64, st.Size())
		if !found {
			return buildVersion{}, false
		}
		return imageBuildVersion(f, off, st.Size())
	}
	return imageBuildVersion(f, 0, st.Size())
}

// arm64Slice is the offset of a fat file's arm64 image.
func arm64Slice(f io.ReaderAt, wide bool, size int64) (int64, bool) {
	var head [8]byte
	if _, err := f.ReadAt(head[:], 0); err != nil {
		return 0, false
	}
	n := binary.BigEndian.Uint32(head[4:])
	if n > maxFatArchs {
		return 0, false
	}
	entry := int64(20) // fat_arch: cputype, cpusubtype, offset, size, align
	if wide {
		entry = 32 // fat_arch_64: cputype, cpusubtype, offset (8), size (8), align, reserved
	}
	for i := range int64(n) {
		arch := make([]byte, entry)
		if _, err := f.ReadAt(arch, 8+i*entry); err != nil {
			return 0, false
		}
		if binary.BigEndian.Uint32(arch) != cpuARM64 {
			continue
		}
		off := int64(binary.BigEndian.Uint32(arch[8:]))
		if wide {
			off = int64(binary.BigEndian.Uint64(arch[8:])) //nolint:gosec // bounded by the file size below
		}
		return off, off > 0 && off < size
	}
	return 0, false
}

// imageBuildVersion reads the load commands of the thin arm64 image at off.
func imageBuildVersion(f io.ReaderAt, off, size int64) (buildVersion, bool) {
	var head [machHeader64]byte
	if _, err := f.ReadAt(head[:], off); err != nil {
		return buildVersion{}, false
	}
	le := binary.LittleEndian
	if le.Uint32(head[0:]) != machMagic64 || le.Uint32(head[4:]) != cpuARM64 {
		return buildVersion{}, false
	}
	ncmds, sizeofcmds := le.Uint32(head[16:]), le.Uint32(head[20:])
	if sizeofcmds > maxLoadCommands || off+machHeader64+int64(sizeofcmds) > size {
		return buildVersion{}, false
	}
	cmds := make([]byte, sizeofcmds)
	if _, err := f.ReadAt(cmds, off+machHeader64); err != nil {
		return buildVersion{}, false
	}
	for at := uint32(0); ncmds > 0 && at+8 <= sizeofcmds; ncmds-- {
		cmd, cmdsize := le.Uint32(cmds[at:]), le.Uint32(cmds[at+4:])
		if cmdsize < 8 || cmdsize > sizeofcmds-at {
			return buildVersion{}, false
		}
		if cmd == lcBuildVersion && cmdsize >= 24 { // cmd, cmdsize, platform, minos, sdk, ntools
			return buildVersion{platform: le.Uint32(cmds[at+8:]), minos: le.Uint32(cmds[at+12:]), sdk: le.Uint32(cmds[at+16:])}, true
		}
		at += cmdsize
	}
	return buildVersion{}, false
}

// packedVersion is a dotted version ("26.5", "26.5.1") packed as LC_BUILD_VERSION packs it; ok is false for anything else.
func packedVersion(dotted string) (uint32, bool) {
	parts := strings.Split(strings.TrimSpace(dotted), ".")
	if len(parts) < 2 || len(parts) > 3 {
		return 0, false
	}
	limits := []uint64{0xffff, 0xff, 0xff}
	shifts := []uint{16, 8, 0}
	var out uint32
	for i, p := range parts {
		v, err := strconv.ParseUint(p, 10, 32)
		if err != nil || v > limits[i] {
			return 0, false
		}
		out |= uint32(v) << shifts[i] //nolint:gosec // bounded by limits
	}
	return out, true
}

// dotted is a packed version as people write it: 27.0, 26.5.1.
func dotted(v uint32) string {
	s := fmt.Sprintf("%d.%d", v>>16, (v>>8)&0xff)
	if v&0xff != 0 {
		s += fmt.Sprintf(".%d", v&0xff)
	}
	return s
}

// runtimeVersion is the iOS version of the runtime this state was derived for (machine.json generation.runtime_version, written
// by frostline_derive); "" when the state says none, as before the first derive. With no KEY it is the default runtime's only: a
// plain `up` launches it, so an opt-in runtime derived beside it (runtimes[key]) does not widen what `app add` accepts. An
// `up --runtime` names its runtime by KEY.
func runtimeVersion(state, key string) string {
	m := readMachine(state)
	if key != "" {
		return m.Runtimes[key].Generation.Version
	}
	return m.Generation.Version
}

// derivedRuntime is what machine.json says of one runtime this state was derived for; machine is the default one and those beside it.
type derivedRuntime struct {
	KitRecipe  string `json:"kit_recipe_sha256"`
	Generation struct {
		Version string `json:"runtime_version"`
	} `json:"generation"`
}

type machine struct {
	Runtimes map[string]derivedRuntime `json:"runtimes"` // by setup key
	derivedRuntime
}

func readMachine(state string) (m machine) {
	data, err := os.ReadFile(filepath.Join(state, "machine.json")) //nolint:gosec // the state folder's own record
	if err != nil || json.Unmarshal(data, &m) != nil {
		return machine{}
	}
	return m
}

// runtimeFor is the flag of `frostline up` that starts an app of minimum iOS minos here: none for the default runtime, else the oldest one
// derived beside it for the same kit that is new enough. ok is false when none is.
func runtimeFor(state string, minos uint32) (flag []string, ok bool) {
	m := readMachine(state)
	if v, known := packedVersion(m.Generation.Version); known && v >= minos {
		return nil, true
	}
	var best uint32
	for _, r := range m.Runtimes {
		if v, known := packedVersion(r.Generation.Version); known && v >= minos && r.KitRecipe == m.KitRecipe && (best == 0 || v < best) {
			best = v
		}
	}
	if best == 0 {
		return nil, false
	}
	return []string{"--runtime", dotted(best)}, true
}

// executablePath is the bundle's executable as checkBuild found it; false when it cannot be found.
func executablePath(app, executable string) (string, bool) {
	root, err := filepath.EvalSymlinks(app)
	if err != nil {
		return "", false
	}
	exe, err := bundlePath(root, executable)
	return exe, err == nil
}

// otherCPUs names what a Mach-O file is built for when it has no arm64 image; none when it has one, or is no Mach-O at all.
func otherCPUs(exe string) []string {
	f, st, err := openStaged(exe)
	if err != nil {
		return nil
	}
	defer func() { _ = f.Close() }()
	var cpus []uint32
	switch kind := machoKind(f); kind {
	case machMagic64, machMagic32:
		var head [8]byte
		if _, err := f.ReadAt(head[:], 0); err != nil {
			return nil
		}
		cpus = []uint32{binary.LittleEndian.Uint32(head[4:])}
	case fatMagic, fatMagic64:
		archs, err := fatTable(f, kind == fatMagic64, st.Size())
		if err != nil {
			return nil
		}
		for _, arch := range archs {
			cpus = append(cpus, arch.cpu)
		}
	}
	names := make([]string, 0, len(cpus))
	for _, cpu := range cpus {
		name := map[uint32]string{7: "i386", 0x01000007: "x86_64", cpuARM: "armv7", cpuARM64_32: "arm64_32", cpuARM64: ""}[cpu]
		if name == "" { // arm64, or a processor this list does not know: nothing is then said, and nothing refused
			return nil
		}
		names = append(names, name)
	}
	slices.Sort(names)
	return slices.Compact(names)
}

// checkCPU refuses an app whose executable holds no arm64 code, before anything starts: the loader's own sentence, after a whole
// launch, names neither processor.
func checkCPU(app, exe string) *ports.AppError {
	cpus := otherCPUs(exe)
	if len(cpus) == 0 {
		return nil
	}
	only := strings.Join(cpus, " and ")
	return usage(fmt.Sprintf("%s is built for %s only; this device runs arm64.", filepath.Base(app), only),
		"Its executable holds no arm64 code, so iOS would not load it.",
		"build it for arm64 (xcodebuild -destination 'generic/platform=iOS Simulator' ARCHS=arm64, and no arm64 in EXCLUDED_ARCHS), then add the .app")
}

// checkTarget refuses an app that could not load here: one with no arm64 code (checkCPU), or whose executable needs a newer iOS than the
// runtime. dyld would refuse to load it, and the run would end in an autopsy instead of this line. An executable without LC_BUILD_VERSION, a
// platform other than iOS, or a state that does not name its runtime refuses nothing. key is the runtime `up --runtime` chose, "" the default
// one; start is what the refusal advises for the app the caller knows as given, when the runtime it needs is set up here.
func (s Store) checkTarget(app string, info *lifecycle.AppInfo, key, given string, start ports.Starting) *ports.AppError {
	if info == nil || info.Executable == nil {
		return nil
	}
	exe, ok := executablePath(app, *info.Executable)
	if !ok {
		return nil
	}
	if refusal := checkCPU(app, exe); refusal != nil {
		return refusal
	}
	runtime, ok := packedVersion(runtimeVersion(s.State, key))
	if !ok {
		return nil
	}
	build, ok := readBuildVersion(exe)
	if !ok || (build.platform != platformIOSSim && build.platform != platformIOS) || build.minos <= runtime {
		return nil
	}
	runs := "this Frostline runs iOS " + dotted(runtime)
	if key != "" {
		runs = "--runtime chose iOS " + dotted(runtime)
	}
	refusal := usage(fmt.Sprintf("%s is built for iOS %s or later; %s.", filepath.Base(app), dotted(build.minos), runs),
		fmt.Sprintf("Its executable's minimum iOS (LC_BUILD_VERSION minos %s, SDK %s) is newer than the runtime, so iOS would not load it.",
			dotted(build.minos), dotted(build.sdk)),
		fmt.Sprintf("Set the target's iOS Deployment Target (IPHONEOS_DEPLOYMENT_TARGET) to %s or lower, rebuild for the simulator, then add the .app.",
			dotted(runtime)))
	if flag, ok := runtimeFor(s.State, build.minos); ok {
		refusal.Step = start(given, flag...)
	}
	return refusal
}

// CheckRuns is checkTarget for an app that is filed already: one that `up --runtime` brought in may need that runtime.
func (s Store) CheckRuns(rel, runtime string, start ports.Starting) *ports.AppError {
	path := filepath.Join(s.apps(), rel+".app")
	info, _ := checkBuild(path) //nolint:errcheck // a build that cannot be read is nil here, which refuses nothing: the launch says what is wrong with it
	return s.checkTarget(path, info, runtime, rel, start)
}

// CopyRuns is CheckRuns for the copy that a launch made of its app (its folder, and the path the app was filed at): under the name
// another build may lie by now.
func (s Store) CopyRuns(dir, filed, runtime string, start ports.Starting) *ports.AppError {
	path := filepath.Join(dir, "expanded", filepath.Base(filed))
	info, _ := checkBuild(path) //nolint:errcheck // as in CheckRuns
	return s.checkTarget(path, info, runtime, filed, start)
}
