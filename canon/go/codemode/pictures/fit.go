package pictures

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"strconv"
	"strings"

	"frostline/codemode/runjson"
)

// ImageCapEnv names the inline picture cap in bytes (default 1 MiB, at least 16 KiB).
const ImageCapEnv = "FROSTLINE_MCP_IMAGE_CAP"

// shrinks are the whole factors a picture over its cap is reduced by, in order: nearest pixel, so text stays crisp.
func shrinks() []int { return []int{2, 3, 4, 6, 8} }

// ImageCap is the inline picture cap (frostline_mcpimg.image_cap): FROSTLINE_MCP_IMAGE_CAP, at least 16 KiB, else 1 MiB.
func ImageCap() int {
	const fallback = 1 << 20
	text := os.Getenv(ImageCapEnv)
	if text == "" {
		return max(1<<14, fallback)
	}
	n, ok := pyInt(text)
	if !ok {
		return fallback
	}
	return max(1<<14, n)
}

// pyInt is Python's int() of a string: blanks around it, a sign, and digits that underscores may separate. A number past the
// range of int is clamped (a cap that large has no limit).
func pyInt(text string) (int, bool) {
	s := strings.TrimSpace(text)
	negative := false
	if s != "" && (s[0] == '+' || s[0] == '-') {
		negative = s[0] == '-'
		s = s[1:]
	}
	if s == "" || s[0] == '_' || s[len(s)-1] == '_' || strings.Contains(s, "__") {
		return 0, false
	}
	digits := strings.ReplaceAll(s, "_", "")
	for _, c := range digits {
		if c < '0' || c > '9' {
			return 0, false
		}
	}
	n, err := strconv.ParseInt(digits, 10, 64)
	if err != nil {
		n = math.MaxInt64
	}
	if negative {
		n = -n
	}
	return int(n), true
}

// FitPNG is frostline_mcpimg.fit_png: the picture to put inline and the note that says what became of it. A PNG of at most
// capBytes (0: ImageCap) goes in as it is; a bigger one is shrunk by a whole factor (2, 3, 4, 6, 8) until it fits, and the note
// says from what size to what size; one that cannot fit or cannot be read is not inlined (nil) and the note says why.
func FitPNG(data []byte, capBytes int) ([]byte, runjson.Object) {
	if capBytes == 0 {
		capBytes = ImageCap()
	}
	n := len(data)
	if n == 0 || !bytes.HasPrefix(data, []byte(pngMagic[:4])) {
		return nil, runjson.Object{"inline": false, "why": "not a PNG", "bytes": number(n)}
	}
	if n <= capBytes {
		return data, runjson.Object{"inline": true, "bytes": number(n)}
	}
	pic, err := DecodePNG(data)
	if err != nil {
		return nil, runjson.Object{"inline": false, "why": fmt.Sprintf("a PNG of %d bytes over the %d byte cap that cannot be shrunk here "+
			"(not 8-bit RGB or RGBA, or over 4.5 million pixels)", n, capBytes), "bytes": number(n)}
	}
	factors := shrinks()
	for _, f := range factors {
		w2, h2, small := shrink(pic.W, pic.H, pic.Pix, f)
		out := EncodePNG(small, w2, h2, 6)
		if len(out) <= capBytes {
			return out, runjson.Object{"inline": true, "bytes": number(len(out)), "scaled_from": []any{number(pic.W), number(pic.H)},
				"scaled_to": []any{number(w2), number(h2)}, "original_bytes": number(n)}
		}
	}
	return nil, runjson.Object{"inline": false, "why": fmt.Sprintf("the picture is %d bytes (%d x %d) and still over the %d byte cap at 1/%d",
		n, pic.W, pic.H, capBytes, factors[len(factors)-1]), "bytes": number(n)}
}

// shrink is frostline_mcpimg.shrink: the nearest-pixel reduction by the whole factor f, at least one pixel each way.
func shrink(w, h int, rgba []byte, f int) (int, int, []byte) {
	if f == 1 {
		return w, h, rgba
	}
	w2, h2 := max(1, w/f), max(1, h/f)
	out := make([]byte, w2*h2*4)
	for y := range h2 {
		src := rgba[y*f*w*4:]
		for x := range w2 {
			copy(out[(y*w2+x)*4:(y*w2+x)*4+4], src[x*f*4:x*f*4+4])
		}
	}
	return w2, h2, out
}

// ImageBlock is the MCP image content block of a PNG (frostline_mcpimg.image_block) as JSON, its keys in Python's order.
func ImageBlock(png []byte) json.RawMessage {
	return json.RawMessage(`{"type":"image","data":"` + base64.StdEncoding.EncodeToString(png) + `","mimeType":"image/png"}`)
}

// number is n as a JSON integer.
func number(n int) json.Number { return json.Number(strconv.Itoa(n)) }
