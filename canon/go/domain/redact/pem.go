package redact

import (
	"regexp"
	"slices"
	"strings"
	"unicode"
)

// The two lines of a private key, PEM's and PGP's.
const (
	pemBeginShape = `-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY(?: BLOCK)?-----`
	pemEndShape   = `-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY(?: BLOCK)?-----`
)

// keyTextMax is the longest line taken for a line of a key: PEM wraps at 64 or 76, a key written unwrapped is a few KiB.
const keyTextMax = 8 << 10

var (
	pemBegin = regexp.MustCompile(pemBeginShape)
	pemEnd   = regexp.MustCompile(pemEndShape)
	// pemBody is a line that looks like a key's by itself: a long run of base64, a header, or nothing.
	pemBody  = regexp.MustCompile(`^[` + uniSpace + `]*(?:[A-Za-z0-9+/=]{16,}|Proc-Type:.*|DEK-Info:.*)?[` + uniSpace + `]*$`)
	pemSpace = regexp.MustCompile(`^[` + uniSpace + `]+|[` + uniSpace + `]+$`)
)

// PEMEdges says what a line does to a private key block: closes says it holds the END line of a block that began before it, opens
// that it holds a BEGIN line with no END after it. A key that is whole on one line does neither (the scrubber hides it).
func PEMEdges(line string) (opens, closes bool) {
	if !strings.Contains(line, "PRIVATE KEY") {
		return false, false
	}
	begins, ends := pemBegin.FindAllStringIndex(line, -1), pemEnd.FindAllStringIndex(line, -1)
	switch {
	case len(begins) == 0:
		return false, len(ends) != 0
	case len(ends) == 0:
		return true, false
	}
	return begins[len(begins)-1][0] > ends[len(ends)-1][0], ends[0][0] < begins[0][0]
}

// keyHeaders are the header lines of a PEM or PGP key.
var keyHeaders = []string{"Proc-Type:", "DEK-Info:", "Version:", "Comment:", "Charset:", "Hash:", "MessageID:"}

// KeyText says whether line may stand between a key's two lines, where a BEGIN or END line says it is a key's: base64 of any length
// (a key's last line is often short, as is PGP's checksum), a header, nothing, or what a scrubber made of one of those. It is asked
// for every line a read walks, so it is written by hand.
func KeyText(line string) bool {
	if len(line) > keyTextMax {
		return false
	}
	if strings.Contains(line, Redacted) {
		line = strings.ReplaceAll(line, Redacted, "")
	}
	line = strings.TrimFunc(line, isUniSpace)
	for i := 0; i < len(line); i++ {
		if c := line[i]; !isAlnum(c) && c != '+' && c != '/' && c != '=' {
			return slices.ContainsFunc(keyHeaders, func(h string) bool { return strings.HasPrefix(line, h) }) && !strings.Contains(line, "\n")
		}
	}
	return true
}

// isUniSpace is uniSpace, rune by rune.
func isUniSpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }

// KeyBlocks follows private key blocks through the lines of a log read from its start, one at a time. It is given the lines as they
// were written: a scrubber may rewrite a BEGIN line (secret: -----BEGIN ...) so that nothing reads it as one.
type KeyBlocks struct {
	// Passes says a line is another writer's and no part of a block it stands in: it is kept, and the block goes on.
	Passes func(string) bool
	// Inside says the next line stands in a block.
	Inside bool
	// unfinished says a BEGIN was seen with no END after it yet: another writer's line may have ended the block here, so what still
	// looks like key text by itself stays hidden until the END.
	unfinished bool
}

// KeyStep is what one line is to the key blocks of a log.
type KeyStep struct {
	// Show says the line is no part of a key: it is shown.
	Show bool
	// Dangling says the line ends a block whose BEGIN was never seen: the key text shown just before it is the key's.
	Dangling bool
	// Blocks is how many <redacted> lines stand here, one for each block the line begins (or ends, for a dangling one).
	Blocks int
}

// Step takes the next line.
func (k *KeyBlocks) Step(line string) KeyStep {
	opens, closes := PEMEdges(line)
	var step KeyStep
	if closes {
		if !k.Inside {
			step.Dangling = true
			step.Blocks++
		}
		k.Inside, k.unfinished = false, false
	}
	if opens {
		k.Inside, k.unfinished = true, true
		step.Blocks++
	}
	if opens || closes {
		return step
	}
	if k.Inside {
		switch {
		case KeyText(line):
			return step
		case k.Passes != nil && k.Passes(line):
			step.Show = true
			return step
		}
		k.Inside = false
	}
	step.Show = !k.unfinished || !LooksLikeKey(line)
	return step
}

// LooksLikeKey says a line is, by itself, what a line of a key looks like: not blank, and a long run of base64 or a header.
func LooksLikeKey(line string) bool { return trimmed(line) != "" && pemBody.MatchString(line) }

// Collapse turns each private key block in lines, which a scrubber sees one at a time, into one <redacted> line.
type Collapse struct {
	// Passes is KeyBlocks.Passes.
	Passes func(string) bool
	// Loose says a BEGIN was seen that is not in lines (a grep left it out): every line that looks like key text goes.
	Loose bool
	// Open says the first line stands inside a block whose BEGIN line is before lines.
	Open bool
	// Unfinished says a BEGIN with no END is before lines, with another writer's line since.
	Unfinished bool
}

// Lines is lines, as they were written, with their key blocks collapsed. A BEGIN with no END (still being written) hides the key
// text after it; an END with no BEGIN (cut off by the window) hides the key text before it.
func (c Collapse) Lines(lines []string) []string {
	out := make([]string, 0, len(lines))
	blocks := KeyBlocks{Passes: c.Passes, unfinished: c.Unfinished}
	if c.Open && len(lines) != 0 {
		blocks.Inside, blocks.unfinished = true, true
		out = append(out, Redacted)
	}
	for _, line := range lines {
		step := blocks.Step(line)
		if step.Dangling {
			for len(out) != 0 && out[len(out)-1] != Redacted && KeyText(out[len(out)-1]) {
				out = out[:len(out)-1]
			}
		}
		for range step.Blocks {
			out = append(out, Redacted)
		}
		if step.Show && (!c.Loose || !LooksLikeKey(line)) {
			out = append(out, line)
		}
	}
	return out
}

// CollapsePEM is Collapse over lines that begin outside a block.
func CollapsePEM(lines []string, loose bool) []string { return Collapse{Loose: loose}.Lines(lines) }

func trimmed(s string) string { return pemSpace.ReplaceAllString(s, "") }
