package callerio

import (
	"encoding/json"
	"errors"

	"frostline/api/wire"
	"frostline/domain/gesture"
)

// errInlinePlan refuses a --plan-json the call frame cannot carry, before the frame encoder fails it as "frame exceeds size
// limit" (REVIEW-1986b N1). The gesture verb on the box applies the same 32 KiB rule.
var errInlinePlan = errors.New("gesture multitouch: " + gesture.InlineTooLarge)

// inlinePlanTooLarge is whether a --plan-json argument (a JSON string, as the frame carries it) is more than an inline plan may be:
// over 32 KiB of plan, or so much escaping (pretty-printed newlines) that the escaped text would crowd the 64 KiB call frame.
func inlinePlanTooLarge(raw json.RawMessage) bool {
	var plan string
	return raw != nil && json.Unmarshal(raw, &plan) == nil && (len(plan) > gesture.MaxInline || len(raw) > wire.MaxRequest*3/4)
}
