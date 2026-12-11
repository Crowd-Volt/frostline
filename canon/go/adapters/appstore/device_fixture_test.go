//go:build linux

package appstore

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"testing"
)

// machoSpec describes a small arm64 image made here, byte by byte (no Apple file is used): __TEXT with one section of code,
// __LINKEDIT, a platform command, and optionally an encryption command and a code signature (which, as a linker's does, ends
// __LINKEDIT and the file).
type machoSpec struct {
	identifier     string
	entitlements   string // XML; "" for none
	headerPadBytes int    // bytes between the load commands and the first section; 0 means the default 0x1000 layout
	cpu, subtype   uint32
	fileType       uint32
	platform       uint32 // LC_BUILD_VERSION platform; 0 for none
	minos, sdk     uint32
	cryptid        uint32
	versionMin     bool // say the platform with LC_VERSION_MIN_IPHONEOS instead
	encryption     bool
	unsigned       bool
}

const (
	fixtureText     = 0x1000 // the __text section's file offset
	fixtureTextSize = 0x100
	fixtureLinkedit = 0x4000
)

func deviceSpec() machoSpec {
	return machoSpec{cpu: cpuARM64, fileType: mhExecute, platform: platformIOS, minos: v(17, 0), sdk: v(26, 5), encryption: true,
		identifier: "com.example.demo",
		entitlements: `<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>` +
			`<key>application-identifier</key><string>ABCDE12345.com.example.demo</string>` +
			`<key>com.apple.developer.team-identifier</key><string>ABCDE12345</string>` +
			`<key>keychain-access-groups</key><array><string>ABCDE12345.com.example.demo</string></array>` +
			`<key>com.apple.security.application-groups</key><array><string>group.com.example</string></array>` +
			`<key>com.apple.private.security.no-sandbox</key><true/>` +
			`<key>platform-application</key><true/>` +
			`</dict></plist>`}
}

func fixtureBlob(magic uint32, body []byte) []byte {
	out := make([]byte, 8)
	binary.BigEndian.PutUint32(out, magic)
	binary.BigEndian.PutUint32(out[4:], uint32(8+len(body))) //nolint:gosec // a test blob
	return append(out, body...)
}

// oldSignatureBlob is a device signature's shape: a CodeDirectory (its hashes are not checked by anything here) and, when
// given, the entitlements.
func oldSignatureBlob(identifier, entitlements string) []byte {
	be := binary.BigEndian
	cd := make([]byte, cdHeaderBytes)
	be.PutUint32(cd, csMagicCodeDirectory)
	be.PutUint32(cd[8:], cdVersion)
	be.PutUint32(cd[20:], cdHeaderBytes)
	cd = append(cd, append([]byte(identifier), 0)...)
	be.PutUint32(cd[16:], uint32(len(cd))) //nolint:gosec // a test blob
	cd = append(cd, make([]byte, 32)...)
	be.PutUint32(cd[4:], uint32(len(cd))) //nolint:gosec // a test blob
	blobs := [][]byte{cd}
	slots := []uint32{csSlotCodeDirectory}
	if entitlements != "" {
		blobs, slots = append(blobs, fixtureBlob(csMagicEntitlements, []byte(entitlements))), append(slots, csSlotEntitlements)
	}
	head := make([]byte, 12+8*len(blobs))
	be.PutUint32(head, csMagicEmbeddedSignature)
	be.PutUint32(head[8:], uint32(len(blobs))) //nolint:gosec // a test blob
	out := head
	for i, b := range blobs {
		be.PutUint32(out[12+8*i:], slots[i])
		be.PutUint32(out[16+8*i:], uint32(len(out))) //nolint:gosec // a test blob
		out = append(out, b...)
	}
	be.PutUint32(out[4:], uint32(len(out))) //nolint:gosec // a test blob
	return out
}

func buildMachO(t *testing.T, s machoSpec) []byte {
	t.Helper()
	le := binary.LittleEndian
	text := uint32(fixtureText)
	if s.headerPadBytes != 0 {
		text = 0 // set below, from the size of the commands
	}
	var cmds [][]byte
	seg := func(name string, vmaddr, vmsize, fileoff, filesize uint64, prot uint32, sect bool) []byte {
		size := 72
		if sect {
			size += 80
		}
		c := make([]byte, size)
		le.PutUint32(c, lcSegment64)
		le.PutUint32(c[4:], uint32(size)) //nolint:gosec // a test command
		copy(c[8:24], name)
		le.PutUint64(c[24:], vmaddr)
		le.PutUint64(c[32:], vmsize)
		le.PutUint64(c[40:], fileoff)
		le.PutUint64(c[48:], filesize)
		le.PutUint32(c[56:], prot)
		le.PutUint32(c[60:], prot)
		if sect {
			le.PutUint32(c[64:], 1)
			copy(c[72:88], "__text")
			copy(c[88:104], "__TEXT")
			le.PutUint64(c[104:], vmaddr+uint64(text))
			le.PutUint64(c[112:], fixtureTextSize)
			le.PutUint32(c[120:], text) // patched below when the text offset follows the commands
			le.PutUint32(c[124:], 2)
			le.PutUint32(c[136:], 0x80000400)
		}
		return c
	}
	cmds = append(cmds, seg("__TEXT", 0x100000000, 0x4000, 0, fixtureLinkedit, 5, true))
	linkeditAt := len(cmds)
	cmds = append(cmds, seg("__LINKEDIT", 0x100004000, 0x4000, fixtureLinkedit, 0, 1, false))
	switch {
	case s.versionMin:
		c := make([]byte, versionMinBytes)
		le.PutUint32(c, lcVersionMinIOS)
		le.PutUint32(c[4:], versionMinBytes)
		le.PutUint32(c[8:], s.minos)
		le.PutUint32(c[12:], s.sdk)
		cmds = append(cmds, c)
	case s.platform != 0:
		c := make([]byte, buildVersionBytes)
		le.PutUint32(c, lcBuildVersion)
		le.PutUint32(c[4:], buildVersionBytes)
		le.PutUint32(c[8:], s.platform)
		le.PutUint32(c[12:], s.minos)
		le.PutUint32(c[16:], s.sdk)
		cmds = append(cmds, c)
	}
	if s.encryption {
		c := make([]byte, 24)
		le.PutUint32(c, lcEncryptionInfo64)
		le.PutUint32(c[4:], 24)
		le.PutUint32(c[8:], fixtureText)
		le.PutUint32(c[12:], 0x3000)
		le.PutUint32(c[16:], s.cryptid)
		cmds = append(cmds, c)
	}
	var sig []byte
	sigCmd := -1
	if !s.unsigned {
		sig = oldSignatureBlob(s.identifier, s.entitlements)
		c := make([]byte, codeSignatureBytes)
		le.PutUint32(c, lcCodeSignature)
		le.PutUint32(c[4:], codeSignatureBytes)
		sigCmd = len(cmds)
		cmds = append(cmds, c)
	}
	sizeofcmds := 0
	for _, c := range cmds {
		sizeofcmds += len(c)
	}
	if s.headerPadBytes != 0 {
		text = uint32(machHeader64 + sizeofcmds + s.headerPadBytes) //nolint:gosec // a test layout
		le.PutUint32(cmds[0][120:], text)
		le.PutUint64(cmds[0][104:], 0x100000000+uint64(text))
	}
	if int(text) < machHeader64+sizeofcmds {
		t.Fatal("fixture commands overrun the text")
	}
	// __LINKEDIT: 0x80 bytes of tables, then the signature at a 16-byte boundary.
	linkedit := bytes.Repeat([]byte{0x5a}, 0x80)
	if sigCmd >= 0 {
		le.PutUint32(cmds[sigCmd][8:], fixtureLinkedit+uint32(len(linkedit))) //nolint:gosec // a test layout
		le.PutUint32(cmds[sigCmd][12:], uint32(len(sig)))                     //nolint:gosec // a test layout
		linkedit = append(linkedit, sig...)
	}
	le.PutUint64(cmds[linkeditAt][48:], uint64(len(linkedit)))

	out := make([]byte, fixtureLinkedit)
	le.PutUint32(out, machMagic64)
	le.PutUint32(out[4:], s.cpu)
	le.PutUint32(out[8:], s.subtype)
	le.PutUint32(out[12:], s.fileType)
	le.PutUint32(out[16:], uint32(len(cmds)))  //nolint:gosec // a test layout
	le.PutUint32(out[20:], uint32(sizeofcmds)) //nolint:gosec // a test layout
	at := machHeader64
	for _, c := range cmds {
		copy(out[at:], c)
		at += len(c)
	}
	for i := range fixtureTextSize {
		out[int(text)+i] = byte(i*7 + 1)
	}
	return append(out, linkedit...)
}

// fatOf is a fat file of the given images, each with its cputype and subtype, at 0x4000 boundaries.
func fatOf(images [][]byte, cpus [][2]uint32) []byte {
	be := binary.BigEndian
	out := make([]byte, 0x4000)
	be.PutUint32(out, fatMagic)
	be.PutUint32(out[4:], uint32(len(images))) //nolint:gosec // a test file
	for i, img := range images {
		for len(out)%0x4000 != 0 {
			out = append(out, 0)
		}
		e := out[8+20*i:]
		be.PutUint32(e, cpus[i][0])
		be.PutUint32(e[4:], cpus[i][1])
		be.PutUint32(e[8:], uint32(len(out)))  //nolint:gosec // a test file
		be.PutUint32(e[12:], uint32(len(img))) //nolint:gosec // a test file
		be.PutUint32(e[16:], 14)
		out = append(out, img...)
	}
	return out
}

// signedImage is what verifySimulatorImage read from a converted image.
type signedImage struct {
	identifier           string
	entitlements         []byte
	infoHash             []byte
	execFlags            uint64
	platform, minos, sdk uint32
}

// verifySimulatorImage checks a converted image the way a loader that checks signatures would: one platform command, saying
// the simulator; the signature at the end of __LINKEDIT and of the file; every page hash and special slot right.
func verifySimulatorImage(t *testing.T, b []byte) signedImage {
	t.Helper()
	le, be := binary.LittleEndian, binary.BigEndian
	if le.Uint32(b) != machMagic64 || le.Uint32(b[4:]) != cpuARM64 {
		t.Fatalf("not a thin arm64 image: % x", b[:8])
	}
	var got signedImage
	var dataoff, datasize uint32
	var linkeditEnd uint64
	platforms := 0
	ncmds := le.Uint32(b[16:])
	for at := machHeader64; ncmds > 0; ncmds-- {
		cmd, size := le.Uint32(b[at:]), int(le.Uint32(b[at+4:]))
		switch cmd {
		case lcBuildVersion:
			got.platform, got.minos, got.sdk = le.Uint32(b[at+8:]), le.Uint32(b[at+12:]), le.Uint32(b[at+16:])
			platforms++
		case lcVersionMinIOS:
			platforms++
		case lcCodeSignature:
			dataoff, datasize = le.Uint32(b[at+8:]), le.Uint32(b[at+12:])
		case lcSegment64:
			if cString(b[at+8:at+24]) == "__LINKEDIT" {
				linkeditEnd = le.Uint64(b[at+40:]) + le.Uint64(b[at+48:])
				if le.Uint64(b[at+32:]) < le.Uint64(b[at+48:]) {
					t.Fatal("__LINKEDIT maps less than it holds")
				}
			}
		}
		at += size
	}
	if platforms != 1 {
		t.Fatalf("%d platform commands", platforms)
	}
	if dataoff == 0 || int(dataoff)+int(datasize) != len(b) || linkeditEnd != uint64(len(b)) || dataoff%16 != 0 {
		t.Fatalf("signature at %d+%d, __LINKEDIT ends at %d, file %d", dataoff, datasize, linkeditEnd, len(b))
	}
	sb := b[dataoff:]
	if be.Uint32(sb) != csMagicEmbeddedSignature {
		t.Fatal("no embedded signature")
	}
	blobs := map[uint32][]byte{}
	for i := range be.Uint32(sb[8:]) {
		slot, off := be.Uint32(sb[12+8*i:]), be.Uint32(sb[16+8*i:])
		blobs[slot] = sb[off : off+be.Uint32(sb[off+4:])]
	}
	cd := blobs[csSlotCodeDirectory]
	if cd == nil || be.Uint32(cd) != csMagicCodeDirectory || be.Uint32(cd[12:])&csAdhoc == 0 || cd[36] != 32 || cd[37] != csHashSHA256 || cd[39] != pageShift {
		t.Fatal("no ad hoc SHA-256 CodeDirectory")
	}
	if be.Uint32(cd[32:]) != dataoff {
		t.Fatalf("code limit %d, signature at %d", be.Uint32(cd[32:]), dataoff)
	}
	hashOff, special, pages := be.Uint32(cd[16:]), be.Uint32(cd[24:]), be.Uint32(cd[28:])
	if int(pages) != (int(dataoff)+pageBytes-1)/pageBytes {
		t.Fatalf("%d page hashes for %d bytes", pages, dataoff)
	}
	for i := range pages {
		end := min(int(dataoff), int(i+1)*pageBytes)
		want := sha256.Sum256(b[int(i)*pageBytes : end])
		if !bytes.Equal(cd[hashOff+32*i:hashOff+32*i+32], want[:]) {
			t.Fatalf("page %d hash is wrong", i)
		}
	}
	slotHash := func(n uint32) []byte { return cd[hashOff-32*n : hashOff-32*n+32] }
	for slot, want := range map[uint32][]byte{csSlotRequirements: blobs[csSlotRequirements], csSlotEntitlements: blobs[csSlotEntitlements]} {
		if want == nil {
			continue
		}
		if slot > special {
			t.Fatalf("slot %d beyond the %d special slots", slot, special)
		}
		sum := sha256.Sum256(want)
		if !bytes.Equal(slotHash(slot), sum[:]) {
			t.Fatalf("special slot %d hash is wrong", slot)
		}
	}
	if blobs[csSlotRequirements] == nil {
		t.Fatal("no requirements blob")
	}
	got.infoHash = slotHash(csSlotInfo)
	identAt := be.Uint32(cd[20:])
	got.identifier = cString(cd[identAt:])
	if e := blobs[csSlotEntitlements]; e != nil {
		got.entitlements = e[8:]
	}
	got.execFlags = be.Uint64(cd[80:])
	return got
}
