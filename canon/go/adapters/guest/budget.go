package guest

import "errors"

// ErrSpent means the call's budget ran out before this step: the call's answer is partial (Budget.Short), not wrong.
var ErrSpent = errors.New("guest read budget spent")

// Budget is what one call may spend on guest data (ruling 36). Every step whose count a guest controls spends from
// it: bytes read, folder entries listed, lines or records a format reader parses, folder levels opened and files
// opened. A spent budget ends the reading early, and the call reports a partial answer: never an error, and never
// past the bound. The call's context is its wall time. A Budget belongs to one call on one goroutine.
type Budget struct {
	scratch []byte // the call's one read buffer
	Bytes   int64  // file bytes read
	Entries int    // folder entries listed
	Lines   int    // lines or records parsed (Line)
	Depth   int    // folder levels opened below the first (Sub)
	Files   int    // files opened (Identify, ReadFileIn), failed or not
	Logs    int    // logs followed (Follow): its own allowance, so failed opens cannot use it up
	short   bool
}

// buffer is the call's one read buffer, made at its first use.
func (b *Budget) buffer(n int) []byte {
	if len(b.scratch) < n {
		b.scratch = make([]byte, n)
	}
	return b.scratch[:n]
}

// Short says whether a bound or the context stopped the call: what it read may be incomplete.
func (b *Budget) Short() bool { return b.short }

// Cut marks the call short: a format reader's own bound stopped it.
func (b *Budget) Cut() { b.short = true }

// Line spends one line or record a format reader is about to parse, valid or not; false (and short) when none is left.
func (b *Budget) Line() bool { return b.spend(&b.Lines) }

func (b *Budget) spend(n *int) bool {
	if *n <= 0 {
		b.short = true
		return false
	}
	*n--
	return true
}
