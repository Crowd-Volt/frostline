package mcp

import (
	"bufio"
	"bytes"
	"encoding/json"
	"io"
)

// ReadClientRequest reads the agent's next request line, holding no more than the server's own limit. A longer line is
// drained and answered here: answer is then the parse error and line is empty.
func ReadClientRequest(reader *bufio.Reader) (line, answer []byte, err error) {
	line, err = readLine(reader)
	if string(line) != overlong {
		return line, nil, err
	}
	var here bytes.Buffer
	if werr := write(&here, response(nil, nil, &rpcError{Code: codeParse, Message: "parse error"})); werr != nil {
		return nil, nil, werr
	}
	return nil, here.Bytes(), err
}

// ClientRequest is the agent's end of an MCP session piped to a box whose server runs with ClientFiles. It takes one
// request line and returns the lines to send on (each ends in a newline) and the lines to answer the agent with here.
// An execute call that names a file is rewritten to the file's text, read on this machine; one whose file cannot be sent
// is answered here and not sent. Every other line goes on byte for byte. Only s.Surface and s.ReadFile are used.
func (s *Server) ClientRequest(line []byte) (forward, answer []byte, err error) {
	msg, whole := decodeLine(line)
	if !whole {
		return line, nil, nil // the box answers the parse error
	}
	items, batch := msg.([]any)
	if !batch {
		items = []any{msg}
	}
	if !anyFileCall(items) {
		return line, nil, nil
	}
	var out, here bytes.Buffer
	for _, item := range items {
		if err := s.clientItem(item, &out, &here); err != nil {
			return nil, nil, err
		}
	}
	return out.Bytes(), here.Bytes(), nil
}

// decodeLine reads one JSON value that fills the line, keeping its numbers as written.
func decodeLine(line []byte) (any, bool) {
	var msg any
	decoder := json.NewDecoder(bytes.NewReader(line))
	decoder.UseNumber()
	err := decoder.Decode(&msg)
	return msg, err == nil && len(bytes.TrimSpace(line[decoder.InputOffset():])) == 0
}

// fileCall returns the parts of an execute call that names a file.
func fileCall(item any) (msg, params, args map[string]any, ok bool) {
	msg, _ = item.(map[string]any)
	params, _ = msg["params"].(map[string]any)
	args, _ = params["arguments"].(map[string]any)
	_, ok = args["file"]
	return msg, params, args, ok && msg["method"] == "tools/call" && params["name"] == "execute"
}

func anyFileCall(items []any) bool {
	for _, item := range items {
		if _, _, _, ok := fileCall(item); ok {
			return true
		}
	}
	return false
}

func (s *Server) clientItem(item any, out, here io.Writer) error {
	msg, params, args, isFile := fileCall(item)
	if !isFile {
		return writeLine(out, item)
	}
	reader := &Server{Surface: s.Surface, ReadFile: s.ReadFile} // reads here, whatever s.ClientFiles says
	resolved, failure, err := reader.resolveFile(args)
	var result toolResult
	switch {
	case err != nil:
		result = toolError("usage", clip(err.Error(), 250))
	case failure != nil:
		result = resultOf(failure, nil, false)
	default:
		params["arguments"] = resolved
		return writeLine(out, msg)
	}
	if msg["id"] == nil {
		return nil
	}
	return write(here, response(msg["id"], result.wire(), nil))
}

func writeLine(out io.Writer, value any) error {
	encoder := json.NewEncoder(out)
	encoder.SetEscapeHTML(false)
	return encoder.Encode(value) //nolint:wrapcheck // a value decoded from JSON, written to a buffer
}
