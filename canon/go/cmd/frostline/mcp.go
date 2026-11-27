package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/api/mcp"
	"frostline/api/wire"
	"frostline/cli/codemode"
	"frostline/cli/session"
)

const (
	mcpInvokeTimeout  = 1800 * time.Second
	mcpOneShotTimeout = 4*time.Hour + time.Minute
	maxInvokeStdout   = 64 << 20
)

// mcpHelp is frostline_cliux.MCP_HELP.
const mcpHelp = `usage: frostline mcp [--connect] [--device NAME] [--session ID | --name NAME] [--keep] [--grace SECONDS]
       frostline mcp call TOOL [JSON-OBJECT]

Run JavaScript or TypeScript with execute. Search for operations or read the frostline://run/fl.d.ts resource.
The MCP client speaks JSON-RPC on stdin/stdout.

  frostline mcp                    serve the tools on stdio (what the client runs)
  frostline mcp --connect          print the laptop command that adds this box to Claude Code
  frostline mcp install --client claude --device NAME
                                   on the laptop client, register MCP and install the Frostline skill
  frostline mcp --device NAME      every tool call goes to this device unless the call names another
                                   (the same as FROSTLINE_DEVICE=NAME)

One connection is one agent session with its own device, a-ID (a-NAME with --name); calls that name no device go to it. When the
connection ends, the device and its services go down after the grace (--grace SECONDS, 5 to 3600, default 120); --keep opts out.
Reconnect with --session ID within the grace and it is the same session. The agent is told its ID when it connects.

A shell call prints one JSON MCP tool result with content blocks and exits 1
if the tool reports an error. Arguments default to {}.

examples:
  frostline mcp call execute '{"device":"sim-2","script":"console.log(d.status())"}'
  claude mcp add frostline -- frostline mcp
  claude mcp add frostline -- ssh USER@BOX frostline mcp
The tools mirror the CLI verbs (up, tap, screenshot, ui_tree, ...); the ` + "`help`" + ` tool lists every verb and option.
`

var releasePattern = regexp.MustCompile(`canon(\d+\.\d+(?:\.\d+){0,2})`)

// kitRelease is frostline_config.kit_release's version number, or "dev".
func kitRelease(kit string) string {
	for _, source := range []string{"KIT-FILES.json", "core.json"} {
		data, err := os.ReadFile(filepath.Join(kit, "stack", source)) // #nosec G304 -- the installed kit's own files
		if err != nil {
			continue
		}
		var record map[string]json.RawMessage
		var release string
		if json.Unmarshal(data, &record) != nil || json.Unmarshal(record["release"], &release) != nil {
			continue
		}
		if match := releasePattern.FindStringSubmatch(release); match != nil {
			return match[1]
		}
	}
	return "dev"
}

// mcpOptions are the words `frostline mcp` takes.
type mcpOptions struct {
	sessionID  string
	grace      string
	keep       bool
	listTools  bool
	clientFile bool
	graceGiven bool
}

// parseMCP is take_session_args followed by frostline_mcp.options: it returns the options or an argparse-style error.
func parseMCP(words []string) (mcpOptions, string) {
	var o mcpOptions
	var named, sessionGiven string
	for k := 0; k < len(words); k++ {
		word := words[k]
		flag, value, eq := strings.Cut(word, "=")
		switch {
		case flag == "--session" || flag == "--name" || flag == "--grace":
			if !eq {
				k++
				value = ""
				if k < len(words) {
					value = words[k]
				}
			}
			switch flag {
			case "--session":
				sessionGiven = value
			case "--name":
				named = value
			default:
				o.grace, o.graceGiven = value, true
			}
		case word == "--keep":
			o.keep = true
		case word == "--list-tools":
			o.listTools = true
		case word == "--client-files":
			o.clientFile = true
		default:
			return o, "unrecognized arguments: " + strings.Join(words[k:], " ")
		}
	}
	o.sessionID = sessionGiven
	if o.sessionID == "" {
		o.sessionID = named
	}
	return o, ""
}

// routeMCP serves `frostline mcp` and its subcommands in the front.
func (app *frontend) routeMCP(ctx context.Context, tokens []string, device wire.DeviceID, kit string) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "mcp" {
		return 0, false
	}
	words := tokens[1:]
	switch {
	case helpRequested(words):
		_, _ = fmt.Fprint(app.stdout, mcpHelp)
		return 0, true
	case len(words) > 0 && words[0] == "install":
		_ = app.printResult(true, struct {
			Command string `json:"cmd"`
			Error   string `json:"error"`
			Message string `json:"message"`
			Next    string `json:"next"`
			OK      bool   `json:"ok"`
		}{"mcp install", "usage", "run MCP install on the laptop (after frostline login)", "frostline login INVITE", false}, "")
		return 2, true
	case len(words) > 0 && words[0] == "--connect":
		_, _ = fmt.Fprintln(app.stdout, mcpInstallLine(app.getenv))
		return 0, true
	case len(words) > 0 && words[0] == "call":
		return app.mcpCall(ctx, words[1:], device), true
	}
	options, problem := parseMCP(words)
	if problem != "" {
		_, _ = fmt.Fprintf(app.stderr, "usage: frostline mcp [-h] [--device DEVICE] [--list-tools] [--client-files]\nfrostline mcp: error: %s\n", problem)
		return 2, true
	}
	surface, err := codemode.Load(codemode.KitCapabilities(kit))
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	if options.listTools {
		_, _ = fmt.Fprintln(app.stdout, listToolsReport(surface, kitRelease(kit)))
		return 0, true
	}
	return app.serveMCP(ctx, surface, options, device, kit), true
}

func mcpInstallLine(getenv func(string) string) string {
	user := "you"
	for _, key := range []string{"FROSTLINE_CALLER", "SUDO_USER", "USER"} {
		if value := getenv(key); value != "" {
			user = value
			break
		}
	}
	if user == "frostline" || !regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9-]*$`).MatchString(user) {
		user = "you"
	}
	return "frostline mcp install --client claude --device " + user
}

func listToolsReport(surface *codemode.Surface, version string) string {
	report := codemode.NewObject()
	report.SetBool("ok", true)
	report.SetString("cmd", "mcp --list-tools")
	sizes := codemode.NewObject()
	total := 0
	names := surface.MCPToolNames()
	for _, name := range names {
		size := len(surface.MCPToolJSON(name, codemode.JSONStyle{Compact: true}))
		sizes.SetInt(name, int64(size))
		total += size
	}
	digest := sha256.Sum256([]byte(surface.MCPToolsJSON(codemode.JSONStyle{Compact: true, ASCII: true, SortKeys: true})))
	report.SetInt("count", int64(len(names)))
	report.SetInt("bytes", int64(total))
	report.SetInt("instructions_bytes", int64(len(mcp.Instructions)))
	report.SetString("schema_sha256", hex.EncodeToString(digest[:]))
	report.SetString("server", version)
	report.SetRecord("tools", sizes)
	return report.JSON(codemode.JSONStyle{Compact: true})
}

// selfInvoker runs the front itself as the caller for one execute or artifact read.
type selfInvoker struct {
	path    string
	env     []string
	timeout time.Duration // zero: mcpInvokeTimeout
}

func (i selfInvoker) Invoke(ctx context.Context, argv []string, stdin []byte) ([]byte, int, error) {
	timeout := i.timeout
	if timeout <= 0 {
		timeout = mcpInvokeTimeout
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	command := exec.CommandContext(ctx, i.path, argv...) // #nosec G204 -- the front runs itself with a checked argv
	command.Env = i.env
	boundChild(command)
	if stdin != nil {
		command.Stdin = bytes.NewReader(stdin)
	}
	var stdout limitedBuffer
	command.Stdout = &stdout
	err := command.Run()
	if ctx.Err() != nil {
		return nil, 0, mcp.ErrInvokeTimeout
	}
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		return stdout.Bytes(), exit.ExitCode(), nil
	}
	if err != nil {
		return nil, 0, fmt.Errorf("start frostline: %w", err)
	}
	return stdout.Bytes(), 0, nil
}

// boundChild makes a child honour its deadline: it gets its own process group, which is killed when the context
// ends, and Wait gives up on pipes a grandchild still holds open a second later (Python's subprocess timeout).
func boundChild(command *exec.Cmd) {
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	command.Cancel = func() error {
		if command.Process == nil {
			return nil
		}
		return syscall.Kill(-command.Process.Pid, syscall.SIGKILL)
	}
	command.WaitDelay = time.Second
}

// limitedBuffer keeps at most maxInvokeStdout bytes of a child's output.
type limitedBuffer struct{ bytes.Buffer }

func (b *limitedBuffer) Write(p []byte) (int, error) {
	room := maxInvokeStdout - b.Len()
	if room > 0 {
		_, _ = b.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}

func replaceEnvAll(env []string, values map[string]string) []string {
	kept := make([]string, 0, len(env)+len(values))
	for _, entry := range env {
		key, _, _ := strings.Cut(entry, "=")
		if _, replaced := values[key]; !replaced {
			kept = append(kept, entry)
		}
	}
	for key, value := range values {
		kept = append(kept, key+"="+value)
	}
	return kept
}

// pipeReport opens the descriptor serve named for the tool audit, closed to every child this front starts. Without one
// it drops the reports.
func pipeReport(name string) (report func(session.ToolReport), done func()) {
	fd, err := strconv.Atoi(name)
	if err != nil || fd < 3 {
		return nil, func() {}
	}
	syscall.CloseOnExec(fd)
	out := os.NewFile(uintptr(fd), "pipe-audit")
	return func(event session.ToolReport) {
		if line, err := json.Marshal(event); err == nil {
			_, _ = out.Write(append(line, '\n')) // a lost line must not stop the call; serve logs what it receives
		}
	}, func() { _ = out.Close() }
}

// serveMCP is mcp_staged: one connection is one agent session with its own device.
func (app *frontend) serveMCP(ctx context.Context, surface *codemode.Surface, options mcpOptions, device wire.DeviceID, kit string) int {
	var report func(session.ToolReport)
	if app.getenv(session.PipeEnv) != "" {
		// serve cuts a session with SIGTERM after closing its input: stop the running tool call, whose process group
		// would otherwise outlive this one. A client's own MCP server keeps the default and dies at once.
		var stop context.CancelFunc
		ctx, stop = signal.NotifyContext(ctx, syscall.SIGTERM)
		defer stop()
		var closeReport func()
		report, closeReport = pipeReport(app.getenv(session.PipeAuditEnv))
		defer closeReport() // before anything is started: the descriptor must reach no child
	}
	store, err := session.Open(app.getenv)
	if err != nil {
		_, _ = fmt.Fprintf(app.stderr, "frostline mcp: %s\n", err)
		return 2
	}
	start := session.StartOptions{Kind: session.KindMCP, Keep: options.keep, PID: os.Getpid()}
	if options.graceGiven && options.grace != "" {
		seconds, convErr := strconv.Atoi(strings.TrimSpace(options.grace))
		if convErr != nil {
			_, _ = fmt.Fprintf(app.stderr, "frostline mcp: invalid literal for int() with base 10: %s\n", pythonRepr(options.grace))
			return 2
		}
		start.Grace = &seconds
	}
	id := options.sessionID
	if id == "" {
		id = app.getenv(session.Env)
	}
	var record *session.Record
	if id != "" {
		record, err = store.Start(session.ID(id), start)
	} else {
		record, err = store.StartAnonymous(start)
	}
	if err != nil {
		_, _ = fmt.Fprintf(app.stderr, "frostline mcp: %s\n", err)
		return 2
	}
	if !record.Keep {
		if _, keeperErr := store.StartKeeper(ctx, record.ID, app.self()); keeperErr != nil {
			_, _ = fmt.Fprintf(app.stderr, "frostline mcp: no keeper for session %s (%s): its device stays up after a disconnect; frostline --device %s down stops it\n",
				record.ID, keeperErr, record.DeviceName())
		}
	}
	explicit := string(device)
	if explicit == "" {
		explicit = app.getenv("FROSTLINE_DEVICE")
	}
	currentDevice := func() string {
		if explicit != "" {
			return explicit
		}
		if again := store.Read(record.ID); again != nil {
			return again.DeviceName()
		}
		return session.DeviceOf(record.ID)
	}
	env := replaceEnvAll(os.Environ(), map[string]string{session.Env: string(record.ID), "FROSTLINE_MCP_CHILD": "1"})
	env = slices.DeleteFunc(env, func(entry string) bool { return strings.HasPrefix(entry, session.PipeAuditEnv+"=") })
	server := &mcp.Server{
		Report:  report,
		Surface: surface, Invoker: selfInvoker{path: app.self(), env: env}, Journal: mcp.NewJournal(app.getenv),
		Device: currentDevice, Version: kitRelease(kit), ClientFiles: options.clientFile,
		Instructions: mcp.Instructions + fmt.Sprintf("\nAgent session %s uses device %s. Reconnect with frostline mcp --session %s.",
			record.ID, currentDevice(), record.ID),
	}
	serveErr := server.Serve(ctx, app.stdin, app.stdout)
	_ = store.MarkLeft(record.ID, os.Getpid())
	if serveErr != nil {
		return writeFailure(app.stderr, serveErr)
	}
	return 0
}

// mcpCall is frostline_mcp_member.one_shot: one tools/call through the same stdio route as an agent client.
func (app *frontend) mcpCall(ctx context.Context, args []string, device wire.DeviceID) int {
	fail := func(kind, message string, code int) int {
		record := codemode.NewObject()
		record.SetBool("ok", false)
		record.SetString("error", kind)
		record.SetString("message", message)
		_, _ = fmt.Fprintln(app.stdout, record.JSON(codemode.JSONStyle{Compact: true}))
		return code
	}
	if (len(args) != 1 && len(args) != 2) || strings.HasPrefix(args[0], "-") {
		return fail("usage", "frostline mcp call TOOL ['{...}']", 2)
	}
	arguments := codemode.NewObject()
	if len(args) == 2 {
		parsed, err := codemode.ParseRecord([]byte(args[1]))
		if err != nil || !parsed.IsObject() {
			return fail("usage", "tool arguments must be a JSON object", 2)
		}
		arguments = parsed
	}
	request := codemode.NewObject()
	request.SetString("jsonrpc", "2.0")
	request.SetInt("id", 1)
	request.SetString("method", "tools/call")
	params := codemode.NewObject()
	params.SetString("name", args[0])
	params.SetRecord("arguments", arguments)
	request.SetRecord("params", params)
	ctx, cancel := context.WithTimeout(ctx, mcpOneShotTimeout)
	defer cancel()
	command := exec.CommandContext(ctx, app.self(), "mcp") // #nosec G204 -- the front starts its own MCP server
	boundChild(command)
	command.Stderr = app.stderr
	values := map[string]string{}
	if device != "" {
		values["FROSTLINE_DEVICE"] = string(device)
	}
	command.Env = replaceEnvAll(os.Environ(), values)
	command.Stdin = strings.NewReader(request.JSON(codemode.JSONStyle{Compact: true}) + "\n")
	var stdout bytes.Buffer
	command.Stdout = &stdout
	err := command.Run()
	if ctx.Err() != nil {
		return fail("timeout", "the MCP call did not return", 5)
	}
	var exit *exec.ExitError
	if err != nil && !errors.As(err, &exit) {
		return fail("mcp", "could not start the MCP server", 1)
	}
	for _, line := range strings.Split(stdout.String(), "\n") {
		answer, parseErr := codemode.ParseRecord([]byte(line))
		if parseErr != nil || !answer.IsObject() {
			continue
		}
		if answer.Get("id").JSON(codemode.JSONStyle{}) != "1" {
			continue
		}
		if result := answer.Get("result"); result.IsObject() {
			_, _ = fmt.Fprintln(app.stdout, result.JSON(codemode.JSONStyle{Compact: true}))
			if result.Truthy("isError") {
				return 1
			}
			return 0
		}
		if failure := answer.Get("error"); failure.IsObject() {
			message := "the MCP request failed"
			if failure.Has("message") {
				message = failure.Text("message")
			}
			return fail("mcp", message, 1)
		}
	}
	return fail("mcp", "the MCP server returned no tool result", 1)
}
