package logs

import "frostline/domain/lazyre"

// uniSpace is Python's \s in a str pattern.
const uniSpace = `\t\n\v\f\r\x{1c}-\x{1f} \x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}`

const (
	runtimeRoot = `[^` + uniSpace + `]*/(?:RuntimeRoot|runtime-resources)/[^` + uniSpace + `]+`
	// end is Python's (?=\s|$): a space or the end follows. The space is consumed, which a yes-or-no match does not mind.
	end = `(?:[` + uniSpace + `]|$)`
)

// runtimeLine is a line the runtime wrote, not the app: the display, the observer, frostline-* ticks, the darling lines and their
// dumps, the write guard's one-line JSON, unimplemented syscalls, FLIndiumMetal's lines, and objc's duplicate-class warning for
// both copies in the simulator runtime (an app's own duplicate class is still shown). Python's RUNTIME_LINE.match, and the
// queue library's lines, which came after it.
var runtimeLine = lazyre.New(`^(?:(?:linux-display|linux-ui-observer|frostline-[a-z0-9-]+:?|darling:|libkqueue:|MEASURED)` + end +
	`|\t+"|[` + uniSpace + `]*[{}][` + uniSpace + `]*$|<dictionary: 0x|\{"source_write_guard":|Unimplemented syscall \(\p{Nd}+\)` +
	`|\[?FLIndiumMetal(?:[^\p{L}\p{N}_]|$)|\) fence=\p{Nd}+ suppression=\p{Nd}+` +
	`|objc\[\p{Nd}+\]: Class [^` + uniSpace + `]+ is implemented in both ` + runtimeRoot + ` \(0x[0-9a-f]+\) and ` + runtimeRoot + `)`)

// RuntimeLine says the runtime wrote line.
func RuntimeLine(line string) bool { return runtimeLine.MatchString(line) }
