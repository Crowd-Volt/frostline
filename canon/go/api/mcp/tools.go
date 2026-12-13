package mcp

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"

	"frostline/codemode"
)

const maxCheckPathBytes = 1024

// toolResult is frostline_mcp.tool_result: one text block with the record, the images, and isError. A result with no image also
// sends the record as structuredContent (MCP 2025-06-18), the same object as the text, so a typed client reads it without parsing
// text. A result with images does not: a client that prefers structuredContent shows the model that alone and drops the content
// blocks (Codex, codex-rs protocol models.rs as_function_call_output_payload), so the pictures would be lost.
type toolResult struct {
	text    string
	record  *codemode.Record
	images  []*codemode.Record
	isError bool
}

// wire is the result as the client reads it; structured says the session's protocol has structuredContent.
func (r toolResult) wire(structured bool) map[string]any {
	content := []any{map[string]any{"type": "text", "text": r.text}}
	for _, image := range r.images {
		content = append(content, json.RawMessage(image.JSON(codemode.JSONStyle{Compact: true})))
	}
	out := map[string]any{"content": content, "isError": r.isError}
	if structured && len(r.images) == 0 && r.record.IsObject() {
		out["structuredContent"] = json.RawMessage(r.text)
	}
	return out
}

// structuredSince is the first protocol version with structuredContent.
const structuredSince = "2025-06-18"

// structured says whether the session's protocol (as initialize settled it; "" before one, read as the newest) has structuredContent.
// The versions are dates, and protocol is always one negotiated() settled, so comparing them as strings orders them.
func structured(protocol string) bool { return protocol == "" || protocol >= structuredSince }

// negotiated is the protocol initialize settles for a requested version: that one if this server speaks it, else its newest.
func negotiated(requested string) string {
	if slices.Contains(protocols, requested) {
		return requested
	}
	return protocols[0]
}

// resultVersions is each tool's result record version. One moves when a key a client may read in that tool's record changes meaning
// or goes away; a new key does not move it.
var resultVersions = map[string]int{ //nolint:gochecknoglobals // a constant table
	codemode.ToolExecute: 1, codemode.ToolSearch: 1, "rn": 1, "net": 1, codemode.ToolApp: 1,
}

// resultSchema names the contract of a tool's result record, written into the record as "schema" (the idea is x86sim's
// https://github.com/x86sim/x86sim/commit/462c0f7f, GPL-3.0-or-later; reimplemented).
func resultSchema(tool string) string {
	version, ok := resultVersions[tool]
	if !ok {
		version = 1
	}
	return "frostline." + tool + "/" + strconv.Itoa(version)
}

// versioned writes the tool's schema into its result record and renders the text again.
func (r toolResult) versioned(tool string) toolResult {
	if !r.record.IsObject() {
		return r
	}
	r.record.SetString("schema", resultSchema(tool))
	r.text = r.record.JSON(codemode.JSONStyle{Compact: true})
	return r
}

// knownTool is a tool this server or a front answers: only their results carry a schema.
func (s *Server) knownTool(tool string) bool {
	return slices.Contains(s.Surface.MCPToolNames(), tool) || slices.Contains(codemode.MachineToolNames(), tool)
}

func resultOf(record *codemode.Record, images []*codemode.Record, success bool) toolResult {
	return toolResult{text: record.JSON(codemode.JSONStyle{Compact: true}), record: record, images: images,
		isError: !success && !record.IsTrue("ok")}
}

func toolError(kind, message string) toolResult {
	record := codemode.NewObject()
	record.SetBool("ok", false)
	record.SetString("error", kind)
	record.SetString("message", message)
	return resultOf(record, nil, false)
}

// usageError is a refused tool argument (Python's ValueError and TypeError).
type usageError struct{ message string }

func (e *usageError) Error() string { return e.message }

func usage(message string) error { return &usageError{message: message} }

func (s *Server) callTool(ctx context.Context, name string, args map[string]any) toolResult {
	if slices.Contains(codemode.MachineToolNames(), name) {
		return s.machineTool(ctx, name, args)
	}
	allowed, known := s.Surface.MCPToolArguments(name)
	if !known {
		return toolError("usage", "use execute or search")
	}
	if name == codemode.ToolExecute && s.ClientFiles {
		allowed = append(allowed, "source")
	}
	for key := range args {
		if !slices.Contains(allowed, key) {
			return toolError("usage", "unexpected tool argument")
		}
	}
	var result toolResult
	var err error
	if name == codemode.ToolSearch {
		result, err = s.search(ctx, args)
	} else {
		result, err = s.execute(ctx, args)
	}
	var refused *usageError
	switch {
	case err == nil:
		return result
	case errors.As(err, &refused):
		return toolError("usage", clip(refused.message, 250))
	case errors.Is(err, ErrInvokeTimeout):
		return toolError("timeout", "frostline run timed out")
	case errors.Is(err, syscall.EAGAIN), errors.Is(err, syscall.ENOMEM):
		// The box's MCP broker unit bounds its sessions' tasks and memory (TasksMax, MemoryMax).
		return toolError("full", "could not start frostline run: this box's MCP sessions have reached their process or memory limit; close other sessions, then try again")
	default:
		return toolError("member-cli", "could not start frostline run")
	}
}

// machineTool is a tool that acts on the machine the agent runs on (rn, net). The front there answers it before it reaches
// the box; a call that arrives here came through a front that does not carry it.
func (s *Server) machineTool(ctx context.Context, name string, args map[string]any) toolResult {
	if s.Machine == nil {
		return toolError("unsupported", name+" runs on your machine, not on the box, and the frostline there does not carry it: "+
			"update frostline on your machine (frostline update), or run frostline "+name+" in a terminal there")
	}
	raw, err := json.Marshal(args)
	if err != nil {
		return toolError("usage", name+" takes an object of arguments")
	}
	return resultOf(s.Machine(ctx, name, raw), nil, false)
}

func (s *Server) search(ctx context.Context, args map[string]any) (toolResult, error) {
	raw, err := json.Marshal(args)
	if err != nil {
		return toolResult{}, usage("search takes a query string or query, namespace, limit and offset options")
	}
	page, err := s.Surface.SearchFor(raw, func() *[]string { return s.liveDevices(ctx) })
	if err != nil {
		return toolResult{}, usage(err.Error())
	}
	record, err := codemode.ParseRecord([]byte(page.PythonJSON(true, false)))
	if err != nil {
		return toolResult{}, usage(err.Error())
	}
	return resultOf(record, nil, true), nil
}

func (s *Server) execute(ctx context.Context, args map[string]any) (toolResult, error) {
	args, failure, err := s.resolveFile(args)
	if err != nil {
		return toolResult{}, err
	}
	if failure != nil {
		return resultOf(failure, nil, false), nil
	}
	device := ""
	if s.Device != nil {
		device = s.Device()
	}
	if raw, present := args["device"]; present {
		name, ok := raw.(string)
		if !ok {
			return toolResult{}, usage("device must be a name")
		}
		device = name
	}
	if problem := deviceNameProblem(device); problem != "" {
		return toolResult{}, usage(problem)
	}
	if s.Custody != nil {
		if s.Custody(device) {
			record := codemode.NewObject()
			record.SetBool("ok", false)
			record.SetString("error", "permission")
			record.SetString("message", "device "+device+" belongs to another agent session: an agent acts only on its own session's devices")
			record.SetString("next", "use your own device, or a device no other agent session owns")
			record.SetString("refused_by", "custody")
			return resultOf(record, nil, false), nil
		}
	}
	argv, script, err := runInput(args)
	if err != nil {
		return toolResult{}, err
	}
	command := []string{"--json"}
	if device != "" {
		command = append(command, "--device", device)
	}
	if s.BeforeRun != nil {
		if refused := s.BeforeRun(ctx); refused != nil {
			return toolError("session", clip(refused.Error(), 250)), nil
		}
	}
	stdout, code, err := s.Invoker.Invoke(ctx, append(command, argv...), script)
	if err != nil {
		return toolResult{}, err
	}
	lines := strings.Split(strings.TrimSpace(string(stdout)), "\n")
	record, parseErr := codemode.ParseRecord([]byte(lines[len(lines)-1]))
	if parseErr != nil || strings.TrimSpace(string(stdout)) == "" {
		// A reply that is not JSON is a tool result, not a failure of this call.
		return toolError("member-cli", "frostline run returned no JSON result"), nil //nolint:nilerr // reported in the result
	}
	if !record.IsObject() {
		return toolError("member-cli", "frostline run returned no result object"), nil
	}
	if code != 0 {
		record.SetBool("ok", false)
	}
	images := record.Pop("_images")
	return resultOf(record, images, false), nil
}

// deviceNameProblem is frostline_users.device_name_error(name, allow_auto=False).
func deviceNameProblem(name string) string {
	switch name {
	case "":
		return ""
	case "auto":
		return "--device auto is for up; name the device"
	}
	for i, r := range name {
		if r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || (i > 0 && r == '-') {
			continue
		}
		return deviceRefusal(name)
	}
	if utf8.RuneCountInString(name) > 16 {
		return deviceRefusal(name)
	}
	return ""
}

func deviceRefusal(name string) string {
	return fmt.Sprintf("device must match [0-9A-Za-z][0-9A-Za-z-]{0,15}: at most 16 characters (got %d), starting with an ASCII letter or digit; the rest may also include hyphens", utf8.RuneCountInString(name))
}

// resolveFile is frostline_mcp.resolve_file: execute's file, read where the agent is.
func (s *Server) resolveFile(args map[string]any) (map[string]any, *codemode.Record, error) {
	if _, present := args["file"]; !present {
		if _, script := args["script"]; !script {
			return nil, nil, usage("execute needs script (inline code) or file (a check file on your machine)")
		}
		return args, nil, nil
	}
	_, script := args["script"]
	_, lang := args["lang"]
	if script || lang {
		return nil, nil, usage("execute takes script or file, not both (its extension sets the kind)")
	}
	if s.ClientFiles {
		return nil, fileFailure("file-not-resolved", "this Frostline machine does not open paths on your machine, and the client "+
			"that started it did not send the file", "update Frostline on your machine, then call again"), nil
	}
	resolved := map[string]any{}
	for key, value := range args {
		if key != "file" {
			resolved[key] = value
		}
	}
	text, lang2, source, failure := s.agentFile(args["file"])
	if failure != nil {
		return nil, failure, nil
	}
	resolved["script"], resolved["lang"], resolved["source"] = text, lang2, source
	return resolved, nil, nil
}

type fileField struct {
	value any
	key   string
}

func fileFailure(kind, message, next string, fields ...fileField) *codemode.Record {
	record := codemode.NewObject()
	record.SetBool("ok", false)
	record.SetString("error", kind)
	record.SetString("message", message)
	for _, f := range fields {
		switch typed := f.value.(type) {
		case string:
			record.SetString(f.key, typed)
		case int:
			record.SetInt(f.key, int64(typed))
		case []string:
			record.SetRecord(f.key, codemode.StringList(typed))
		}
	}
	if next != "" {
		record.SetString("next", next)
	}
	return record
}

// agentFile is frostline_mcp.agent_file: the script, its language and its file name, or a typed failure.
func (s *Server) agentFile(raw any) (string, string, string, *codemode.Record) {
	path, ok := raw.(string)
	if !ok || pythonStrip(path) == "" || utf8.RuneCountInString(path) > maxCheckPathBytes || strings.Contains(path, "\x00") {
		return "", "", "", fileFailure("usage", "file must be a path on your machine, up to 1024 characters", "")
	}
	shown := clip(path, 200)
	kinds, limit := s.Surface.CheckFiles()
	suffix := strings.ToLower(pythonExt(path))
	lang, known := kinds[suffix]
	if !known {
		names := make([]string, 0, len(kinds))
		for name := range kinds {
			names = append(names, name)
		}
		sort.Strings(names)
		return "", "", "", fileFailure("file-kind", shown+" is not a check file: name it .ts or .js (a script) or .yaml (a Maestro flow)",
			"save the check as checks/NAME.ts, then call execute({file: ...}) again", fileField{shown, "path"}, fileField{names, "kinds"})
	}
	data, refusal, err := readCheck(s.Folders, expandUser(path), limit)
	var notRegular *notRegularError
	switch {
	case refusal != nil && !refusal.Missing:
		return "", "", "", fileFailure("file-outside", "execute refused: "+refusal.Message, refusal.Next, fileField{"agent", "where"})
	case refusal != nil || errors.Is(err, os.ErrNotExist):
		inner := codemode.Quote(shown, true)
		return "", "", "", fileFailure("file-not-found", "no file "+shown+" on the agent's machine (where you call execute from)",
			"save the check at "+shown+" first (your Write tool), then call execute({file: "+inner+"}) again",
			fileField{shown, "path"}, fileField{"agent", "where"})
	case errors.As(err, &notRegular):
		return "", "", "", fileFailure("file-not-text", shown+" is not a regular file", "", fileField{shown, "path"}, fileField{"agent", "where"})
	case errors.Is(err, codemode.ErrHardLinked):
		return "", "", "", fileFailure("file-not-text", shown+" has other hard links, so it may be another of your files under a second name",
			"save the check as a file of its own, then call again", fileField{shown, "path"}, fileField{"agent", "where"})
	case err != nil:
		return "", "", "", fileFailure("file-not-text", "cannot read "+shown+" on the agent's machine: "+strerror(err), "",
			fileField{shown, "path"}, fileField{"agent", "where"})
	case len(data) > limit:
		return "", "", "", fileFailure("file-too-large", fmt.Sprintf("%s is larger than %d KiB", shown, limit>>10),
			"split the check into smaller files", fileField{shown, "path"}, fileField{limit, "limit"})
	case !utf8.Valid(data):
		return "", "", "", fileFailure("file-not-text", shown+" is not UTF-8 text", "", fileField{shown, "path"}, fileField{"agent", "where"})
	case pythonStrip(string(data)) == "":
		return "", "", "", fileFailure("file-not-text", shown+" is empty", "write the check into it, then call again", fileField{shown, "path"})
	}
	return string(data), lang, clip(filepath.Base(path), 120), nil
}

type notRegularError struct{}

func (*notRegularError) Error() string { return "not a regular file" }

// readCheck reads at most limit+1 bytes of a check file the folders allow (codemode.Folders, the rule the app tool reads
// builds by), opened below its folder's own root without blocking on a FIFO: a regular file with one link. A symlink as the
// last path part is refused, as is one in the path that leads out of the folders.
func readCheck(folders *codemode.Folders, path string, limit int) ([]byte, *codemode.FolderRefusal, error) {
	resolved, root, refusal := folders.Resolve(path)
	if refusal != nil {
		return nil, refusal, nil
	}
	if info, err := os.Lstat(folders.Join(path)); err == nil && info.Mode()&fs.ModeSymlink != 0 {
		return nil, nil, &notRegularError{}
	}
	file, err := codemode.OpenFile(root, resolved, syscall.O_NONBLOCK|syscall.O_CLOEXEC)
	if errors.Is(err, codemode.ErrNotRegular) {
		return nil, nil, &notRegularError{}
	}
	if err != nil {
		return nil, nil, err //nolint:wrapcheck // matched with errors.Is and shown as strerror
	}
	defer func() { _ = file.Close() }()
	data, err := io.ReadAll(io.LimitReader(file, int64(limit)+1))
	return data, nil, err //nolint:wrapcheck // shown as strerror
}

// strerror is Python's OSError.strerror: the C library message, capitalized.
func strerror(err error) string {
	var errno syscall.Errno
	text := err.Error()
	if errors.As(err, &errno) {
		text = errno.Error()
	}
	first, width := utf8.DecodeRuneInString(text)
	return string(unicode.ToUpper(first)) + text[width:]
}

// pythonExt is os.path.splitext's suffix: leading dots of the name are not a separator.
func pythonExt(path string) string {
	name := filepath.Base(path)
	if strings.HasSuffix(path, "/") {
		return ""
	}
	trimmed := strings.TrimLeft(name, ".")
	dot := strings.LastIndexByte(trimmed, '.')
	if dot < 0 {
		return ""
	}
	return trimmed[dot:]
}

func expandUser(path string) string {
	if path != "~" && !strings.HasPrefix(path, "~/") {
		return path
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return path
	}
	return home + path[1:]
}

func clip(text string, limit int) string {
	runes := []rune(text)
	if len(runes) > limit {
		return string(runes[:limit])
	}
	return text
}

type numericBound struct {
	name     string
	minimum  string
	maximum  string
	low      float64
	high     float64
	integral bool
}

//nolint:gochecknoglobals // a constant table
var runBounds = []numericBound{
	{"timeout", "0.5", "600.0", 0.5, codemode.MaxTimeoutSeconds, false},
	{"wait", "0", "600.0", 0, codemode.MaxTimeoutSeconds, false},
	{"out_tokens", "256", "20000", codemode.MinOutTokens, codemode.MaxOutTokens, true},
}

// runInput is frostline_mcp.run_input: the argv and stdin of the one `frostline run -` behind execute.
func runInput(args map[string]any) ([]string, []byte, error) {
	script, ok := args["script"].(string)
	if !ok || pythonStrip(script) == "" {
		return nil, nil, usage("execute needs a non-empty script or a file")
	}
	if len(script) > codemode.MaxScriptBytes {
		return nil, nil, usage("script exceeds 64 KiB")
	}
	lang := "js"
	if raw, present := args["lang"]; present {
		lang, _ = raw.(string)
		if lang != "js" && lang != "ts" && lang != "flow" {
			return nil, nil, usage("lang must be js or ts")
		}
	}
	argv := []string{"run", "-", "--lang", lang, "--mcp-images"}
	if raw, present := args["source"]; present && raw != nil {
		source, isText := raw.(string)
		if !isText || source == "" || utf8.RuneCountInString(source) > 120 || strings.ContainsAny(source, "/\x00") {
			return nil, nil, usage("source must be a file name")
		}
		argv = append(argv, "--source="+source)
	}
	for _, bound := range runBounds {
		raw, present := args[bound.name]
		if !present {
			continue
		}
		literal, ok := raw.(json.Number)
		number, err := strconv.ParseFloat(string(literal), 64)
		isInt := ok && !strings.ContainsAny(string(literal), ".eE")
		if !ok || err != nil || math.IsInf(number, 0) || math.IsNaN(number) || number < bound.low || number > bound.high || (bound.integral && !isInt) {
			return nil, nil, usage(fmt.Sprintf("%s must be between %s and %s", bound.name, bound.minimum, bound.maximum))
		}
		argv = append(argv, "--"+strings.ReplaceAll(bound.name, "_", "-")+"="+pythonNumber(string(literal)))
	}
	return argv, []byte(script), nil
}

// pythonNumber prints a JSON number as Python's str of the int or float json.loads makes of it.
func pythonNumber(literal string) string {
	record, err := codemode.ParseRecord([]byte(`{"n":` + literal + `}`))
	if err != nil {
		return literal
	}
	text := strings.TrimSuffix(strings.TrimPrefix(record.JSON(codemode.JSONStyle{Compact: true}), `{"n":`), "}")
	if text == "-0" {
		return "0" // Python's int has no negative zero
	}
	return text
}

// pythonStrip is str.strip(): Go's whitespace plus the information separators U+001C to U+001F.
func pythonStrip(text string) string {
	return strings.TrimFunc(text, func(r rune) bool { return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f) })
}
