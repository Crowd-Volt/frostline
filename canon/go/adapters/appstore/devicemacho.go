//go:build linux

package appstore

// A device build's Mach-O files, made into simulator ones. This is an independent implementation from Apple's public Mach-O
// headers (mach-o/loader.h, mach-o/fat.h) and the code-signing blob formats (cs_blobs.h); no other project's code was read.
//
// The simulator and the device run the same arm64 instructions, so nothing is translated: the platform a file says it is built
// for (LC_BUILD_VERSION, or the older LC_VERSION_MIN_IPHONEOS) is changed from iOS to the iOS simulator, keeping its minimum
// iOS and SDK, a fat file is cut down to its arm64 image, and the file is signed again ad hoc (adhoc.go) because the change
// alters the pages the old signature hashed.

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"
)

const (
	machMagic32        = 0xfeedface // MH_MAGIC: a 32-bit image
	cpuARM             = 12         // CPU_TYPE_ARM (armv7 and friends)
	cpuARM64_32        = 0x0200000c // CPU_TYPE_ARM64_32 (watchOS)
	cpuSubtypeMask     = 0x00ffffff
	cpuSubtypeARM64E   = 2
	lcSegment64        = 0x19
	lcCodeSignature    = 0x1d
	lcEncryptionInfo   = 0x21
	lcVersionMinIOS    = 0x25
	lcEncryptionInfo64 = 0x2c
	mhExecute          = 2
	mhDylib            = 6
	mhBundle           = 8
	buildVersionBytes  = 24 // LC_BUILD_VERSION with no tools: cmd, cmdsize, platform, minos, sdk, ntools
	versionMinBytes    = 16 // LC_VERSION_MIN_*: cmd, cmdsize, version, sdk
	codeSignatureBytes = 16 // LC_CODE_SIGNATURE: cmd, cmdsize, dataoff, datasize
)

// machoRefusal is a Mach-O this conversion cannot or must not make into a simulator one. what finishes "<file> ...".
type machoRefusal struct {
	what, why, advice string
	encrypted         bool
}

func (r *machoRefusal) Error() string { return r.what }

// deviceImage is what one Mach-O file needs: where its arm64 image is, and what in it changes.
type deviceImage struct {
	sig        *codeSignatureCmd
	head       []byte // the mach header and its load commands, as the file has them
	off, size  int64  // the arm64 image within the file
	fileType   uint32
	fat        bool // the file holds other images, which are dropped
	retag      bool // a load command says platform iOS
	versionMin bool // the platform is said by LC_VERSION_MIN_IPHONEOS, which is rewritten as LC_BUILD_VERSION
}

type codeSignatureCmd struct {
	at               uint32 // offset of the command in head
	dataoff, datasiz uint32
}

// changes says whether the file is written again at all.
func (d *deviceImage) changes() bool { return d.fat || d.retag }

// machoKind sorts a file by its first four bytes: 0 when it is no Mach-O.
func machoKind(f io.ReaderAt) uint32 {
	var magic [4]byte
	if _, err := f.ReadAt(magic[:], 0); err != nil {
		return 0
	}
	switch be := binary.BigEndian.Uint32(magic[:]); be {
	case fatMagic, fatMagic64:
		return be
	}
	switch le := binary.LittleEndian.Uint32(magic[:]); le {
	case machMagic64, machMagic32:
		return le
	}
	return 0
}

// errLeaveAlone is a file this conversion leaves as it is: not a Mach-O, a fat file that is no Mach-O after all (a Java class
// shares the magic), an image the loader never maps (an object file, a dSYM), or code for a CPU no iOS device has (an x86 helper).
var errLeaveAlone = errors.New("not an image a device runs")

// loadable says whether a Mach-O file type is one dyld maps: an executable, a dylib or a bundle.
func loadable(fileType uint32) bool {
	return fileType == mhExecute || fileType == mhDylib || fileType == mhBundle
}

// inspectDevice reads one Mach-O file of a device build: what changes in its arm64 image, errLeaveAlone, or why it cannot run.
func inspectDevice(f *os.File, size int64) (*deviceImage, error) {
	kind := machoKind(f)
	off, length := int64(0), size
	switch kind {
	case 0:
		return nil, errLeaveAlone
	case fatMagic, fatMagic64:
		var err error
		if off, length, err = fatARM64(f, kind == fatMagic64, size); err != nil {
			return nil, err
		}
	}
	img, err := inspectImage(f, off, length)
	if img != nil && (kind == fatMagic || kind == fatMagic64) {
		img.fat = true
	}
	return img, err
}

// fatArch is one image of a fat file.
type fatArch struct {
	off, length int64
	cpu, sub    uint32
}

// fatTable reads a fat file's table of images: errLeaveAlone when it is not the table of a Mach-O (a Java class shares the
// magic), an error when it points outside the file.
func fatTable(f io.ReaderAt, wide bool, size int64) ([]fatArch, error) {
	var head [8]byte
	if _, err := f.ReadAt(head[:], 0); err != nil {
		return nil, errLeaveAlone
	}
	n := binary.BigEndian.Uint32(head[4:])
	if n == 0 || n > maxFatArchs {
		return nil, errLeaveAlone
	}
	entry := int64(20)
	if wide {
		entry = 32
	}
	table := make([]byte, int64(n)*entry)
	if _, err := f.ReadAt(table, 8); err != nil {
		return nil, errLeaveAlone
	}
	archs := make([]fatArch, 0, n)
	for i := range int64(n) {
		arch := table[i*entry:]
		cpu, sub := binary.BigEndian.Uint32(arch), binary.BigEndian.Uint32(arch[4:])&cpuSubtypeMask
		if cpu != cpuARM64 && cpu != cpuARM64_32 && cpu != cpuARM && cpu&^0x01000000 != 7 && cpu&^0x01000000 != 18 {
			return nil, errLeaveAlone // neither ARM, x86 nor ppc: not the table of a Mach-O
		}
		o, l := int64(binary.BigEndian.Uint32(arch[8:])), int64(binary.BigEndian.Uint32(arch[12:]))
		if wide {
			o, l = int64(binary.BigEndian.Uint64(arch[8:])), int64(binary.BigEndian.Uint64(arch[16:])) //nolint:gosec // checked below
		}
		if o <= 0 || l <= 0 || o > size || l > size-o {
			return nil, errors.New("a fat Mach-O file whose table points outside it")
		}
		archs = append(archs, fatArch{off: o, length: l, cpu: cpu, sub: sub})
	}
	return archs, nil
}

// fatARM64 finds a fat file's arm64 image. A fat Mach-O with no plain arm64 image answers its device image (arm64e, else
// arm64_32, else armv7), which inspectImage refuses when the loader would map it; one with neither answers errLeaveAlone.
func fatARM64(f io.ReaderAt, wide bool, size int64) (off, length int64, err error) {
	archs, err := fatTable(f, wide, size)
	if err != nil {
		return 0, 0, err
	}
	var deviceOff, deviceLen int64
	deviceRank := 0
	for _, a := range archs {
		if a.cpu == cpuARM64 && a.sub != cpuSubtypeARM64E {
			return a.off, a.length, nil
		}
		// No plain arm64 yet: remember the image whose refusal says most, arm64e before arm64_32 before armv7.
		if rank := map[uint32]int{cpuARM64: 3, cpuARM64_32: 2, cpuARM: 1}[a.cpu]; rank > deviceRank {
			deviceOff, deviceLen, deviceRank = a.off, a.length, rank
		}
	}
	if deviceLen == 0 {
		return 0, 0, errLeaveAlone
	}
	return deviceOff, deviceLen, nil
}

func archRefusal(cpu, sub uint32) error {
	switch {
	case cpu == cpuARM64 && sub == cpuSubtypeARM64E:
		return &machoRefusal{what: "is built only for arm64e", why: "Frostline runs arm64 code; arm64e (pointer authentication) images are not supported.",
			advice: "Build it with ARCHS=arm64 (Xcode's standard architectures for apps), then add it again."}
	case cpu == cpuARM64_32:
		return &machoRefusal{what: "is built for arm64_32 (watchOS), not arm64", why: "Frostline runs iOS apps built for arm64.",
			advice: "Add the iOS app built for arm64."}
	case cpu == cpuARM:
		return &machoRefusal{what: "is a 32-bit (armv7) binary", why: "iOS runs 64-bit (arm64) code only.",
			advice: "Build it for arm64 (Xcode's standard architectures), then add it again."}
	}
	return errLeaveAlone
}

// inspectImage reads the image at off and decides what changes in it. The file type comes first: an image the loader never maps
// is left alone whatever its CPU.
func inspectImage(f io.ReaderAt, off, size int64) (*deviceImage, error) {
	var mh [machHeader64]byte
	if size < 28 { // a 32-bit mach header
		return nil, errLeaveAlone
	}
	n, _ := f.ReadAt(mh[:], off)
	if n < 28 {
		return nil, errLeaveAlone
	}
	le := binary.LittleEndian
	magic, cpu, sub, fileType := le.Uint32(mh[0:]), le.Uint32(mh[4:]), le.Uint32(mh[8:])&cpuSubtypeMask, le.Uint32(mh[12:])
	if (magic != machMagic64 && magic != machMagic32) || !loadable(fileType) {
		return nil, errLeaveAlone
	}
	if magic == machMagic32 || cpu != cpuARM64 || sub == cpuSubtypeARM64E {
		return nil, archRefusal(cpu, sub)
	}
	if n < machHeader64 {
		return nil, errors.New("a Mach-O image shorter than its header")
	}
	img := &deviceImage{off: off, size: size, fileType: fileType}
	ncmds, sizeofcmds := le.Uint32(mh[16:]), le.Uint32(mh[20:])
	if sizeofcmds > maxLoadCommands || int64(sizeofcmds) > size-machHeader64 {
		return nil, errors.New("a Mach-O image whose load commands run past its end")
	}
	img.head = make([]byte, machHeader64+int(sizeofcmds))
	if _, err := f.ReadAt(img.head, off); err != nil {
		return nil, fmt.Errorf("read the load commands: %w", err)
	}
	cmds := img.head[machHeader64:]
	var buildVersions, versionMins int
	for at := uint32(0); ncmds > 0; ncmds-- {
		if at+8 > sizeofcmds {
			return nil, errors.New("a Mach-O image with fewer load commands than its header says")
		}
		cmd, cmdsize := le.Uint32(cmds[at:]), le.Uint32(cmds[at+4:])
		if cmdsize < 8 || cmdsize > sizeofcmds-at {
			return nil, errors.New("a Mach-O load command that runs past the others")
		}
		body := cmds[at : at+cmdsize]
		switch cmd {
		case lcEncryptionInfo, lcEncryptionInfo64: // cryptoff, cryptsize, cryptid
			if cmdsize >= 20 && le.Uint32(body[16:]) != 0 {
				return nil, &machoRefusal{encrypted: true}
			}
		case lcBuildVersion:
			if cmdsize < buildVersionBytes {
				return nil, errors.New("a short LC_BUILD_VERSION")
			}
			buildVersions++
			img.retag = img.retag || le.Uint32(body[8:]) == platformIOS
		case lcVersionMinIOS:
			if cmdsize != versionMinBytes {
				return nil, errors.New("an LC_VERSION_MIN_IPHONEOS of the wrong size")
			}
			versionMins++
		case lcCodeSignature:
			if cmdsize != codeSignatureBytes {
				return nil, errors.New("an LC_CODE_SIGNATURE of the wrong size")
			}
			img.sig = &codeSignatureCmd{at: machHeader64 + at, dataoff: le.Uint32(body[8:]), datasiz: le.Uint32(body[12:])}
		}
		at += cmdsize
	}
	if versionMins > 0 {
		if buildVersions > 0 || versionMins > 1 {
			return nil, errors.New("a Mach-O image that names its platform twice")
		}
		img.retag, img.versionMin = true, true
	}
	if img.sig != nil && int64(img.sig.dataoff)+int64(img.sig.datasiz) > size {
		return nil, errors.New("a code signature that runs past the end of its image")
	}
	return img, nil
}

// encryptedFile says whether any image of a Mach-O file, every image of a fat one and whatever its CPU or file type, is
// encrypted by the App Store: the check that also runs on the files the conversion leaves as they are (Watch/, _CodeSignature/).
func encryptedFile(f io.ReaderAt, size int64) bool {
	switch kind := machoKind(f); kind {
	case machMagic64, machMagic32:
		return encryptedImage(f, 0, size)
	case fatMagic, fatMagic64:
		archs, err := fatTable(f, kind == fatMagic64, size)
		if err != nil {
			return false
		}
		for _, a := range archs {
			if encryptedImage(f, a.off, a.length) {
				return true
			}
		}
	}
	return false
}

// encryptedImage says whether the image at off has an LC_ENCRYPTION_INFO(_64) whose cryptid is not zero. Its load commands
// are read one at a time; an image that cannot be read says no.
func encryptedImage(f io.ReaderAt, off, size int64) bool {
	var mh [machHeader64]byte
	if size < machHeader64 {
		return false
	}
	if _, err := f.ReadAt(mh[:], off); err != nil {
		return false
	}
	le := binary.LittleEndian
	at := int64(machHeader64)
	if le.Uint32(mh[0:]) == machMagic32 {
		at = 28
	}
	ncmds, end := le.Uint32(mh[16:]), at+int64(le.Uint32(mh[20:]))
	if end > size || end-at > maxLoadCommands {
		return false
	}
	var cmd [20]byte
	for ; ncmds > 0 && at+8 <= end; ncmds-- {
		n, _ := f.ReadAt(cmd[:], off+at)
		if n < 8 {
			return false
		}
		kind, cmdsize := le.Uint32(cmd[0:]), int64(le.Uint32(cmd[4:]))
		if cmdsize < 8 || cmdsize > end-at {
			return false
		}
		if (kind == lcEncryptionInfo || kind == lcEncryptionInfo64) && cmdsize >= 20 && n == len(cmd) && le.Uint32(cmd[16:]) != 0 {
			return true
		}
		at += cmdsize
	}
	return false
}

// segment is one LC_SEGMENT_64 of a header.
type segment struct {
	name               string
	at                 int // offset of the command in head
	vmsize             uint64
	fileoff, filesize  uint64
	firstSectionOffset uint32 // the smallest file offset of a section with data; 0 when none
}

func segments(head []byte) []segment {
	le := binary.LittleEndian
	ncmds := le.Uint32(head[16:])
	var out []segment
	for at := machHeader64; ncmds > 0 && at+8 <= len(head); ncmds-- {
		cmd, cmdsize := le.Uint32(head[at:]), int(le.Uint32(head[at+4:]))
		if cmdsize < 8 || at+cmdsize > len(head) {
			break
		}
		if cmd == lcSegment64 && cmdsize >= 72 {
			s := segment{at: at, name: cString(head[at+8 : at+24]), vmsize: le.Uint64(head[at+32:]),
				fileoff: le.Uint64(head[at+40:]), filesize: le.Uint64(head[at+48:])}
			nsects := int(le.Uint32(head[at+64:]))
			for i := range nsects {
				sect := at + 72 + 80*i
				if sect+80 > at+cmdsize {
					break
				}
				flags, offset := le.Uint32(head[sect+64:]), le.Uint32(head[sect+48:])
				zerofill := flags&0xff == 0x1 || flags&0xff == 0xc || flags&0xff == 0x12 // S_ZEROFILL, S_GB_ZEROFILL, S_THREAD_LOCAL_ZEROFILL
				if offset != 0 && !zerofill && (s.firstSectionOffset == 0 || offset < s.firstSectionOffset) {
					s.firstSectionOffset = offset
				}
			}
			out = append(out, s)
		}
		at += cmdsize
	}
	return out
}

func cString(b []byte) string {
	for i, c := range b {
		if c == 0 {
			return string(b[:i])
		}
	}
	return string(b)
}

// headerRoom is how many bytes follow the load commands before the first section's data: what a header may grow by.
func headerRoom(head []byte) int64 {
	first := int64(-1)
	for _, s := range segments(head) {
		if s.firstSectionOffset != 0 && (first < 0 || int64(s.firstSectionOffset) < first) {
			first = int64(s.firstSectionOffset)
		}
	}
	if first < 0 {
		return 0
	}
	return first - int64(len(head))
}

// retagged is head with every platform iOS made the iOS simulator. An LC_VERSION_MIN_IPHONEOS, which has no simulator form for
// arm64, becomes an LC_BUILD_VERSION with the same versions: 8 bytes longer, taken from the zero padding that follows the load
// commands (pad, read from the file, must be zero).
func retagged(head, pad []byte) ([]byte, error) {
	le := binary.LittleEndian
	out := append([]byte{}, head...)
	ncmds := le.Uint32(out[16:])
	for at := machHeader64; ncmds > 0; ncmds-- {
		cmd, cmdsize := le.Uint32(out[at:]), int(le.Uint32(out[at+4:]))
		switch cmd {
		case lcBuildVersion:
			if le.Uint32(out[at+8:]) == platformIOS {
				le.PutUint32(out[at+8:], platformIOSSim)
			}
		case lcVersionMinIOS:
			grow := buildVersionBytes - versionMinBytes
			if len(pad) < grow || !allZero(pad[:grow]) {
				return nil, &machoRefusal{what: "was linked by an old toolchain (LC_VERSION_MIN_IPHONEOS) and has no room to name the simulator",
					why:    "Its header must grow by 8 bytes to say it is a simulator binary, and the linker left no padding for that.",
					advice: "Build it again with a current Xcode, then add it again."}
			}
			version, sdk := le.Uint32(out[at+8:]), le.Uint32(out[at+12:])
			cmdBytes := make([]byte, buildVersionBytes)
			le.PutUint32(cmdBytes[0:], lcBuildVersion)
			le.PutUint32(cmdBytes[4:], buildVersionBytes)
			le.PutUint32(cmdBytes[8:], platformIOSSim)
			le.PutUint32(cmdBytes[12:], version)
			le.PutUint32(cmdBytes[16:], sdk)
			out = append(out[:at], append(cmdBytes, out[at+cmdsize:]...)...)
			le.PutUint32(out[20:], le.Uint32(out[20:])+uint32(grow)) //nolint:gosec // 8
			cmdsize = buildVersionBytes
		}
		at += cmdsize
	}
	return out, nil
}

func allZero(b []byte) bool {
	for _, c := range b {
		if c != 0 {
			return false
		}
	}
	return true
}

// openStaged opens a staged bundle file for reading without following a link.
func openStaged(p string) (*os.File, os.FileInfo, error) {
	f, err := os.OpenFile(p, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) //nolint:gosec // a staged bundle file
	if err != nil {
		return nil, nil, fmt.Errorf("open %s: %w", filepath.Base(p), err)
	}
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() {
		_ = f.Close()
		return nil, nil, errors.New("not a regular file")
	}
	return f, st, nil
}
