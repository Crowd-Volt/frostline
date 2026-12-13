package mcpinstall

import (
	"encoding/json"
	"os"
	"strconv"
	"strings"

	"frostline/cli/machine"
)

// Serve is what `frostline mcp` takes: the words of its entry (Install writes them) and the person's own.
type Serve struct {
	SessionID string
	Grace     string
	// BuildRoots are the folders besides the working folder the app tool may add builds from: the entry's own words, which
	// `mcp install --build-root` wrote (never a tool call's)
	BuildRoots  []string
	Keep        bool
	ClientFiles bool
	GraceGiven  bool
}

// ParseServe returns the options `frostline mcp` takes, or an argparse-style error.
func ParseServe(words []string) (Serve, string) {
	var o Serve
	var named, sessionGiven string
	for k := 0; k < len(words); k++ {
		word := words[k]
		flag, value, eq := strings.Cut(word, "=")
		switch {
		case flag == "--session" || flag == "--name" || flag == "--grace" || flag == "--build-root":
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
			case "--build-root":
				o.BuildRoots = append(o.BuildRoots, value)
			default:
				o.Grace, o.GraceGiven = value, true
			}
		case word == "--keep":
			o.Keep = true
		case word == "--client-files":
			o.ClientFiles = true
		default:
			return o, "unrecognized arguments: " + strings.Join(words[k:], " ")
		}
	}
	o.SessionID = sessionGiven
	if o.SessionID == "" {
		o.SessionID = named
	}
	return o, ""
}

// ParseLocal is ParseServe for `frostline mcp` on the box itself, which has no app tool (a build there is added with `frostline
// app add PATH`), so it refuses --build-root rather than take it and do nothing with it.
func ParseLocal(words []string) (Serve, string) {
	o, problem := ParseServe(words)
	if problem == "" && len(o.BuildRoots) > 0 {
		problem = "--build-root is for frostline mcp through a context, whose app tool adds builds from your machine; here run frostline app add PATH"
	}
	return o, problem
}

// Roots are the folders the app tool reads builds from: the folder the agent started the server in, and the entry's --build-root
// folders, each checked as Install checked it. One that is no fit root now is left out and named in the app tool's refusals.
func (o *Serve) Roots(getenv func(string) string) *machine.BuildRoots {
	workdir, _ := os.Getwd()
	return machine.NewBuildRoots(workdir, o.BuildRoots, machine.Home(getenv))
}

// RemoteArgs are the box's `mcp` arguments for a server through a context; session is the caller's own session, used when the
// words name none. The problem is an argparse-style error.
func (o *Serve) RemoteArgs(session string) ([]byte, string) {
	args := struct {
		Grace   *int   `json:"grace,omitempty"`
		Session string `json:"session,omitempty"`
		Keep    bool   `json:"keep,omitempty"`
	}{Session: o.SessionID, Keep: o.Keep}
	if args.Session == "" {
		args.Session = session
	}
	if o.GraceGiven {
		seconds, err := strconv.Atoi(strings.TrimSpace(o.Grace))
		if err != nil {
			return nil, "--grace takes seconds"
		}
		args.Grace = &seconds
	}
	encoded, err := json.Marshal(args)
	if err != nil {
		return nil, err.Error()
	}
	return encoded, ""
}
