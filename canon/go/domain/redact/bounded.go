package redact

// CutMargin is how much of what was scrubbed is dropped from the end of a text that was only read in part: a secret may stand half
// in it, where no shape reads it as one. A shape that has a context hides its value whole, however long; what a shape cannot read in
// part is a token far shorter than this.
const CutMargin = 8 << 10

// Cut scrubs a text and then cuts it, in that order, so a cut never leaves the start of a secret. At most inputMax bytes of raw are
// scrubbed; more says the text goes on after raw. The result is at most outputMax bytes. scrub may be nil.
func Cut(raw []byte, more bool, inputMax, outputMax int, scrub func([]byte) []byte) []byte {
	if len(raw) > inputMax {
		raw, more = raw[:inputMax], true
	}
	if scrub != nil {
		raw = scrub(raw)
	}
	if more {
		raw = raw[:max(0, len(raw)-CutMargin)]
	}
	return raw[:min(len(raw), outputMax)]
}
