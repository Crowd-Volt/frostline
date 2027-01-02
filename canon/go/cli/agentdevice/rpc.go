package agentdevice

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"

	"frostline/domain/lazyre"
	"frostline/internal/strictjson"
)

// rpcRequest is the daemon envelope agent-device clients post to /rpc.
type rpcRequest struct {
	ID      json.RawMessage `json:"id"`
	JSONRPC string          `json:"jsonrpc"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params"`
}

// commandParams are the params of agent_device.command. token (0.21.41 repeats the secret here) is read only to be
// ignored: the headers are what is checked, on every route.
type commandParams struct {
	Flags       map[string]json.RawMessage `json:"flags"`
	Meta        map[string]json.RawMessage `json:"meta"`
	Input       json.RawMessage            `json:"input"`
	Session     string                     `json:"session"`
	Command     string                     `json:"command"`
	Token       string                     `json:"token"`
	Positionals []string                   `json:"positionals"`
}

// Error codes clients branch on (data.code), with the JSON-RPC code each travels under.
const (
	codeInvalidArgs  = "INVALID_ARGS"
	codeUnsupported  = "UNSUPPORTED_OPERATION"
	codeFailed       = "COMMAND_FAILED"
	codeUnauthorized = "UNAUTHORIZED"
	codeNoSession    = "SESSION_NOT_FOUND"
	codeAmbiguous    = "AMBIGUOUS_MATCH"
)

var rpcCodes = map[string]int{codeInvalidArgs: -32602, codeUnsupported: -32601, codeFailed: -32000, codeUnauthorized: -32001,
	codeNoSession: -32000, codeAmbiguous: -32000}

// rpcError is a refused or failed request.
type rpcError struct {
	Code    string
	Message string
	Reason  string
	Hint    string
	Details map[string]any // more of details
	Keys    []string       // details.keys: the request's keys the refusal is about
}

func (e *rpcError) Error() string { return e.Message }

func invalid(message, reason string) *rpcError {
	return &rpcError{Code: codeInvalidArgs, Message: message, Reason: reason}
}

func unsupported(what string) *rpcError {
	return &rpcError{Code: codeUnsupported, Message: what + " is not supported by frostline agent-device",
		Hint: "supported: " + supportedList()}
}

// idPattern bounds a request id: a client's own id comes back in the reply, so it is a short plain token.
var idPattern = lazyre.New(`^"[A-Za-z0-9._:-]{1,128}"$|^[0-9]{1,15}$`)

// decodeRequest reads one envelope: strict JSON (no duplicate keys, no invalid UTF-8), JSON-RPC 2.0, a plain id.
func decodeRequest(body []byte) (rpcRequest, *rpcError) {
	var req rpcRequest
	if err := strictjson.Validate(body); err != nil {
		return req, invalid("the request is not valid JSON: "+err.Error(), "invalid_json")
	}
	decoder := json.NewDecoder(bytes.NewReader(body))
	if err := decoder.Decode(&req); err != nil {
		return req, invalid("the request is not a JSON-RPC object", "invalid_json")
	}
	if req.JSONRPC != "2.0" || req.Method == "" {
		return req, invalid("the request is not JSON-RPC 2.0", "invalid_request")
	}
	if !idPattern.Match(req.ID) {
		req.ID = nil
		return req, invalid("the request id must be a short string or number", "invalid_request")
	}
	return req, nil
}

func decodeCommand(raw json.RawMessage) (commandParams, *rpcError) {
	var p commandParams
	if len(raw) == 0 || json.Unmarshal(raw, &p) != nil {
		return p, invalid("params must be an object with session, command, positionals and flags", "invalid_params")
	}
	if p.Session == "" {
		p.Session = "default"
	}
	if !sessionPattern.MatchString(p.Session) {
		return p, invalid("the session name must be 1 to 64 letters, digits, '.', '_' or '-'", "invalid_session")
	}
	if len(p.Positionals) > 16 {
		return p, invalid("too many positionals", "invalid_params")
	}
	return p, nil
}

var sessionPattern = lazyre.New(`^[A-Za-z0-9._-]{1,64}$`)

// rpcResult writes {jsonrpc, id, result:{ok:true, data}}.
func rpcResult(w http.ResponseWriter, id json.RawMessage, data any) {
	writeJSON(w, http.StatusOK, map[string]any{"jsonrpc": "2.0", "id": rawID(id), "result": map[string]any{"ok": true, "data": data}})
}

// rpcFailure writes {jsonrpc, id, error:{code, message, data:{code, message, details, hint}}} with HTTP 400, as the
// reference daemon answers a refused command (401 for an auth refusal).
func rpcFailure(w http.ResponseWriter, id json.RawMessage, err error) {
	var e *rpcError
	if !errors.As(err, &e) {
		e = &rpcError{Code: codeFailed, Message: err.Error()}
	}
	data := map[string]any{"code": e.Code, "message": e.Message}
	if e.Reason != "" || len(e.Keys) > 0 {
		details := map[string]any{"reason": e.Reason}
		if len(e.Keys) > 0 {
			details["keys"] = e.Keys
		}
		for name, value := range e.Details {
			details[name] = value
		}
		data["details"] = details
	}
	if e.Hint != "" {
		data["hint"] = e.Hint
	}
	status := http.StatusBadRequest
	if e.Code == codeUnauthorized {
		status = http.StatusUnauthorized
	}
	writeJSON(w, status, map[string]any{"jsonrpc": "2.0", "id": rawID(id),
		"error": map[string]any{"code": rpcCodes[e.Code], "message": e.Message, "data": data}})
}

func rawID(id json.RawMessage) any {
	if len(id) == 0 {
		return nil
	}
	return id
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	var buf bytes.Buffer
	encoder := json.NewEncoder(&buf)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(body); err != nil {
		status = http.StatusInternalServerError
		buf.Reset()
		buf.WriteString(`{"error":"encode"}` + "\n")
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_, _ = w.Write(buf.Bytes())
}
