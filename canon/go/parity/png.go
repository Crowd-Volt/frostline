package parity

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"image"
	"image/draw"
	"image/png"
	"regexp"

	"frostline/internal/strictjson"
)

const (
	maxParityPNGBytes = 32 << 20
	maxParityPixels   = 16 << 20
)

// PNGPixelSHA256 compares encoded PNGs by width, height and straight RGBA8
// in row-major order. Compression, filters and chunk layout are immaterial.
func PNGPixelSHA256(data []byte) ([sha256.Size]byte, error) {
	if len(data) == 0 || len(data) > maxParityPNGBytes {
		return [sha256.Size]byte{}, fmt.Errorf("PNG byte limit exceeded")
	}
	config, err := png.DecodeConfig(bytes.NewReader(data))
	if err != nil {
		return [sha256.Size]byte{}, fmt.Errorf("decode PNG header: %w", err)
	}
	if config.Width < 1 || config.Height < 1 || config.Width > maxParityPixels/config.Height {
		return [sha256.Size]byte{}, fmt.Errorf("PNG dimensions exceed parity limit")
	}
	reader := bytes.NewReader(data)
	source, err := png.Decode(reader)
	if err != nil {
		return [sha256.Size]byte{}, fmt.Errorf("decode PNG pixels: %w", err)
	}
	if reader.Len() != 0 {
		return [sha256.Size]byte{}, fmt.Errorf("PNG contains trailing bytes")
	}
	rgba := image.NewNRGBA(source.Bounds())
	draw.Draw(rgba, rgba.Bounds(), source, source.Bounds().Min, draw.Src)
	var dimensions [8]byte
	binary.BigEndian.PutUint32(dimensions[:4], uint32(config.Width))  //nolint:gosec // bound checked above
	binary.BigEndian.PutUint32(dimensions[4:], uint32(config.Height)) //nolint:gosec // bound checked above
	hash := sha256.New()
	_, _ = hash.Write(dimensions[:])
	_, _ = hash.Write(rgba.Pix)
	var digest [sha256.Size]byte
	copy(digest[:], hash.Sum(nil))
	return digest, nil
}

func pngRules(masks []Mask) ([]*regexp.Regexp, error) {
	var rules []*regexp.Regexp
	for _, mask := range masks {
		if mask.Stream != "png-file" {
			continue
		}
		rule, err := regexp.Compile(mask.Pattern)
		if err != nil || rule.MatchString("") {
			return nil, fmt.Errorf("invalid PNG equivalence file selector %q", mask.Pattern)
		}
		rules = append(rules, rule)
	}
	return rules, nil
}

func equivalentPNG(a, b *Artifact) bool {
	if a.Mode != b.Mode || !verifyEncodedPNG(a) || !verifyEncodedPNG(b) {
		return false
	}
	want, err := PNGPixelSHA256(a.Bytes)
	if err != nil {
		return false
	}
	got, err := PNGPixelSHA256(b.Bytes)
	return err == nil && want == got
}

func verifyEncodedPNG(a *Artifact) bool {
	if len(a.Bytes) == 0 || len(a.Bytes) > maxParityPNGBytes || int64(len(a.Bytes)) != a.Size {
		return false
	}
	sum := sha256.Sum256(a.Bytes)
	return hex.EncodeToString(sum[:]) == a.SHA256
}

func normalizeInlinePNG(output []byte, field string) ([]byte, error) {
	if field != "image_b64" && field != "png_b64" {
		return nil, fmt.Errorf("unexpected inline PNG field %q", field)
	}
	// A verb's text output carries no inline image; it is compared as bytes.
	if trimmed := bytes.TrimSpace(output); len(trimmed) == 0 || trimmed[0] != '{' {
		return output, nil
	}
	if err := strictjson.Validate(output); err != nil {
		return nil, fmt.Errorf("validate inline PNG reply: %w", err)
	}
	var payload map[string]json.RawMessage
	if err := json.Unmarshal(output, &payload); err != nil {
		return nil, fmt.Errorf("decode inline PNG reply: %w", err)
	}
	raw, present := payload[field]
	if !present {
		return output, nil
	}
	var encoded string
	if err := json.Unmarshal(raw, &encoded); err != nil || len(encoded) == 0 ||
		len(encoded) > base64.StdEncoding.EncodedLen(maxParityPNGBytes) {
		return nil, fmt.Errorf("invalid %s", field)
	}
	decoded, err := base64.StdEncoding.DecodeString(encoded)
	if err != nil {
		return nil, fmt.Errorf("decode inline PNG: %w", err)
	}
	digest, err := PNGPixelSHA256(decoded)
	if err != nil {
		return nil, err
	}
	// Preserve the observed reply's other bytes, including field order and
	// whitespace. A duplicate matching field is an ambiguous observation.
	pattern := regexp.MustCompile(`"` + field + `"\s*:\s*("[A-Za-z0-9+/=]+")`)
	hits := pattern.FindAllSubmatchIndex(output, 2)
	if len(hits) != 1 {
		return nil, fmt.Errorf("ambiguous inline PNG field %s", field)
	}
	low, high := hits[0][2], hits[0][3]
	observation := make([]byte, 0, len(output)-(high-low)+2+sha256.Size*2)
	observation = append(observation, output[:low]...)
	observation = append(observation, '"')
	observation = hex.AppendEncode(observation, digest[:])
	observation = append(observation, '"')
	return append(observation, output[high:]...), nil
}
