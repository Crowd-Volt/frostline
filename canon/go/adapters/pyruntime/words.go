package pyruntime

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

// launchWords writes a typed spec as the words of the runtime's own `up` or `relaunch` grammar, which the runtime's parser checks: each
// field is `--flag=value` (a value that starts with `-` is still a value), a switch is its flag when true, a launch's arguments
// keep their order (text is `--app-arg`, a secret's name is `--secret-arg`), and the target, the one positional, goes last after
// `--`. The runtime's grammar is its own dialect: nothing above this adapter sees a command line.
func launchWords(spec any, skip ...string) ([]string, error) {
	raw, err := json.Marshal(spec)
	if err != nil {
		return nil, fmt.Errorf("the launch's words: %w", err)
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		return nil, fmt.Errorf("the launch's words: %w", err)
	}
	keys := make([]string, 0, len(fields))
	for key := range fields {
		if !slices.Contains(skip, key) {
			keys = append(keys, key)
		}
	}
	slices.Sort(keys)
	out := []string{}
	var target string
	for _, key := range keys {
		flag := "--" + strings.ReplaceAll(key, "_", "-")
		if key == "from_device" {
			flag = "--from"
		}
		var items []json.RawMessage
		if json.Unmarshal(fields[key], &items) != nil {
			items = []json.RawMessage{fields[key]}
		}
		for _, item := range items {
			var text string
			var flagged bool
			var secret struct {
				Secret string `json:"secret"`
			}
			switch {
			case json.Unmarshal(item, &flagged) == nil:
				if flagged {
					out = append(out, flag)
				}
			case json.Unmarshal(item, &text) == nil && key == "target":
				target = text
			case json.Unmarshal(item, &text) == nil:
				out = append(out, flag+"="+text)
			case json.Unmarshal(item, &secret) == nil && key == "app_arg" && secret.Secret != "":
				out = append(out, "--secret-arg="+secret.Secret)
			default:
				out = append(out, flag+"="+string(item)) // a number
			}
		}
	}
	if target != "" {
		out = append(out, "--", target)
	}
	return out, nil
}
