package rn

import (
	"fmt"

	"frostline/domain/nextstep"
)

// anew is the call's own `rn up` once more. An answer writes it with the app, the port and the options of the call (Env.said).
func anew() nextstep.Step { return nextstep.Frostline("rn", "up") }

// upWords is this `rn up` on another port, as the words after `frostline`.
func upWords(o *Options, port int) []string {
	words := []string{"rn", "up"}
	if o.App != "" && !o.picked {
		words = append(words, o.App)
	}
	if port != 8081 {
		words = append(words, "--port", fmt.Sprint(port))
	}
	for _, forward := range o.Forward {
		words = append(words, "--forward", fmt.Sprint(forward))
	}
	if o.WaitFor != "" {
		words = append(words, "--wait-for", o.WaitFor)
	}
	if o.LabelWait > 0 {
		words = append(words, "--timeout", fmt.Sprint(int(o.LabelWait.Seconds())))
	}
	if o.Queue > 0 {
		words = append(words, "--queue", fmt.Sprint(o.Queue))
	}
	if o.Minutes != 0 && o.Minutes != 60 {
		words = append(words, "--minutes", fmt.Sprint(o.Minutes))
	}
	return words
}

// said is a step in the answer to this call: it names the call's device, and anew is the call as it was typed. o is nil for a call that was
// no rn up.
func (e *Env) said(o *Options, step nextstep.Step) nextstep.Said {
	said := step.Said(e.Device)
	if o == nil {
		return said
	}
	bare, whole := anew().Said(e.Device).Next, nextstep.Frostline(upWords(o, o.Port)...).Said(e.Device).Next
	if said.Next == bare {
		said.Next = whole
	}
	for i := range said.Or {
		if said.Or[i] == bare {
			said.Or[i] = whole
		}
	}
	return said
}

// withNext is an answer with its next step.
func (e *Env) withNext(answer map[string]any, o *Options, step nextstep.Step) map[string]any {
	return sayNext(answer, e.said(o, step))
}

// settle writes the step that an answer holds under "next". One that the box wrote is a text already, and stays.
func (e *Env) settle(answer map[string]any, o *Options) {
	if step, isStep := answer["next"].(nextstep.Step); isStep {
		e.withNext(answer, o, step)
	}
}

func sayNext(answer map[string]any, said nextstep.Said) map[string]any {
	for _, key := range []string{"next", "hint", "or"} {
		delete(answer, key)
	}
	if said.Next != "" {
		answer["next"] = said.Next
	}
	if said.Hint != "" {
		answer["hint"] = said.Hint
	}
	if len(said.Or) != 0 {
		answer["or"] = said.Or
	}
	return answer
}

// nextIn is the next step in an answer: the box's own, or one that sayNext wrote.
func nextIn(answer map[string]any) nextstep.Said {
	said := nextstep.Said{Next: text(answer, "next"), Hint: text(answer, "hint")}
	switch or := answer["or"].(type) {
	case []string:
		said.Or = or
	case []any:
		for _, one := range or {
			if other, isText := one.(string); isText {
				said.Or = append(said.Or, other)
			}
		}
	}
	return said
}
