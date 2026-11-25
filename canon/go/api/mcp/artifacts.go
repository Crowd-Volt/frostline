package mcp

import (
	"context"
	"errors"
	"net/url"
	"regexp"
	"strings"

	"frostline/cli/codemode"
)

var artifactID = regexp.MustCompile(`^[0-9a-f]{32}$`) //nolint:gochecknoglobals // a compiled constant

var errBadArtifact = errors.New("invalid artifact resource")

func notFound(id any, message string) *rpcResponse {
	return response(id, nil, &rpcError{Code: codeNoResouce, Message: message})
}

// artifactCommand turns frostline://artifacts[/ID][?query] into the artifacts command that answers it, with the rules
// of frostline_mcp.artifact_resource (urlsplit, parse_qs strict with two fields at most, no repeated key).
func artifactCommand(raw any) ([]string, error) {
	uri, ok := raw.(string)
	if !ok || len([]rune(uri)) > 512 {
		return nil, errBadArtifact
	}
	parsed, err := url.Parse(uri)
	if err != nil || parsed.Scheme != "frostline" || parsed.Host != "artifacts" || parsed.Fragment != "" || parsed.User != nil || parsed.Opaque != "" {
		return nil, errBadArtifact
	}
	query, err := strictQuery(parsed.RawQuery)
	if err != nil {
		return nil, err
	}
	var argv []string
	switch {
	case parsed.EscapedPath() == "" && onlyKeys(query, "cursor", "limit"):
		argv = []string{"artifacts", "list"}
	case artifactID.MatchString(strings.TrimPrefix(parsed.EscapedPath(), "/")) && strings.HasPrefix(parsed.EscapedPath(), "/") && onlyKeys(query, "offset", "length"):
		argv = []string{"artifacts", "read", strings.TrimPrefix(parsed.EscapedPath(), "/")}
	default:
		return nil, errBadArtifact
	}
	for _, pair := range query {
		valid := artifactID.MatchString(pair[1])
		if pair[0] != "cursor" {
			valid = pair[1] != "" && strings.Trim(pair[1], "0123456789") == ""
		}
		if !valid {
			return nil, errBadArtifact
		}
		argv = append(argv, "--"+pair[0]+"="+pair[1])
	}
	return argv, nil
}

// strictQuery is parse_qs(keep_blank_values=True, strict_parsing=True, max_num_fields=2) with no repeated key.
func strictQuery(raw string) ([][2]string, error) {
	if raw == "" {
		return nil, nil
	}
	fields := strings.Split(raw, "&")
	if len(fields) > 2 {
		return nil, errBadArtifact
	}
	pairs := make([][2]string, 0, len(fields))
	seen := map[string]bool{}
	for _, field := range fields {
		name, value, found := strings.Cut(field, "=")
		if !found {
			return nil, errBadArtifact
		}
		key, keyErr := url.QueryUnescape(name)
		decoded, valueErr := url.QueryUnescape(value)
		if keyErr != nil || valueErr != nil || seen[key] {
			return nil, errBadArtifact
		}
		seen[key] = true
		pairs = append(pairs, [2]string{key, decoded})
	}
	return pairs, nil
}

func onlyKeys(query [][2]string, first, second string) bool {
	for _, pair := range query {
		if pair[0] != first && pair[0] != second {
			return false
		}
	}
	return true
}

func (s *Server) artifactResource(ctx context.Context, id, uri any) *rpcResponse {
	argv, err := artifactCommand(uri)
	if err != nil || s.Invoker == nil {
		return notFound(id, "resource not found")
	}
	stdout, code, err := s.Invoker.Invoke(ctx, append([]string{"--json"}, argv...), nil)
	if err != nil {
		return notFound(id, "resource not found")
	}
	lines := strings.Split(strings.TrimSpace(string(stdout)), "\n")
	out, err := codemode.ParseRecord([]byte(lines[len(lines)-1]))
	if err != nil || !out.IsObject() {
		return notFound(id, "resource not found")
	}
	if code != 0 || !out.Truthy("ok") {
		message := "resource not found"
		if out.Has("message") {
			message = out.Text("message")
		}
		return notFound(id, message)
	}
	content := map[string]any{"uri": uri}
	if argv[1] == "read" {
		if !out.Has("data_b64") {
			return notFound(id, "resource not found")
		}
		content["mimeType"], content["blob"] = "application/octet-stream", out.Text("data_b64")
	} else {
		content["mimeType"], content["text"] = "application/json", out.JSON(codemode.JSONStyle{Compact: true})
	}
	return response(id, map[string]any{"contents": []any{content}}, nil)
}
