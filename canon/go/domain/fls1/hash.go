package fls1

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
)

// ImageHash is the canonical hash of an image's pixels (section 6): the first 16 bytes of SHA-256 over "FLI1", u8 format,
// u32 LE width, u32 LE height and the tightly packed rows, top row first. The relay computes it itself; a guest's claimed
// hash is only ever compared with it.
func ImageHash(format uint8, w, h uint32, pixels []byte) Hash {
	d := sha256.New()
	head := []byte{'F', 'L', 'I', '1', format, 0, 0, 0, 0, 0, 0, 0, 0}
	binary.LittleEndian.PutUint32(head[5:], w)
	binary.LittleEndian.PutUint32(head[9:], h)
	_, _ = d.Write(head)
	_, _ = d.Write(pixels)
	var out Hash
	copy(out[:], d.Sum(nil))
	return out
}

// String is the hash as 32 lowercase hex digits (the image URL's name).
func (h Hash) String() string { return hex.EncodeToString(h[:]) }

func sha256Prefix(b []byte) []byte {
	sum := sha256.Sum256(b)
	return []byte(hex.EncodeToString(sum[:8]))
}
