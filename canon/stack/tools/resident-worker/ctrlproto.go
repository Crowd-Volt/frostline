package main

// The device control protocol (first served by the retired Python frostline_ctrl_sock.py): a u32 big-endian length, then one strict
// JSON-RPC 2.0 object. Requests are capped at 4 KiB, replies at 8 MiB.
//
// Versions (CTRL-SPEC.md). A request may carry "v": the protocol version it speaks. The server speaks ctrlVersion and
// ctrlVersion-1 (one release of skew between a running supervisor and a newer caller, or the reverse). A request without
// "v" is version 1 (the Python client). Version 2 adds the request-ID log: tap's rid/epoch/generation, seen, tombstone, and
// ping's v/epoch/generation; a version-1 request is answered in the version-1 shape.

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net"
	"slices"
	"time"
)

const (
	ctrlVersion     = 2
	ctrlPlanMethod  = 1 // the version of "plan" this server takes, as a version-2 ping says
	ctrlFacts       = 1 // the version of the envelope's "session" it takes, as the same ping says
	ctrlLooks       = 1 // the version of the tree's "wait_ms" and "reader" it takes, as the same ping says
	ctrlMinVersion  = ctrlVersion - 1
	ctrlMaxRequest  = 4 * 1024
	ctrlMaxResponse = 8 * 1024 * 1024
	ctrlMaxID       = 1<<53 - 1
	ctrlMaxPresent  = math.MaxUint64
	ctrlMaxHoldMS   = 10_000
	ctrlMaxCoord    = 4096
	ctrlMaxNodes    = 50_000
)

// ctrlError is a typed refusal: {code, message, data} on the wire.
type ctrlError struct {
	Data    map[string]any `json:"data"`
	Code    string         `json:"code"`
	Message string         `json:"message"`
}

func (e *ctrlError) Error() string { return e.Code + ": " + e.Message }

func cfail(code, message string, data map[string]any) *ctrlError {
	if data == nil {
		data = map[string]any{}
	}
	return &ctrlError{Code: code, Message: message, Data: data}
}

type ctrlRequest struct {
	Params map[string]json.RawMessage
	// Session is what the core read of this session's record as it sent the request (nil: it sent none).
	Session map[string]any
	Method  string
	ID      int64
	V       int
}

// readFrame reads one frame; io.EOF only between frames. The length is checked before the body is read.
func readFrame(c net.Conn, limit int, deadline time.Time) ([]byte, error) {
	if err := c.SetReadDeadline(deadline); err != nil {
		return nil, err
	}
	var hdr [4]byte
	if n, err := io.ReadFull(c, hdr[:]); err != nil {
		if n == 0 && errors.Is(err, io.EOF) {
			return nil, io.EOF
		}
		return nil, ctrlRefuse("incomplete control socket frame")
	}
	size := binary.BigEndian.Uint32(hdr[:])
	if size == 0 || size > uint32(limit) {
		return nil, ctrlRefuse("frame exceeds size limit")
	}
	body := make([]byte, size)
	if _, err := io.ReadFull(c, body); err != nil {
		return nil, ctrlRefuse("incomplete control socket frame")
	}
	if err := ctrlValidate(body); err != nil {
		return nil, ctrlRefuse("invalid JSON payload")
	}
	return body, nil
}

// frame encodes v as one length-prefixed frame of at most limit payload bytes.
func frame(v any, limit int) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, ctrlRefuse("invalid JSON payload")
	}
	body := bytes.TrimSuffix(buf.Bytes(), []byte("\n"))
	if len(body) == 0 || len(body) > limit {
		return nil, ctrlRefuse("frame exceeds size limit")
	}
	return append(binary.BigEndian.AppendUint32(make([]byte, 0, len(body)+4), uint32(len(body))), body...), nil
}

func isInt(raw json.RawMessage, lo, hi int64) (int64, bool) {
	var n json.Number
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	if d.Decode(&n) != nil || bytes.ContainsAny(raw, ".eE") {
		return 0, false
	}
	v, err := n.Int64()
	return v, err == nil && v >= lo && v <= hi
}

func isUint(raw json.RawMessage) (uint64, bool) {
	var v uint64
	if bytes.ContainsAny(raw, ".eE-") || json.Unmarshal(raw, &v) != nil {
		return 0, false
	}
	return v, true
}

func isBool(raw json.RawMessage) (bool, bool) {
	s := string(bytes.TrimSpace(raw))
	return s == "true", s == "true" || s == "false"
}

func isCoord(raw json.RawMessage) (float64, bool) {
	var v float64
	s := string(bytes.TrimSpace(raw))
	if s == "" || s[0] == '"' || s == "true" || s == "false" || s == "null" || json.Unmarshal(raw, &v) != nil {
		return 0, false
	}
	return v, v >= 0 && v < ctrlMaxCoord
}

func keys(m map[string]json.RawMessage, want ...string) bool {
	if len(m) != len(want) {
		return false
	}
	for _, k := range want {
		if _, ok := m[k]; !ok {
			return false
		}
	}
	return true
}

// keysAmong says that m has no key but these.
func keysAmong(m map[string]json.RawMessage, allowed ...string) bool {
	for k := range m {
		if !slices.Contains(allowed, k) {
			return false
		}
	}
	return true
}

// parseRequest (the retired frostline_ctrl_sock._request): the exact envelope and per-method parameters.
func parseRequest(body []byte) (*ctrlRequest, error) {
	var env map[string]json.RawMessage
	if json.Unmarshal(body, &env) != nil {
		return nil, ctrlRefuse("invalid request envelope")
	}
	r := &ctrlRequest{V: 1}
	if raw, ok := env["v"]; ok {
		v, ok := isInt(raw, ctrlMinVersion, ctrlVersion)
		if !ok {
			return nil, ctrlRefuse("unsupported control protocol version")
		}
		r.V = int(v)
		delete(env, "v")
	}
	if raw, ok := env["session"]; ok {
		if r.V < 2 || json.Unmarshal(raw, &r.Session) != nil || r.Session == nil {
			return nil, ctrlRefuse("invalid session facts")
		}
		delete(env, "session")
	}
	if !keys(env, "jsonrpc", "id", "method", "params") || string(env["jsonrpc"]) != `"2.0"` {
		return nil, ctrlRefuse("invalid request envelope")
	}
	id, ok := isInt(env["id"], 1, ctrlMaxID)
	if !ok {
		return nil, ctrlRefuse("invalid request envelope")
	}
	r.ID = id
	if json.Unmarshal(env["method"], &r.Method) != nil || json.Unmarshal(env["params"], &r.Params) != nil ||
		!bytes.HasPrefix(bytes.TrimSpace(env["params"]), []byte("{")) {
		return nil, ctrlRefuse("invalid method or params")
	}
	p := r.Params
	valid := false
	switch r.Method {
	case "ping":
		valid = len(p) == 0
	case "tree", "look":
		_, a := isBool(p["all_nodes"])
		_, h := isBool(p["hit"])
		// wait_ms and reader: who looks and how long it waits, or neither
		_, w := isInt(p["wait_ms"], 1, ctrlCallBudget.Milliseconds())
		_, n := isInt(p["reader"], 1, 1<<31-1)
		valid = keysAmong(p, "all_nodes", "hit", "wait_ms", "reader") && a && h && (p["wait_ms"] == nil || w) && (p["reader"] == nil || n)
	case "tap":
		_, x := isCoord(p["x"])
		_, y := isCoord(p["y"])
		_, hold := isInt(p["hold_ms"], 0, ctrlMaxHoldMS)
		if r.V >= 2 { // the request-ID log: rid, the epoch and the generation the caller sends to
			rid, ok1 := isString(p["rid"])
			epoch, ok2 := isString(p["epoch"])
			_, gen := isInt(p["generation"], 1, 1<<31-1)
			valid = keys(p, "x", "y", "hold_ms", "rid", "epoch", "generation") && x && y && hold && ok1 && validRID(rid) &&
				ok2 && validEpoch(epoch) && gen
		} else {
			valid = keys(p, "x", "y", "hold_ms") && x && y && hold
		}
	case "frame.capture":
		epoch, ok := isString(p["epoch"])
		_, gen := isInt(p["generation"], 1, 1<<31-1)
		_, to := isInt(p["timeout_ms"], 1, 5000)
		want := []string{"epoch", "generation", "timeout_ms"}
		native := true
		if raw, has := p["native"]; has { // exactly {"scale": 0..3}
			var n map[string]json.RawMessage
			native = bytes.HasPrefix(bytes.TrimSpace(raw), []byte("{")) && json.Unmarshal(raw, &n) == nil && keys(n, "scale")
			if native {
				_, native = isInt(n["scale"], 0, 3)
			}
			want = append(want, "native")
		}
		held := true
		if raw, has := p["held"]; has { // only true, and never with the native lane (a frozen device renders at a step only)
			on, isBoolean := isBool(raw)
			_, both := p["native"]
			held = isBoolean && on && !both
			want = append(want, "held")
		}
		valid = r.V >= 2 && keys(p, want...) && ok && validEpoch(epoch) && gen && to && native && held
	case "seen":
		rid, ok := isString(p["rid"])
		valid = r.V >= 2 && keys(p, "rid") && ok && validRID(rid)
	case "tombstone": // fenced like a tap: the epoch and generation the caller means, checked before anything is recorded
		rid, ok1 := isString(p["rid"])
		epoch, ok2 := isString(p["epoch"])
		_, gen := isInt(p["generation"], 1, 1<<31-1)
		valid = r.V >= 2 && keys(p, "rid", "epoch", "generation") && ok1 && validRID(rid) && ok2 && validEpoch(epoch) && gen
	case "plan":
		valid = validPlanParams(r.V, p)
	case "present_wait":
		_, after := isUint(p["after"])
		_, to := isInt(p["timeout_ms"], 1, 1000)
		valid = keys(p, "after", "timeout_ms") && after && to
	}
	if !valid {
		return nil, ctrlRefuse("unknown method or invalid params")
	}
	return r, nil
}

// checkResult (the retired frostline_ctrl_sock._result): a dispatcher's answer must fit the method's shape.
func checkResult(method string, result map[string]any) error {
	switch method {
	case "ping":
		if s, ok := result["session"].(string); !ok || s == "" || (len(result) != 1 && (len(result) != 7 || result["plan"] != ctrlPlanMethod || result["facts"] != ctrlFacts || result["looks"] != ctrlLooks)) {
			return ctrlRefuse("invalid ping result")
		}
	case "frame.capture":
		w, ok1 := result["width"].(int)
		h, ok2 := result["height"].(int)
		n, ok3 := result["bytes"].(int)
		r, ok4 := result["receipt"].(map[string]any)
		format, lane := result["format"], r["lane"]
		keys := 12
		if m, said := r["render_media"]; said { // the presented lane's frame render time (presentRecord's bounds)
			if v, ok := m.(float64); !ok || lane != "presented" || !(v > 0 && v < renderMediaMost) {
				return ctrlRefuse("invalid capture result")
			}
			keys++
		}
		if len(result) != 5 || !ok1 || !ok2 || !ok3 || !ok4 || w < 1 || h < 1 || n != w*h*4 || n > captureMaxBytes ||
			len(r) != keys || r["kind"] != captureKind ||
			((format != "rgba8" || lane != "presented") && (format != "bgra8" || lane != "native")) {
			return ctrlRefuse("invalid capture result")
		}
	case "seen", "tombstone":
		st, ok := result["state"].(string)
		if !ok || len(result) != 4 || (st != "seen" && st != "tombstoned" && st != "not_seen") {
			return ctrlRefuse("invalid request-log result")
		}
	case "present_wait":
		c, ok := result["count"]
		if len(result) != 1 || !ok {
			return ctrlRefuse("invalid present result")
		}
		if c != nil {
			if n, ok := c.(uint64); !ok || n < 1 {
				return ctrlRefuse("invalid present result")
			}
		}
	case "tap", "plan":
		plan, ok1 := result["plan"].(int)
		inj, ok2 := result["injector"].(string)
		known := 2
		if late, there := result["stretched_ms"]; there && method == "plan" { // only a plan's, and only when it was
			if ms, ok := late.(int); !ok || ms < 1 || ms > planLateMax {
				return ctrlRefuse("invalid plan result")
			}
			known++
		}
		if len(result) != known || !ok1 || !ok2 || plan < 1 || plan > 2147483646 || inj == "" || len(inj) > 64 {
			return ctrlRefuse("invalid tap result")
		}
	case "tree", "look":
		st, ok := result["status"].(string)
		if !ok || len(st) > 64 {
			return ctrlRefuse("invalid observer result")
		}
		if nodes, present := result["nodes"]; present {
			list, ok := nodes.([]any)
			if !ok || len(list) > ctrlMaxNodes {
				return ctrlRefuse("invalid observer result")
			}
			for _, n := range list {
				if _, ok := n.(map[string]any); !ok {
					return ctrlRefuse("invalid observer result")
				}
			}
		}
	}
	return nil
}

// isString is a JSON string member (no other type).
func isString(raw json.RawMessage) (string, bool) {
	t := bytes.TrimSpace(raw)
	if len(t) < 2 || t[0] != '"' {
		return "", false
	}
	var v string
	if json.Unmarshal(t, &v) != nil {
		return "", false
	}
	return v, true
}
