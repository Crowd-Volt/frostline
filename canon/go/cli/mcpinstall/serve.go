package mcpinstall

import (
	"encoding/json"
	"os"
	"strconv"
	"strings"

	"frostline/codemode"
)

// Serve is what `frostline mcp` takes: the words of its entry (Install writes them) and the person's own.
type Serve struct {
	SessionID string
	Grace     string
	// Folders are the folders besides the working folder the agent's tools read from (execute's check files, the app tool's
	// builds): the entry's own words, which `mcp install --folder` wrote (never a tool call's)
	Folders     []string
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
		case flag == "--session" || flag == "--name" || flag == "--grace" || flag == codemode.FolderFlag:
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
			case codemode.FolderFlag:
				o.Folders = append(o.Folders, value)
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

// Open is the folders the agent's tools read from: the folder the agent started the server in, and the entry's --folder
// folders, each checked as Install checked it. One that is none now is left out and named in the tools' refusals.
func (o *Serve) Open(getenv func(string) string) *codemode.Folders {
	workdir, _ := os.Getwd()
	return codemode.NewFolders(workdir, o.Folders, codemode.Home(getenv))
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
