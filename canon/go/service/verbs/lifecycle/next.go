package lifecycleverbs

import "frostline/domain/nextstep"

// sayNext writes a next step into an answer that is still a map.
func sayNext(answer map[string]any, said nextstep.Said) {
	delete(answer, "next")
	if said.Next != "" {
		answer["next"] = said.Next
	}
	if said.Hint != "" {
		answer["hint"] = said.Hint
	}
	if len(said.Or) != 0 {
		answer["or"] = said.Or
	}
}

// saidNext is the step that an answer holds, for the words a person reads.
func saidNext(answer map[string]any) nextstep.Said {
	said := nextstep.Said{Next: str(answer, "next"), Hint: str(answer, "hint")}
	switch or := answer["or"].(type) {
	case []string:
		said.Or = or
	case []any: // a step of the runtime answered it
		for _, one := range or {
			if other, ok := one.(string); ok {
				said.Or = append(said.Or, other)
			}
		}
	}
	return said
}

// settleNext writes each nextstep.Step under "next" in an answer, and in the objects and lists it holds, for the device of the call. A row about
// another device has its step written before, with sayNext.
func settleNext(answer map[string]any, device string) {
	if step, ok := answer["next"].(nextstep.Step); ok && answer != nil {
		sayNext(answer, step.Said(device))
	}
	for _, value := range answer {
		settleIn(value, device)
	}
}

// checkNext keeps nothing but a command under next, whoever wrote it: a text that is none joins the hint.
func checkNext(answer map[string]any) {
	if said := saidNext(answer); said.Next != "" && !nextstep.IsCommand(said.Next) {
		delete(answer, "or")
		sayNext(answer, said.Checked())
	}
}

func settleIn(value any, device string) {
	switch v := value.(type) {
	case map[string]any:
		settleNext(v, device)
	case []map[string]any:
		for _, one := range v {
			settleNext(one, device)
		}
	case []any:
		for _, one := range v {
			settleIn(one, device)
		}
	}
}
