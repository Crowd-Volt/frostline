package agentdevice

import (
	"strconv"

	"frostline/domain/lazyre"
)

// refPattern is a ref as an agent-device client sends it: bare (@e3) or pinned to a frame generation, in either spelling the
// clients use (0.21.41 prints @e3~s12, 0.21.48 prints @e3-s12 and reads both). The bounds are the core's own: at most four
// index digits, and a generation the core starts at a random value below 2^48 and keeps below maxGeneration.
var refPattern = lazyre.New(`^@?e([1-9][0-9]{0,3})(?:[~-]s([1-9][0-9]{0,15}))?$`)

// coreRefPattern is a ref as the core's look rows carry it: @e3~s120970255197993.
var coreRefPattern = lazyre.New(`^@e([1-9][0-9]{0,3})~s([1-9][0-9]{0,15})$`)

// maxGeneration is the core's bound on a ref frame generation (2^53-1, exact as a JSON number in the client).
const maxGeneration = 1<<53 - 1

// clientRef is a parsed agent-device ref.
type clientRef struct {
	index      int
	generation uint64 // 0: bare
}

// parseRef reads a ref positional; false when it is not one.
func parseRef(s string) (clientRef, bool) {
	m := refPattern.FindStringSubmatch(s)
	if m == nil {
		return clientRef{}, false
	}
	index, err := strconv.Atoi(m[1])
	if err != nil {
		return clientRef{}, false
	}
	var gen uint64
	if m[2] != "" {
		if gen, err = strconv.ParseUint(m[2], 10, 64); err != nil || gen >= maxGeneration {
			return clientRef{}, false
		}
	}
	return clientRef{index: index, generation: gen}, true
}

// coreRef is the core's spelling of the ref, pinned to the generation the client named, else to the generation of the
// session's last complete snapshot. The core checks the pin against its own ref frame, which it expires before every input,
// so a stale ref fails there; the adapter keeps no frame of its own.
func (r clientRef) coreRef(session uint64) (string, bool) {
	gen := r.generation
	if gen == 0 {
		gen = session
	}
	if gen == 0 {
		return "", false
	}
	return "@e" + strconv.Itoa(r.index) + "~s" + strconv.FormatUint(gen, 10), true
}

// splitCoreRef reads a look row's ref into the agent-device ref ("e3") and its generation.
func splitCoreRef(s string) (string, uint64, bool) {
	m := coreRefPattern.FindStringSubmatch(s)
	if m == nil {
		return "", 0, false
	}
	gen, err := strconv.ParseUint(m[2], 10, 64)
	if err != nil || gen >= maxGeneration {
		return "", 0, false
	}
	return "e" + m[1], gen, true
}
