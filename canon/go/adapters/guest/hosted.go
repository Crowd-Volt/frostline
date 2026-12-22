package guest

import (
	"encoding/json"
	"math"
	"unicode/utf8"

	"frostline/domain/observe"
)

// The replies below are the app observer's and the view-service processes' answers to the commands the full-tree read
// sends, and the file DisplayHost writes for a system alert. Each is bounded, valid UTF-8, strict JSON; anything else is
// refused, and the caller leaves that part out (a missing part never fails the tree).

const (
	maxHostedHosts   = 1024
	maxHitAnswers    = 4096
	maxAlertButtons  = 64
	maxAlertBytes    = 64 << 10
	maxHostedProcess = 255
)

// ValidateHosted checks one view-service process's tree reply (status ok and at least one node). Its nodes are read as the
// app's are: one odd node never rejects the rest.
func ValidateHosted(data []byte, pid int, process string) (observe.HostedTree, error) {
	var wire struct {
		RunMS   *float64          `json:"run_ms"`
		Status  string            `json:"status"`
		Nodes   []json.RawMessage `json:"nodes"`
		Windows []observe.Window  `json:"windows"`
		slowWire
	}
	if len(data) > maxReplyBytes || !utf8.Valid(data) || !strictJSON(data) || json.Unmarshal(data, &wire) != nil ||
		wire.Status != "ok" || len(wire.Nodes) == 0 || len(wire.Nodes) > maxNodes {
		return observe.HostedTree{}, ErrInvalidTree
	}
	nodes, _ := decodeNodes(wire.Nodes)
	if len(nodes) == 0 {
		return observe.HostedTree{}, ErrInvalidTree
	}
	if len(process) > maxHostedProcess {
		process = process[:maxHostedProcess]
	}
	run := wire.RunMS
	if run != nil && (math.IsNaN(*run) || math.IsInf(*run, 0)) {
		run = nil
	}
	return observe.HostedTree{PID: pid, Process: observe.TerminalText(process), Nodes: nodes, Windows: checkedWindows(wire.Windows), RunMS: run,
		Slow: wire.slow()}, nil
}

// ValidateRemoteHosts checks the app's answer to remotehosts: where it hosts each remote layer context.
func ValidateRemoteHosts(data []byte) ([]observe.RemoteHost, error) {
	var wire struct {
		Status string               `json:"status"`
		Hosts  []observe.RemoteHost `json:"hosts"`
	}
	if len(data) > maxReplyBytes || !utf8.Valid(data) || !strictJSON(data) || json.Unmarshal(data, &wire) != nil ||
		wire.Status != "ok" || len(wire.Hosts) > maxHostedHosts {
		return nil, ErrInvalidTree
	}
	hosts := wire.Hosts[:0]
	for i := range wire.Hosts {
		if inRange(wire.Hosts[i].Frame) {
			hosts = append(hosts, wire.Hosts[i])
		}
	}
	return hosts, nil
}

// ValidateHit checks the app's answer to hitremote.
func ValidateHit(data []byte) (observe.HitAnswer, error) {
	var wire struct {
		Status      string    `json:"status"`
		Answers     []float64 `json:"answers"`
		RemoteViews float64   `json:"remote_views"`
	}
	if len(data) > maxReplyBytes || !utf8.Valid(data) || !strictJSON(data) || json.Unmarshal(data, &wire) != nil ||
		wire.Status != "ok" || len(wire.Answers) > maxHitAnswers || math.IsNaN(wire.RemoteViews) {
		return observe.HitAnswer{}, ErrInvalidTree
	}
	return observe.HitAnswer{Answers: wire.Answers, RemoteViews: wire.RemoteViews}, nil
}

// ValidateAlert checks the system-alert file: the alert is there only while its state is "visible" (it is then
// answered or cancelled, and nothing shows). A file that is not a visible alert is no alert, not an error. Titles and
// messages are made safe for a terminal.
func ValidateAlert(data []byte) (*observe.AlertFile, error) {
	var wire struct {
		State        string                `json:"state"`
		Title        *string               `json:"title"`
		Message      *string               `json:"message"`
		Platter      []float64             `json:"platter"`
		MessageFrame []float64             `json:"message_frame"`
		Buttons      []observe.AlertButton `json:"buttons"`
		Serial       uint64                `json:"serial"`
	}
	if len(data) > maxAlertBytes || !utf8.Valid(data) || !strictJSON(data) || json.Unmarshal(data, &wire) != nil ||
		len(wire.Buttons) > maxAlertButtons || wire.Serial >= 1<<53 || !inRange(wire.Platter) || !inRange(wire.MessageFrame) {
		return nil, ErrInvalidTree
	}
	if wire.State != "visible" {
		return nil, nil //nolint:nilnil // not a visible alert
	}
	alert := &observe.AlertFile{Platter: wire.Platter, MessageFrame: wire.MessageFrame, Serial: wire.Serial}
	if wire.Title != nil {
		alert.Title = observe.TerminalText(*wire.Title)
	}
	if wire.Message != nil {
		alert.Message = observe.TerminalText(*wire.Message)
	}
	for i := range wire.Buttons {
		if !inRange(wire.Buttons[i].Frame) {
			return nil, ErrInvalidTree
		}
		alert.Buttons = append(alert.Buttons, observe.AlertButton{Title: observe.TerminalText(wire.Buttons[i].Title), Frame: wire.Buttons[i].Frame})
	}
	return alert, nil
}
