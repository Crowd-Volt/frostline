//go:build linux

package appstore

// Writing one image of a device build again as a simulator image, signed ad hoc. The blob layouts are those of Apple's public
// cs_blobs.h (SuperBlob, CodeDirectory version 0x20400, the requirements and entitlements blobs); this is an independent
// implementation. Nothing in Frostline checks a signature (INSTALL-CONTRACT 1c): it is written so that what the guest reads
// through csops (the identifier, the CodeDirectory hash, the entitlements) is true of the new bytes.

import (
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"fmt"
	"hash"
	"io"
	"os"
)

const (
	csMagicEmbeddedSignature = 0xfade0cc0
	csMagicCodeDirectory     = 0xfade0c02
	csMagicRequirements      = 0xfade0c01
	csMagicEntitlements      = 0xfade7171
	csMagicBlobWrapper       = 0xfade0b01
	csSlotCodeDirectory      = 0
	csSlotInfo               = 1
	csSlotRequirements       = 2
	csSlotEntitlements       = 5
	csSlotSignature          = 0x10000
	csAdhoc                  = 0x2
	csExecSegMainBinary      = 0x1
	csHashSHA256             = 2
	cdVersion                = 0x20400
	cdHeaderBytes            = 88
	pageShift                = 12
	pageBytes                = 1 << pageShift
	maxSignatureBlobs        = 64
	maxIdentifier            = 255
)

// signPlan is what the new signature says beyond the code: the identifier, the entitlements (XML, nil for none), and the hash
// of the Info.plist of the bundle whose executable this is (nil for a file that is no bundle's executable).
type signPlan struct {
	info         *[sha256.Size]byte
	identifier   string
	entitlements []byte
}

// oldSignature reads the identifier and the XML entitlements of an image's code signature, both empty when it has none or they
// cannot be read. Every read stays inside the signature the load command names.
func oldSignature(f io.ReaderAt, img *deviceImage) (identifier string, entitlements []byte) {
	if img.sig == nil || img.sig.datasiz < 12 {
		return "", nil
	}
	base, limit := img.off+int64(img.sig.dataoff), int64(img.sig.datasiz)
	read := func(at, n int64) []byte {
		if at < 0 || n < 0 || at > limit || n > limit-at {
			return nil
		}
		b := make([]byte, n)
		if _, err := f.ReadAt(b, base+at); err != nil {
			return nil
		}
		return b
	}
	be := binary.BigEndian
	head := read(0, 12)
	if head == nil || be.Uint32(head) != csMagicEmbeddedSignature {
		return "", nil
	}
	count := int64(be.Uint32(head[8:]))
	if count > maxSignatureBlobs {
		return "", nil
	}
	index := read(12, 8*count)
	for i := int64(0); index != nil && i < count; i++ {
		slot, at := be.Uint32(index[8*i:]), int64(be.Uint32(index[8*i+4:]))
		switch slot {
		case csSlotCodeDirectory:
			cd := read(at, 24)
			if cd == nil || be.Uint32(cd) != csMagicCodeDirectory {
				continue
			}
			identAt := at + int64(be.Uint32(cd[20:]))
			raw := read(identAt, min(maxIdentifier+1, limit-identAt))
			for n, c := range raw {
				if c == 0 {
					identifier = string(raw[:n])
					break
				}
			}
		case csSlotEntitlements:
			blob := read(at, 8)
			if blob == nil || be.Uint32(blob) != csMagicEntitlements {
				continue
			}
			n := int64(be.Uint32(blob[4:]))
			if n < 8 || n > plistBytes+8 {
				continue
			}
			entitlements = read(at+8, n-8)
		}
	}
	if !plainIdentifier(identifier) {
		identifier = ""
	}
	return identifier, entitlements
}

func plainIdentifier(s string) bool {
	if s == "" || len(s) > maxIdentifier {
		return false
	}
	for i := range len(s) {
		if s[i] <= ' ' || s[i] > '~' {
			return false
		}
	}
	return true
}

// pageHasher hashes what is written to it, a SHA-256 per 4 KiB page, the last page short.
type pageHasher struct {
	page   hash.Hash
	hashes [][sha256.Size]byte
	filled int
}

func (p *pageHasher) Write(b []byte) (int, error) {
	n := len(b)
	for len(b) > 0 {
		take := min(pageBytes-p.filled, len(b))
		p.page.Write(b[:take])
		p.filled += take
		b = b[take:]
		if p.filled == pageBytes {
			p.flush()
		}
	}
	return n, nil
}

func (p *pageHasher) flush() {
	var sum [sha256.Size]byte
	copy(sum[:], p.page.Sum(nil))
	p.hashes = append(p.hashes, sum)
	p.page.Reset()
	p.filled = 0
}

func (p *pageHasher) done() [][sha256.Size]byte {
	if p.filled > 0 {
		p.flush()
	}
	return p.hashes
}

// commandAt is the offset in head of the first load command cmd (the caller knows there is one).
func commandAt(head []byte, cmd uint32) int {
	le := binary.LittleEndian
	ncmds := le.Uint32(head[16:])
	for at := machHeader64; ncmds > 0 && at+8 <= len(head); ncmds-- {
		if le.Uint32(head[at:]) == cmd {
			return at
		}
		at += int(le.Uint32(head[at+4:]))
	}
	return -1
}

func roundUp(n, to int64) int64 { return (n + to - 1) / to * to }

func blob(magic uint32, body []byte) []byte {
	out := make([]byte, 8, 8+len(body))
	binary.BigEndian.PutUint32(out, magic)
	binary.BigEndian.PutUint32(out[4:], uint32(8+len(body))) //nolint:gosec // bounded by plistBytes
	return append(out, body...)
}

// writeImage writes img, the arm64 image of src, to dst: as it is when only a fat file is cut down, else retagged and signed
// again ad hoc as plan says.
func writeImage(src *os.File, img *deviceImage, dst io.Writer, plan signPlan) error {
	if !img.retag {
		if _, err := io.Copy(dst, io.NewSectionReader(src, img.off, img.size)); err != nil {
			return fmt.Errorf("copy the arm64 image: %w", err)
		}
		return nil
	}
	le := binary.LittleEndian
	room := headerRoom(img.head)
	pad := make([]byte, min(max(room, 0), 64))
	if _, err := src.ReadAt(pad, img.off+int64(len(img.head))); err != nil {
		return fmt.Errorf("read the header padding: %w", err)
	}
	head, err := retagged(img.head, pad)
	if err != nil {
		return err
	}
	grown := len(head) - len(img.head)
	segs := segments(head)
	var linkedit, text *segment
	for i := range segs {
		switch segs[i].name {
		case "__LINKEDIT":
			linkedit = &segs[i]
		case "__TEXT":
			text = &segs[i]
		}
	}
	if linkedit == nil || text == nil {
		return errors.New("a Mach-O image without __TEXT or __LINKEDIT")
	}
	sigAt, codeLimit := 0, int64(0)
	if img.sig != nil { // the command may have moved: a rewritten LC_VERSION_MIN_IPHONEOS before it grew by 8 bytes
		sigAt, codeLimit = commandAt(head, lcCodeSignature), int64(img.sig.dataoff)
	} else { // unsigned: a new LC_CODE_SIGNATURE after the others, the signature at the end of __LINKEDIT
		if int64(linkedit.fileoff+linkedit.filesize) != img.size { //nolint:gosec // file offsets
			return errors.New("an unsigned Mach-O image whose __LINKEDIT does not end the file")
		}
		sigAt, codeLimit = len(head), roundUp(img.size, 16)
		cmd := make([]byte, codeSignatureBytes)
		le.PutUint32(cmd, lcCodeSignature)
		le.PutUint32(cmd[4:], codeSignatureBytes)
		head = append(head, cmd...)
		le.PutUint32(head[16:], le.Uint32(head[16:])+1)
		le.PutUint32(head[20:], le.Uint32(head[20:])+codeSignatureBytes)
		grown += codeSignatureBytes
	}
	if sigAt < 0 || codeLimit < int64(len(head)) || uint64(codeLimit) < linkedit.fileoff || codeLimit > img.size+15 || codeLimit > 1<<32-1 { //nolint:gosec // non-negative
		return errors.New("a code signature outside __LINKEDIT")
	}
	// The header grew into the zero padding before the first section (an LC_VERSION_MIN_IPHONEOS rewritten, a signature
	// command added): the source bytes it now covers must have been that padding.
	if grown > 0 && (int64(grown) > room || len(pad) < grown || !allZero(pad[:grown])) {
		return &machoRefusal{what: "has no room in its header for the simulator's load commands",
			why:    "Its header must grow by a few bytes (to name the simulator or to hold a signature), and the linker left no padding for that.",
			advice: "Sign it, or build it again with a current Xcode, then add it again."}
	}
	// The signature's size is known before the code is hashed, so the header that says it can be hashed with the code.
	special := 2
	var entBlob []byte
	if plan.entitlements != nil {
		entBlob = blob(csMagicEntitlements, plan.entitlements)
		special = csSlotEntitlements
	}
	reqBlob := blob(csMagicRequirements, make([]byte, 4)) // an empty requirement set: count 0
	cmsBlob := blob(csMagicBlobWrapper, nil)              // no CMS signature: ad hoc
	pages := (codeLimit + pageBytes - 1) / pageBytes
	identOff := int64(cdHeaderBytes)
	hashOff := identOff + int64(len(plan.identifier)) + 1 + int64(special)*sha256.Size
	cdLen := hashOff + pages*sha256.Size
	blobs := 3
	if entBlob != nil {
		blobs++
	}
	superLen := 12 + 8*int64(blobs) + cdLen + int64(len(reqBlob)+len(entBlob)+len(cmsBlob))
	dataSize := roundUp(superLen, 16)
	le.PutUint32(head[sigAt+8:], uint32(codeLimit))           //nolint:gosec // checked above
	le.PutUint32(head[sigAt+12:], uint32(dataSize))           //nolint:gosec // bounded by the page count
	filesize := uint64(codeLimit+dataSize) - linkedit.fileoff //nolint:gosec // checked above
	le.PutUint64(head[linkedit.at+48:], filesize)
	if vm := uint64(roundUp(int64(filesize), 0x4000)); vm > linkedit.vmsize { //nolint:gosec // a file size
		le.PutUint64(head[linkedit.at+32:], vm)
	}

	hasher := &pageHasher{page: sha256.New()}
	out := io.MultiWriter(dst, hasher)
	if _, err := out.Write(head); err != nil {
		return fmt.Errorf("write the header: %w", err)
	}
	from := int64(len(head)) // what the header grew over was zero padding (checked above)
	copyEnd := min(codeLimit, img.size)
	if _, err := io.Copy(out, io.NewSectionReader(src, img.off+from, copyEnd-from)); err != nil {
		return fmt.Errorf("copy the image: %w", err)
	}
	if _, err := out.Write(make([]byte, codeLimit-copyEnd)); err != nil {
		return fmt.Errorf("pad the image: %w", err)
	}
	codeHashes := hasher.done()

	be := binary.BigEndian
	cd := make([]byte, cdLen)
	be.PutUint32(cd[0:], csMagicCodeDirectory)
	be.PutUint32(cd[4:], uint32(cdLen)) //nolint:gosec // bounded
	be.PutUint32(cd[8:], cdVersion)
	be.PutUint32(cd[12:], csAdhoc)
	be.PutUint32(cd[16:], uint32(hashOff))   //nolint:gosec // bounded
	be.PutUint32(cd[20:], uint32(identOff))  //nolint:gosec // bounded
	be.PutUint32(cd[24:], uint32(special))   //nolint:gosec // 2 or 5
	be.PutUint32(cd[28:], uint32(pages))     //nolint:gosec // bounded
	be.PutUint32(cd[32:], uint32(codeLimit)) //nolint:gosec // checked above
	cd[36], cd[37], cd[38], cd[39] = sha256.Size, csHashSHA256, 0, pageShift
	be.PutUint64(cd[64:], text.fileoff)
	be.PutUint64(cd[72:], text.filesize)
	if img.fileType == mhExecute {
		be.PutUint64(cd[80:], csExecSegMainBinary)
	}
	copy(cd[identOff:], plan.identifier)
	slot := func(n int) []byte { return cd[hashOff-int64(n)*sha256.Size:][:sha256.Size] }
	if plan.info != nil {
		copy(slot(csSlotInfo), plan.info[:])
	}
	reqSum := sha256.Sum256(reqBlob)
	copy(slot(csSlotRequirements), reqSum[:])
	if entBlob != nil {
		entSum := sha256.Sum256(entBlob)
		copy(slot(csSlotEntitlements), entSum[:])
	}
	for i, h := range codeHashes {
		copy(cd[hashOff+int64(i)*sha256.Size:], h[:])
	}

	sig := make([]byte, 12+8*blobs, dataSize)
	be.PutUint32(sig[0:], csMagicEmbeddedSignature)
	be.PutUint32(sig[4:], uint32(superLen)) //nolint:gosec // bounded
	be.PutUint32(sig[8:], uint32(blobs))    //nolint:gosec // 3 or 4
	entry := 0
	add := func(slotType uint32, b []byte) {
		be.PutUint32(sig[12+8*entry:], slotType)
		be.PutUint32(sig[16+8*entry:], uint32(len(sig))) //nolint:gosec // bounded
		sig = append(sig, b...)
		entry++
	}
	add(csSlotCodeDirectory, cd)
	add(csSlotRequirements, reqBlob)
	if entBlob != nil {
		add(csSlotEntitlements, entBlob)
	}
	add(csSlotSignature, cmsBlob)
	sig = append(sig, make([]byte, dataSize-int64(len(sig)))...)
	if _, err := dst.Write(sig); err != nil {
		return fmt.Errorf("write the signature: %w", err)
	}
	return nil
}
