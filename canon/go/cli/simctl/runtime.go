package simctl

import (
	"bytes"
	"context"
	"io"
	"slices"
	"strings"
)

const runtimeHelp = "\n\tmatch list -j [--sdk-version <version>]\n\t\tThe iOS that runs what each SDK builds\n"

// runtime answers `simctl runtime match list -j`, which fastlane asks before it takes a simulator by its name, and the help that it looks at first. Each iOS here is that of its
// own SDK. What an SDK of another version builds, the one of --sdk-version (the build tools name theirs), runs on the iOS that Frostline takes by itself.
func (s *simctl) runtime(ctx context.Context, args []string) int {
	if len(args) == 0 {
		return s.usage("runtime", "Missing or wrong arguments")
	}
	if slices.Contains([]string{"-h", "--help", "help"}, args[0]) {
		_, _ = io.WriteString(s.Stderr, words()["runtime"]+runtimeHelp)
		return 0
	}
	if len(args) < 2 || args[0] != "match" || args[1] != "list" {
		return s.fail(exitRefused, "simctl runtime "+args[0]+" is not done here: frostline setup --list names each iOS, and frostline help setup says how to add one")
	}
	asJSON, sdk := false, ""
	for rest := args[2:]; len(rest) > 0; rest = rest[1:] {
		switch {
		case rest[0] == "-j" || rest[0] == "--json":
			asJSON = true
		case rest[0] == "--sdk-version" && len(rest) > 1 && isVersion(rest[1]):
			sdk, rest = rest[1], rest[1:]
		default:
			return s.usage("runtime", "Unrecognized option: "+rest[0])
		}
	}
	if !asJSON {
		return s.fail(exitRefused, "simctl runtime match list is answered as JSON alone here: add -j")
	}
	kinds, runtimes, code := s.sets(ctx)
	if kinds == nil || len(runtimes) == 0 {
		return code
	}
	out := map[string]any{}
	add := func(version, build string) {
		out["iphoneos"+version] = map[string]any{"chosenRuntimeBuild": build, "defaultBuild": build, "platform": "com.apple.platform.iphoneos", "sdkVersion": version}
	}
	if sdk != "" {
		add(sdk, runtimes[0].build)
	}
	for _, r := range runtimes {
		add(r.version, r.build)
	}
	var b bytes.Buffer
	appleJSON(&b, out, 0)
	b.WriteByte('\n')
	_, _ = io.Copy(s.Stdout, &b)
	return 0
}

// isVersion is whether TEXT is a version such as 27.3, and nothing that could be another key.
func isVersion(text string) bool {
	return text != "" && strings.Trim(text, "0123456789.") == "" && text[0] != '.'
}
