package compare

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
)

// Approval is a change a reviewer accepted: a whole step, or the region and labels of one.
type Approval struct {
	Region []float64 `json:"region"`
	Labels []string  `json:"labels"`
	Step   int       `json:"step"`
}

const maxApproveBytes = 1 << 20

const approveShape = "--approve takes a list of {step: N, region: [x,y,w,h], labels: [...]} (region and labels optional)"

// LoadApprovals reads the changes a reviewer accepted from a JSON file, or from a YAML one of the same shape: a list (optionally
// under an `approve` key) of items with `step`, `region: [x, y, w, h]` and `labels` as a flow list or a block list.
func LoadApprovals(path, shown string) ([]Approval, *Error) {
	file, err := os.Open(path) // #nosec G304 -- the reviewer's own file
	if err != nil {
		return nil, usage("--approve: cannot read %s (%v)", shown, reason(err))
	}
	raw, err := io.ReadAll(io.LimitReader(file, maxApproveBytes+1))
	_ = file.Close()
	switch {
	case err != nil:
		return nil, usage("--approve: cannot read %s (%v)", shown, reason(err))
	case len(raw) > maxApproveBytes:
		return nil, usage("--approve: %s exceeds %d MiB", shown, maxApproveBytes>>20)
	}
	var data any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if decoder.Decode(&data) != nil || decoder.More() {
		parsed, err := parseYAMLList(string(raw))
		if err != nil {
			return nil, usage("--approve: cannot read %s (%v)", shown, err)
		}
		data = parsed
	}
	if object, ok := data.(map[string]any); ok {
		data = object["approve"]
	}
	items, ok := data.([]any)
	if !ok {
		return nil, usage("%s", approveShape)
	}
	out := make([]Approval, 0, len(items))
	for _, item := range items {
		object, isObject := item.(map[string]any)
		step, isInt := toInt(object["step"])
		if !isObject || !isInt {
			return nil, usage("%s", approveShape)
		}
		approval := Approval{Step: step}
		if region, present := object["region"]; present && region != nil {
			list, listOK := region.([]any)
			if !listOK || len(list) != 4 {
				return nil, usage("%s", approveShape)
			}
			for _, v := range list {
				number, numberOK := toFloat(v)
				if !numberOK {
					return nil, usage("%s", approveShape)
				}
				approval.Region = append(approval.Region, number)
			}
		}
		if labels, present := object["labels"]; present && labels != nil {
			list, listOK := labels.([]any)
			if !listOK {
				return nil, usage("%s", approveShape)
			}
			for _, v := range list {
				approval.Labels = append(approval.Labels, fmt.Sprint(v))
			}
		}
		out = append(out, approval)
	}
	return out, nil
}

func toInt(v any) (int, bool) {
	switch n := v.(type) {
	case json.Number:
		i, err := strconv.Atoi(n.String())
		return i, err == nil
	case int:
		return n, true
	}
	return 0, false
}

func toFloat(v any) (float64, bool) {
	switch n := v.(type) {
	case json.Number:
		f, err := n.Float64()
		return f, err == nil
	case int:
		return float64(n), true
	}
	return 0, false
}

func inside(g Pixels, region []float64, i int) bool {
	r := g.Regions[i]
	x, y, w, h := region[0], region[1], region[2], region[3]
	return float64(r.X) >= x && float64(r.Y) >= y && float64(r.X+r.W) <= x+w && float64(r.Y+r.H) <= y+h
}

// approved is true when every change of the step is covered: an item with no region and no labels covers the whole step.
func approved(step *StepResult, items []Approval) bool {
	var mine []Approval
	for _, item := range items {
		if item.Step == step.N {
			mine = append(mine, item)
		}
	}
	if len(mine) == 0 {
		return false
	}
	var regions [][]float64
	labels := map[string]bool{}
	for _, item := range mine {
		if item.Region == nil && len(item.Labels) == 0 {
			return true
		}
		if item.Region != nil {
			regions = append(regions, item.Region)
		}
		for _, label := range item.Labels {
			labels[label] = true
		}
	}
	if step.Pixels != nil {
		for i := range step.Pixels.Regions {
			covered := false
			for _, region := range regions {
				covered = covered || inside(*step.Pixels, region, i)
			}
			if !covered {
				return false
			}
		}
	}
	for _, name := range step.Tree.names() {
		if !labels[name] {
			return false
		}
	}
	return true
}

// stripComment cuts a trailing ` # comment`, but not a # inside a quoted scalar ("Tab #1").
func stripComment(line string) string {
	var quote rune
	for i, r := range line {
		switch {
		case quote != 0:
			if r == quote {
				quote = 0
			}
		case r == '"' || r == '\'':
			quote = r
		case r == '#' && i > 0 && (line[i-1] == ' ' || line[i-1] == '\t'):
			return line[:i]
		}
	}
	return line
}

// parseYAMLList reads the small YAML an approvals file is: `- step: 1` items with indented `region:` and `labels:` keys, flow lists
// in brackets, block lists of `- text`, and `#` comments. Anything else is refused rather than guessed at.
func parseYAMLList(text string) (any, error) {
	var items []any
	var current map[string]any
	var listKey string
	top := false
	for number, line := range strings.Split(text, "\n") {
		line = stripComment(line)
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") || trimmed == "---" {
			continue
		}
		indent := len(line) - len(strings.TrimLeft(line, " "))
		bad := fmt.Errorf("not JSON, and not the simple YAML list: line %d", number+1)
		switch {
		case trimmed == "approve:" && indent == 0:
			top = true
		case strings.HasPrefix(trimmed, "- ") && (top && indent <= 2 || !top && indent == 0) && strings.Contains(trimmed, ":") &&
			!strings.HasPrefix(strings.TrimSpace(trimmed[2:]), "\""):
			current, listKey = map[string]any{}, ""
			items = append(items, current)
			if err := setKey(current, strings.TrimSpace(trimmed[2:]), &listKey); err != nil {
				return nil, bad
			}
		case strings.HasPrefix(trimmed, "- ") && listKey != "" && current != nil:
			list, _ := current[listKey].([]any)
			current[listKey] = append(list, unquote(strings.TrimSpace(trimmed[2:])))
		case current != nil && indent > 0:
			if err := setKey(current, trimmed, &listKey); err != nil {
				return nil, bad
			}
		default:
			return nil, bad
		}
	}
	return items, nil
}

func setKey(into map[string]any, pair string, listKey *string) error {
	key, value, found := strings.Cut(pair, ":")
	key, value = strings.TrimSpace(key), strings.TrimSpace(value)
	if !found || key == "" {
		return fmt.Errorf("a key is needed")
	}
	*listKey = ""
	switch {
	case value == "":
		*listKey = key
		into[key] = []any{}
	case strings.HasPrefix(value, "["):
		if !strings.HasSuffix(value, "]") {
			return fmt.Errorf("an unclosed list")
		}
		list := []any{}
		for _, part := range strings.Split(strings.TrimSuffix(strings.TrimPrefix(value, "["), "]"), ",") {
			if part = strings.TrimSpace(part); part != "" {
				list = append(list, unquote(part))
			}
		}
		into[key] = list
	default:
		into[key] = unquote(value)
	}
	return nil
}

// unquote reads a YAML scalar: a number stays a number, a quoted string loses its quotes.
func unquote(value string) any {
	if len(value) >= 2 && (value[0] == '"' && value[len(value)-1] == '"' || value[0] == '\'' && value[len(value)-1] == '\'') {
		return value[1 : len(value)-1]
	}
	if _, err := strconv.ParseFloat(value, 64); err == nil {
		return json.Number(value)
	}
	return value
}
