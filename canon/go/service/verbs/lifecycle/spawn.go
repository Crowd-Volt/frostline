package lifecycleverbs

import (
	"archive/tar"
	"context"
	"io"
	"os"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// maxSpawnSeconds bounds --timeout: a tool holds one of the device's slots while it runs.
const maxSpawnSeconds = 7200

// Spawn serves `device spawn PROGRAM [ARGS]`: one simulator command-line tool run to completion on an up device, inside the
// device's launch tree. It stands on the parts of `test`: each --same-path folder reaches the device as the core's private copy,
// what the tool printed and its exit status are the answer, and with --same-path-rw the files it added or changed there go back
// below --evidence-dir.
type Spawn struct{ *Test }

// Native is the verb for the core's registry. Calls run beside each other: the runtime holds the device's tool slots.
func (h Spawn) Native() service.Native {
	return service.Native{Name: "device spawn", Handle: h.Handle, Repeat: service.Converges, Concurrent: true}
}

// Handle answers one call.
func (h Spawn) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DeviceSpawnArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "device spawn takes PROGRAM and its arguments")
	}
	writes := isSet(args.SamePathRw)
	switch {
	case writes && (len(args.SamePath) == 0 || deref(args.EvidenceDir) == ""):
		return h.refused(c, started, cliFail("usage", "--same-path-rw needs a --same-path folder, and --evidence-dir for what comes back", nil)), nil
	case !isSet(args.Check) && deref(args.Program) == "":
		return h.refused(c, started, cliFail("usage", "name the PROGRAM to run", nil)), nil
	case args.Timeout != nil && !(*args.Timeout >= 1 && *args.Timeout <= maxSpawnSeconds):
		return h.refused(c, started, cliFail("usage", "--timeout is in seconds, 1 to "+strconv.Itoa(maxSpawnSeconds), nil)), nil
	}
	tgt := launchTarget(c)
	tree, err := h.Runner.Tree(ctx, tgt, &ports.TestIn{})
	if err != nil {
		return h.refused(c, started, failureOf(err)), nil
	}
	if tree.Prefix.IsZero() { // no device to run on: what the runner said, and its exit status
		if _, sayErr := io.WriteString(c.Stderr, tree.Said); sayErr != nil {
			return h.refused(c, started, lostOutput(sayErr)), nil
		}
		return service.Reply{Code: tree.Exit, Started: true, Own: true}, nil
	}
	st, err := h.newStage(ports.ScratchTest, tree.Prefix)
	if err != nil {
		return service.Reply{}, stageFailure(err, "could not stage the folders")
	}
	defer st.remove()
	said := st.root // beside the evidence, not in it: what goes back to the caller holds the written files alone
	same, failed := h.extractFolders(ctx, c, st, args.SamePath)
	if failed != nil {
		return h.refused(c, started, failed), nil
	}
	if writes {
		if failed := h.stamp(st, same); failed != nil {
			return h.refused(c, started, failed), nil
		}
	}
	res, err := h.Runner.Spawn(ctx, tgt, &ports.TestIn{Argv: spawnWords(args, said, same)})
	if err != nil {
		return h.refused(c, started, failureOf(err)), nil
	}
	if err := st.say(said, "headless.stdout", c.Stdout); err != nil {
		return h.refused(c, started, lostOutput(err)), nil
	}
	if err := st.say(said, "headless.stderr", c.Stderr); err != nil {
		return h.refused(c, started, lostOutput(err)), nil
	}
	code, ok := plain(res)["exit"].(float64)
	if !ok {
		return h.refused(c, started, cliFail("internal", "the headless runner answered no exit status", map[string]any{"next": "frostline report --out /tmp   (a bundle to attach)"})), nil
	}
	if writes {
		if failed := h.giveBack(ctx, c, st); failed != nil {
			return h.refused(c, started, failed), nil
		}
	}
	return service.Reply{Code: int(code), Started: true, Own: true}, nil
}

func (h Spawn) refused(c *service.Request, started time.Time, f *service.Failure) service.Reply {
	return h.refuseLaunch(c, "device spawn", started, f)
}

// extractFolders expands the call's archives, one for each --same-path in the order the caller named them, into the folder the
// device reads. It answers each as COPY=GUEST.
func (h Spawn) extractFolders(ctx context.Context, c *service.Request, s *stage, samePaths []string) ([]string, *service.Failure) {
	if len(samePaths) == 0 {
		return nil, nil
	}
	if c.InputFile == nil || len(c.Inputs) != len(samePaths)-1 {
		return nil, stageRefusal("could not stage the directories --same-path names")
	}
	admit, failed := h.reserveInputs(ctx, c, s)
	if failed != nil {
		return nil, failed
	}
	s.shown = map[string]string{}
	return h.extractSame(ctx, s, append([]*os.File{c.InputFile}, inputFiles(c)...), samePaths, admit)
}

// giveBack hands the caller the files the tool added or changed in the writable folders: DIR/same-path/N/ below --evidence-dir.
func (h Spawn) giveBack(ctx context.Context, c *service.Request, s *stage) *service.Failure {
	if c.Artifact == nil {
		return stageRefusal("what the tool wrote cannot be handed back on this call")
	}
	if err := sendTree(ctx, c, "evidence_dir", s.evidence, func(w *tar.Writer) error { return s.addWritten(ctx, w) }); err != nil {
		return cliFail("internal", "what the tool wrote could not be handed back: "+service.Cause("device spawn", err, "the transfer failed"),
			map[string]any{"next": service.InCoreLog + "; frostline report --out /tmp   (a bundle to attach)"})
	}
	if len(s.skipped) > 0 {
		return cliFail("internal", "some of what the tool wrote was not handed back: "+strings.Join(s.skipped, "; "), nil)
	}
	return nil
}

// spawnWords is the runtime step's command line: the core's own words first, then `--` and the tool's, which nothing reads.
func spawnWords(args *schema.DeviceSpawnArgs, said string, same []string) []string {
	argv := []string{"--said-dir=" + said}
	if isSet(args.Check) {
		return append(argv, "--check")
	}
	if args.Timeout != nil {
		argv = append(argv, "--timeout="+strconv.FormatFloat(*args.Timeout, 'f', -1, 64))
	}
	for _, v := range args.Env {
		argv = append(argv, "--env="+v)
	}
	for _, m := range same {
		argv = append(argv, "--same-path="+m)
	}
	if isSet(args.SamePathRw) {
		argv = append(argv, "--same-path-rw")
	}
	return append(append(argv, "--", deref(args.Program)), args.Args...)
}
