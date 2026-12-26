//go:build linux

package run

import (
	"context"
	"maps"

	"frostline/codemode/runjson"
	"frostline/internal/metrolog"
)

// withConsole adds to a read of the script log what the packager of a React Native project wrote for the app: its console calls, its
// warnings and its errors, with the project's own file and line. Metro is told of them, the device often is not (an error that the app's
// router catches stands in Metro's log alone), so `lines` was empty and the answer read as if nothing had gone wrong. They are fields of
// their own: a check that holds `lines` to be empty means what the device logged.
func (b *Broker) withConsole(ctx context.Context, c *call, args, out map[string]any, tail int) {
	if c != nil && c.cursor != "" || !runjson.Truthy(out["ok"]) {
		return
	}
	device := b.deviceOf(c)
	source := b.consoleLog(ctx, device)
	if source.Path == "" {
		return
	}
	b.mu.Lock()
	from := b.consoleAt[device]
	b.mu.Unlock()
	if !runjson.Truthy(args["since_last"]) {
		from = 0
	}
	grep, _ := args["grep"].(string)
	read, err := metrolog.Read(source.Path, from, grep)
	if err != nil {
		return
	}
	b.mu.Lock()
	b.consoleAt[device] = read.End
	b.mu.Unlock()
	phone, own := b.phone(ctx, device, nil)
	if last, unsure, lerr := source.LastFrom(from, phone); lerr == nil {
		maps.Copy(out, b.errorFields(ctx, device, &source, last, unsure, own))
	}
	if several := source.Several(); several != nil { // the rows are of all of them
		out["console_phones"] = plainJSON(several)
	}
	rows, cut := make([]any, len(read.Rows)), read.Cut
	for i := range read.Rows {
		rows[i] = plainJSON(&read.Rows[i])
	}
	if len(rows) > tail {
		rows, cut = rows[len(rows)-tail:], true
	}
	room := runLogBytes - runjson.Size(out)
	first := len(rows)
	for first > 0 {
		if room -= runjson.Size(rows[first-1]) + 1; room < 0 {
			cut = true
			break
		}
		first--
	}
	out["console"], out["console_log"] = rows[first:], source.Path
	if cut {
		out["truncated"] = true
	}
}

// consoleLog is the packager's log of a device's app, without a path for a device without one and for a delegated run.
func (b *Broker) consoleLog(ctx context.Context, device string) metrolog.Source {
	if b.scoped || b.opts.Console == nil {
		return metrolog.Source{}
	}
	return b.opts.Console(ctx, device)
}

// plainJSON is a value as an answer's own maps and lists.
func plainJSON(value any) any {
	raw := runjson.Encode(value)
	out, err := runjson.Decode(raw)
	if err != nil {
		return nil
	}
	return out
}
