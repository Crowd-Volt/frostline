package autopsy

import (
	"regexp"
	"strings"
)

// The bounds the engine keeps, as frostline_autopsy.py set them.
const (
	schemaVersion      = 1
	anomalyCap         = 50
	stackCap           = 32
	topViewsCap        = 25
	alertsCap          = 10
	framesCap          = 3
	evidenceCap        = 12
	refusedSymlinksCap = 64
	notesCap           = 32
	cutsCap            = 8
	maxScanFiles       = 512 // a phone at rest has about 110 files to read, and up to three more for each service it starts; the time budget bounds the reading
	maxIPSFiles        = 6
	maxFileBytes       = 2 << 20 // a text log is read whole up to here
	headSliceBytes     = 256 << 10
	tailSliceBytes     = 1792 << 10
	maxLogStreamBytes  = 512 << 20 // a longer log is read up to here, its middle for process lines only
	maxMiddleLines     = 4096
	maxMiddleLineBytes = 2 << 10 // a process line is 100-300 bytes; an abort's frame list stays well under this
	maxMiddleBytes     = 1 << 20 // the middle lines kept, in all: memory stays bounded whatever the lines' bytes decode to
	longLineCheckBytes = 1 << 20 // how often a line longer than the buffer checks the time budget while it is skipped
	streamBufBytes     = 64 << 10
	maxLineBytes       = 8 << 10
	maxJSONDepth       = 64
	maxDiscovery       = 4096
	maxJSONBytes       = 8 << 20
	maxMapsBytes       = 8 << 20
	maxOutputBytes     = 128 << 10
	excerptMax         = 240
	walkDepth          = 5
)

// wsIn is what Python's \s matches in a str pattern (str.isspace), as the inside of a character class.
const wsIn = `\s\x0b\x1c-\x1f\x85\xa0\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}`

// py compiles a pattern written as Python's re reads it: \s and \S are Unicode's, \w is a letter, a digit or an underscore.
func py(pattern string) *regexp.Regexp {
	var b strings.Builder
	inClass := false
	for i := 0; i < len(pattern); i++ {
		c := pattern[i]
		switch {
		case c == '\\' && i+1 < len(pattern):
			i++
			switch pattern[i] {
			case 's':
				if inClass {
					b.WriteString(wsIn)
				} else {
					b.WriteString("[" + wsIn + "]")
				}
			case 'S':
				b.WriteString("[^" + wsIn + "]")
			case 'w':
				if inClass {
					b.WriteString(`\p{L}\p{N}_`)
				} else {
					b.WriteString(`[\p{L}\p{N}_]`)
				}
			default:
				b.WriteByte('\\')
				b.WriteByte(pattern[i])
			}
			continue
		case c == '[' && !inClass:
			inClass = true
		case c == ']' && inClass:
			inClass = false
		}
		b.WriteByte(c)
	}
	return regexp.MustCompile(b.String())
}

// The launcher's lines about the app's processes (runtime/arm-display/linux_child.c), in the one grammar Python's
// frostline_runs compiles too: domain/autopsy/testdata/receipts/grammar.json holds the patterns and their rules, and both sides
// test against it and run its forged.json cases. They match the line as read, before any stamp is taken off.
var (
	rxLaunched   = regexp.MustCompile(`linux-display launched actual-child pid=([1-9][0-9]{0,9})(?: mono_us=[0-9]{1,20})?\r*$`)
	rxRealChild  = regexp.MustCompile(`linux-display real-child pid=([1-9][0-9]{0,9}) waited=(-?[0-9]{1,10}) status=([0-9a-f]{1,16})(?: mono_us=[0-9]{1,20})?\r*$`)
	rxStageImage = regexp.MustCompile(`linux-display bootstrap-stage image pid=([1-9][0-9]{0,9}) waited=(-?[0-9]{1,10}) status=([0-9a-f]{1,16}) killed=([0-9]{1,10})(?: mono_us=[0-9]{1,20})?\r*$`)
)

// The patterns of the logs the runtime writes (frostline_autopsy._RX).
var (
	rxNativeFault = py(`darling:\s+native-fault\s+tid=(\d{1,18})\s+signal=(\d{1,18})\s+code=(-?\d{1,18})\s+pc=0x([0-9A-Fa-f]{1,16})\s+lr=0x([0-9A-Fa-f]{1,16})`)
	rxNfAddr      = py(`darling:\s+native-fault-addr\s+tid=(\d{1,18})\s+pid=(\d{1,18})\s+signal=(\d{1,18})\s+code=(-?\d{1,18})\s+addr=0x([0-9A-Fa-f]{1,16})(?:\s+exe=(\S+))?`)
	rxNfSymbol    = py(`darling:\s+native-fault-symbol\s+tid=(\d{1,18})\s+what=(\S+)\s+addr=0x([0-9A-Fa-f]{1,16})\s+image=(\S+)\s+offset=0x([0-9A-Fa-f]{1,16})(?:\s+path=(.*))?$`)
	rxNfFrame     = py(`darling:\s+native-fault-frame\s+tid=(\d{1,18})\s+frame=(\d{1,18})\s+fp=0x[0-9A-Fa-f]{1,16}\s+lr=0x([0-9A-Fa-f]{1,16})`)
	rxExitTrace   = py(`darling:\s+exit-trace\s+status=(\d{1,18})\s+tid=(\d{1,18})\s+pc=0x([0-9A-Fa-f]{1,16})`)
	rxAbortReason = py(`darling:\s+abort-reason\s+kind=(\S+)(?:\s+pid=(\d{1,18}))?\s+ns=(\d{1,18})\s+code=(\S+)\s+flags=(\S+)\s+reason=(.*)$`)
	rxFlAbort     = py(`frostline-abort\s+pid=(\d{1,18})\s+caller=(\S+)(?:\s+frames=(\S+))?`)
	rxServerDied  = py(`^frostline-server-died pid=(\d{1,18}) status=(-?\d{1,18}) signal=(\S+) generation=\d{1,18} t=[0-9.]+s teardown=(True|False)$`)
	// D367 (#3039): the runner's copy, made at the server's death, of darlingserver's own d187-fatal-signal line, or line=none
	rxServerFatal = py(`^frostline-server-fatal pid=(\d{1,18}) (?:sig=(\d{1,3}) code=(-?\d{1,10}) addr=0x([0-9a-f]{1,16}) sender_pid=(\d{1,10}) tid=(\d{1,10}) thread=(main|worker|unknown)|line=none)$`)
	rxDaemonSpawn = py(`^linux-display\s+daemon-spawn\s+tag=(\S+)\s+pid=(\d{1,18})`)
	// iOS's own programs that a question starts: a service that the app's question brought, one that was laid ready at the phone's start,
	// and an extension that a framework of the app asked for
	rxAsked       = py(`^linux-display\s+(?:service-joined\s+name=\S+\s+sender=\d{1,18}\s+label=\S+\s+tag=(\S+)|job-demand-armed\s+tag=(\S+)\s+idx=\d{1,18}|extension-spawn\s+tag=(\S+)\s+idx=\d{1,18}\s+pid=\d{1,18}\s+service=com\.apple\.\S+)`)
	rxDaemonReap  = py(`^linux-display\s+daemon-reaped\s+idx=(\d{1,18})\s+(?:tag=(\S+)\s+)?waited=(-?\d{1,18})\s+status=([0-9a-fA-F]{1,16})`)
	rxLdFatal     = py(`linux-display\s+fatal\s+(\S+?)(?:=(-?\d{1,18}))?\s*$`)
	rxXpcBad      = py(`(?i)\b1102\b|unknown service|not found|invalid|failed`)
	rxXpc1102a    = py(`(?i)\bbootstrap[_ ]look[_ ]?up(?:\s+of)?\s*(?:\(\s*)?["']?([A-Za-z][A-Za-z0-9_.\-]{2,})["']?`)
	rxXpc1102b    = py(`(?i)\b(?:xpc|mach)\b[^"'\n]{0,120}["']([A-Za-z][A-Za-z0-9_.\-]{2,})["']`)
	rxXpcCocoa    = py(`NSCocoaErrorDomain\s+Code=(409[79])(?:.{0,256}?(?:service|named)\s+["']?([A-Za-z][A-Za-z0-9_.\-]{2,})["']?)?`)
	rxCheckinFail = py(`Unable to bootstrap_check_in\(\) to namedDelegatePort '([^']+)'`)
	rxDsMachErr   = py(`darlingserver:\s+mach-msg-error\s+stage=(\S+)\s+mr=(\S+)\s+msgh_id=(-?\d{1,18})\s+port=(\S+)\s+pid=(\d{1,18})\s+n=(\d{1,18})`)
	rxUnimplSys   = py(`Unimplemented syscall \((-?\d{1,18})\)`)
	rxUnimplTrap  = py(`Unimplemented machdep trap \((-?\d{1,18})\)`)
	rxUnkSys      = py(`darling:\s+unknown-(syscall|machdep-trap)\s+nr=(-?\d{1,18})\s+n=(\d{1,18})\s+caller=(\S+)`)
	rxEnosys      = py(`\bENOSYS\b|Function not implemented|\berrno[=\s]+(?:78|38)\b`)
	rxFatalText   = py(`Terminating app due to uncaught exception\s+['"]?([^\n'"]+)|Fatal error:\s*(.+)|Assertion failed:\s*(.+)|libc\+\+abi:\s*terminating([^\n]*)|BUG IN (?:CLIENT OF )?LIB\w+[^\n]*|Disconnect with invalid receive port|Invalid wlh state|EXC_(?:BAD_ACCESS|BREAKPOINT|CRASH|BAD_INSTRUCTION)[^\n]*`)
	rxJSFatal     = py(`Unhandled JS Exception:\s*(.+)|RCTRedBox[^:\n]{0,256}:\s*(.+)`)
	rxSigtraceHdr = py(`^SIG(\d{1,18})\s+t=(\S+)\s+sender_pid=(\d{1,18})\s+sender_tid=\d{1,18}\s+sender_comm=(\S+)\s+.*?target_pid=(\d{1,18})\s+target_comm=(\S+)\s+code=(-?\d{1,18})`)
	rxSigtraceL3  = py(`^SIG\s+sig=(\d{1,18})\s+target=(\d{1,18})\s+sender_pid=(\d{1,18})\s+sender_tid=\d{1,18}\s+comm=(\S+)\s+code=(-?\d{1,18})\s+.*?target_comm=(\S+)`)
	rxLldbThread  = py(`^\*\s*thread\s+#(\d{1,18})(?:,\s*tid\s*=\s*(0x[0-9a-fA-F]{1,16}|\d{1,18}))?(?:,\s*name\s*=\s*['"]([^'"]+)['"])?.*?(?:stop reason\s*=\s*(.+))?$`)
	rxLldbFrame   = py("^\\s*(?:\\*\\s*)?frame\\s+#(\\d{1,18}):\\s*(0x[0-9a-fA-F]{1,16})\\s+([^\\s`]+)`([^+\\n]+?)(?:\\+\\s*(\\d{1,18}))?(?: at\\s+\\S+)?$")
	rxGdbSig      = py(`Program received signal\s+(SIG[A-Z0-9]+)(?:,\s*(.+))?`)
	rxGdbFrame    = py(`^#(\d{1,18})\s+(?:(0x[0-9a-fA-F]{1,16})\s+in\s+)?([A-Za-z0-9_~:<>,.*&]+)\s*\([^)]*\)(?:\s+from\s+(\S+)|\s+at\s+(\S+))?`)
	rxCrashProc   = py(`^Process:\s*([^\s\[][^\[]*)\[(\d{1,18})\]`)
	rxCrashExc    = py(`^Exception Type:\s+([A-Z0-9_]+)(?:\s*\((SIG[A-Z0-9]+)\))?`)
	rxCrashThread = py(`^Crashed Thread:\s+(\d{1,18})`)
	rxCrashFrame  = py(`^(\d{1,18})\s+(\S+)\s+(0x[0-9a-fA-F]{1,16})\s+(.+)$`)
	rxMapsLine    = py(`^([0-9a-fA-F]{1,16})-([0-9a-fA-F]{1,16})\s+(\S+)\s+([0-9a-fA-F]{1,16})\s+\S+\s+\d{1,18}\s*(.*)$`)
	rxNmLine      = py(`^(?:0x)?([0-9a-fA-F]{1,16})\s+[A-Za-z]\s+(.+)$`)
	rxImgOffSym   = py(`^(\S+?)\+0x([0-9a-fA-F]{1,16})\s+(.+)$`)
	rxPlanTimeout = py(`(?i)plan[- ]?timeout|input\s+plan\s+\S+\s+timed?\s*out`)
	rx1102Word    = py(`\b1102\b`)
	rxAbortSite   = py(`^([^+]+)\+0x([0-9a-fA-F]+)$`)
	rxSigName     = py(`\b(SIG[A-Z0-9]+)\b`)
	rxLinePre     = py(`(?i)frostline-(?:limit-hit|abort)|darling(?:server)?:|linux-display |Unimplemented |\bENOSYS\b|` +
		`Function not implemented|\berrno[=\s]+(?:78|38)\b|bootstrap|\b1102\b|NSCocoaErrorDomain|` +
		`\boom(?:[_-]kill)?\b|\bMemoryMax\b|Out of memory|\bpids\.max\b|\bTasksMax\b|Resource temporarily unavailable|` +
		`crash[- ]?loop|respawn|restarting daemon|Terminating app|Fatal error:|Assertion failed|` +
		`libc\+\+abi|BUG IN |Disconnect with invalid|Invalid wlh|\bEXC_|Unhandled JS|RCTRedBox|` +
		`plan[- ]?timeout|\btimed?\s*out\b|^SIG(?:\d+|\s)|^\*\s*thread #|^\s*(?:\*\s*)?frame #|` +
		`Program received signal|^#\d+\s|^Process:\s|^Exception Type:|^Crashed Thread:|\bxpc\b|\bmach\b`)
)

// The routes of the symbol-map and signature tables.
var signatureBySymbol = []struct {
	rx *regexp.Regexp
	id string
}{
	{regexp.MustCompile(`_dispatch_kevent_workloop_poke_drain`), "libdispatch-workloop-return-uaf"},
	{regexp.MustCompile(`_xpc_connection_handle_disconnect_event|Disconnect with invalid receive port`), "libxpc-invalid-recv-port"},
	{regexp.MustCompile(`_dispatch_root_queue_drain_deferred_wlh|Invalid wlh state`), "libdispatch-invalid-wlh"},
	{regexp.MustCompile(`precondition_failure|AttributeGraph`), "attributegraph-precondition"},
	{regexp.MustCompile(`__simple_abort|abort_with_payload`), "simple-abort"},
}

var skipBuildSuffixes = []string{"-compile.stderr", "-link.stderr", "-compile.stdout", "-link.stdout"}

var frameExts = map[string]string{".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}

// linePrefilter says whether a line may hold anything the scan looks for: what rxLinePre matches. A line of ASCII is judged by
// asciiPrefilter, which is that pattern written out (the pattern itself is slow on a log of hundreds of thousands of lines); any other
// line goes to the pattern, which also reads a few non-ASCII letters as ASCII ones.
func linePrefilter(line string) bool {
	for i := 0; i < len(line); i++ {
		if line[i] >= 0x80 {
			return rxLinePre.MatchString(line)
		}
	}
	return asciiPrefilter(line)
}

func isWordByte(c byte) bool {
	return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '_'
}

func isSpaceByte(c byte) bool { return c == ' ' || c >= '\t' && c <= '\r' || c >= 0x1c && c <= 0x1f }

func isDigitByte(c byte) bool { return c >= '0' && c <= '9' }

// wordAt says whether low holds lit with a word boundary on each side (lit starts and ends with a word character).
func wordAt(low, lit string) bool {
	for from := 0; ; {
		i := strings.Index(low[from:], lit)
		if i < 0 {
			return false
		}
		i += from
		end := i + len(lit)
		if (i == 0 || !isWordByte(low[i-1])) && (end == len(low) || !isWordByte(low[end])) {
			return true
		}
		from = i + 1
	}
}

// asciiPrefilter is rxLinePre on a line of ASCII, alternative by alternative.
func asciiPrefilter(line string) bool {
	low := strings.ToLower(line)
	for _, lit := range []string{"frostline-limit-hit", "frostline-abort", "darling:", "darlingserver:", "linux-display ", "unimplemented ",
		"function not implemented", "bootstrap", "nscocoaerrordomain", "out of memory", "resource temporarily unavailable", "respawn",
		"restarting daemon", "terminating app", "fatal error:", "assertion failed", "libc++abi", "bug in ", "disconnect with invalid",
		"invalid wlh", "unhandled js", "rctredbox", "program received signal"} {
		if strings.Contains(low, lit) {
			return true
		}
	}
	for _, lit := range []string{"enosys", "1102", "memorymax", "pids.max", "tasksmax", "xpc", "mach"} {
		if wordAt(low, lit) {
			return true
		}
	}
	if oomAt(low) || errnoAt(low) || timedOutAt(low) || loopAt(low) || planTimeoutAt(low) {
		return true
	}
	if wordStartAt(low, "exc_") {
		return true
	}
	return anchoredPrefilter(low)
}

// oomAt is \boom(?:[_-]kill)?\b.
func oomAt(low string) bool {
	for from := 0; ; {
		i := strings.Index(low[from:], "oom")
		if i < 0 {
			return false
		}
		i += from
		end := i + 3
		if i == 0 || !isWordByte(low[i-1]) {
			if end == len(low) || !isWordByte(low[end]) {
				return true
			}
			if rest := low[end:]; len(rest) >= 5 && (rest[0] == '_' || rest[0] == '-') && rest[1:5] == "kill" && (len(rest) == 5 || !isWordByte(rest[5])) {
				return true
			}
		}
		from = i + 1
	}
}

// errnoAt is \berrno[=\s]+(?:78|38)\b.
func errnoAt(low string) bool {
	for from := 0; ; {
		i := strings.Index(low[from:], "errno")
		if i < 0 {
			return false
		}
		i += from
		if i == 0 || !isWordByte(low[i-1]) {
			j := i + 5
			for j < len(low) && (low[j] == '=' || isSpaceByte(low[j])) {
				j++
			}
			if j > i+5 && j+2 <= len(low) && (low[j:j+2] == "78" || low[j:j+2] == "38") && (j+2 == len(low) || !isWordByte(low[j+2])) {
				return true
			}
		}
		from = i + 1
	}
}

// timedOutAt is \btimed?\s*out\b.
func timedOutAt(low string) bool {
	for from := 0; ; {
		i := strings.Index(low[from:], "time")
		if i < 0 {
			return false
		}
		i += from
		if i == 0 || !isWordByte(low[i-1]) {
			j := i + 4
			if j < len(low) && low[j] == 'd' {
				j++
			}
			for j < len(low) && isSpaceByte(low[j]) {
				j++
			}
			if strings.HasPrefix(low[j:], "out") && (j+3 == len(low) || !isWordByte(low[j+3])) {
				return true
			}
		}
		from = i + 1
	}
}

// loopAt is crash[- ]?loop.
func loopAt(low string) bool {
	for from := 0; ; {
		i := strings.Index(low[from:], "crash")
		if i < 0 {
			return false
		}
		i += from
		j := i + 5
		if strings.HasPrefix(low[j:], "loop") {
			return true
		}
		if j < len(low) && (low[j] == '-' || low[j] == ' ') && strings.HasPrefix(low[j+1:], "loop") {
			return true
		}
		from = i + 1
	}
}

// planTimeoutAt is plan[- ]?timeout.
func planTimeoutAt(low string) bool {
	for from := 0; ; {
		i := strings.Index(low[from:], "plan")
		if i < 0 {
			return false
		}
		i += from
		j := i + 4
		if strings.HasPrefix(low[j:], "timeout") {
			return true
		}
		if j < len(low) && (low[j] == '-' || low[j] == ' ') && strings.HasPrefix(low[j+1:], "timeout") {
			return true
		}
		from = i + 1
	}
}

// wordStartAt says whether low holds lit with a word boundary before it.
func wordStartAt(low, lit string) bool {
	for from := 0; ; {
		i := strings.Index(low[from:], lit)
		if i < 0 {
			return false
		}
		i += from
		if i == 0 || !isWordByte(low[i-1]) {
			return true
		}
		from = i + 1
	}
}

// skipSpace is the index of the first byte of s from i that is not whitespace.
func skipSpace(s string, i int) int {
	for i < len(s) && isSpaceByte(s[i]) {
		i++
	}
	return i
}

// anchoredPrefilter are the alternatives that start the line: ^SIG(?:\d+|\s), ^Process:\s, ^Exception Type:, ^Crashed Thread:, ^#\d+\s,
// ^\*\s*thread # and ^\s*(?:\*\s*)?frame #.
func anchoredPrefilter(low string) bool {
	if strings.HasPrefix(low, "sig") && len(low) > 3 && (isDigitByte(low[3]) || isSpaceByte(low[3])) {
		return true
	}
	if strings.HasPrefix(low, "process:") && len(low) > 8 && isSpaceByte(low[8]) || strings.HasPrefix(low, "exception type:") || strings.HasPrefix(low, "crashed thread:") {
		return true
	}
	if strings.HasPrefix(low, "#") {
		j := 1
		for j < len(low) && isDigitByte(low[j]) {
			j++
		}
		if j > 1 && j < len(low) && isSpaceByte(low[j]) {
			return true
		}
	}
	if strings.HasPrefix(low, "*") && strings.HasPrefix(low[skipSpace(low, 1):], "thread #") {
		return true
	}
	rest := low[skipSpace(low, 0):]
	if strings.HasPrefix(rest, "*") {
		rest = rest[skipSpace(rest, 1):]
	}
	return strings.HasPrefix(rest, "frame #")
}
