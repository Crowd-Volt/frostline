package lforward

import (
	"errors"
	"fmt"
	"net/netip"
	"regexp"
	"strconv"
	"strings"
)

// ErrUsage reports arguments that are not a forward.
var ErrUsage = errors.New("lforward: usage")

var (
	targetRE = regexp.MustCompile(`^(\[[0-9A-Fa-f:]+\]|[A-Za-z0-9][A-Za-z0-9.-]{0,252}):([0-9]{1,5})$`)
	nameRE   = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$`)
	dottedRE = regexp.MustCompile(`^[0-9.]+$`)
)

// ParseTarget checks HOST:PORT (one host, one port: no wildcards, no ranges) and lower-cases the host.
func ParseTarget(text string) (string, error) {
	m := targetRE.FindStringSubmatch(text)
	if m == nil {
		return "", fmt.Errorf("%w: a target is HOST:PORT (one host, one port; no wildcards): got %q", ErrUsage, clip(text, 80))
	}
	port, _ := strconv.Atoi(m[2])
	if port < 1 || port > 65535 {
		return "", fmt.Errorf("%w: a target is HOST:PORT (one host, one port; no wildcards): got %q", ErrUsage, clip(text, 80))
	}
	return strings.ToLower(m[1]) + ":" + strconv.Itoa(port), nil
}

// SplitTarget is the host (without brackets) and port of a checked target.
func SplitTarget(target string) (string, int) {
	i := strings.LastIndex(target, ":")
	port, _ := strconv.Atoi(target[i+1:])
	return strings.Trim(target[:i], "[]"), port
}

// Spec is one forward: the device reaches [NAME:]PORT, this machine carries each connection to To.
type Spec struct {
	ID   string `json:"id"`
	Name string `json:"name,omitempty"`
	To   string `json:"to"`
	Port int    `json:"port"`
	// Localhost also makes the device's own localhost:PORT reach the forward (the box attaches it to the device's running app).
	Localhost bool `json:"localhost,omitempty"`
}

// ParseSpec reads `[NAME:]PORT [--as NAME] [--to HOST:PORT] [--localhost]` (the words after `forward` or `forward add`).
func ParseSpec(args []string) (Spec, error) {
	var to, alias string
	var rest []string
	localhost := false
	for i := 0; i < len(args); i++ {
		switch args[i] {
		case "--to", "--as":
			if i+1 >= len(args) {
				return Spec{}, fmt.Errorf("%w: %s takes a value", ErrUsage, args[i])
			}
			if args[i] == "--to" {
				to = args[i+1]
			} else {
				alias = args[i+1]
			}
			i++
		case "--localhost":
			localhost = true
		default:
			rest = append(rest, args[i])
		}
	}
	if len(rest) != 1 {
		return Spec{}, fmt.Errorf("%w: frostline net forward [NAME:]PORT [--as NAME] [--to HOST:PORT] [--localhost]   (frostline net forward --help)", ErrUsage)
	}
	name, port, _ := splitLast(rest[0])
	if alias != "" {
		if to == "" && isPort(port) {
			if name == "" {
				name = "localhost"
			}
			to = name + ":" + port
		}
		name = alias
	}
	if name != "" && (dottedRE.MatchString(name) || strings.EqualFold(name, "localhost") || !strings.Contains(name, ".")) {
		return Spec{}, fmt.Errorf("%w: a forward name is a host name with a dot (api.example.test), not %q: the device already has its own localhost", ErrUsage, clip(name, 80))
	}
	if !isPort(port) || (name != "" && !nameRE.MatchString(name)) {
		return Spec{}, fmt.Errorf("%w: the device side is PORT or NAME:PORT: got %q", ErrUsage, clip(rest[0], 80))
	}
	number, _ := strconv.Atoi(port)
	if to == "" {
		host := name
		if host == "" {
			host = "localhost"
		}
		to = host + ":" + port
	}
	checked, err := ParseTarget(to)
	if err != nil {
		return Spec{}, err
	}
	return Spec{ID: port, Port: number, Name: strings.ToLower(name), To: checked, Localhost: localhost}, nil
}

func splitLast(text string) (head, tail string, found bool) {
	i := strings.LastIndex(text, ":")
	if i < 0 {
		return "", text, false
	}
	return text[:i], text[i+1:], true
}

func isPort(text string) bool {
	n, err := strconv.Atoi(text)
	return err == nil && n >= 1 && n <= 65535 && strconv.Itoa(n) == text
}

func clip(text string, limit int) string {
	if len(text) > limit {
		return text[:limit]
	}
	return text
}

// Loopback reports a checked target whose host is on this machine's loopback: localhost, an address of 127.0.0.0/8, or ::1.
func Loopback(target string) bool {
	host, _ := SplitTarget(target)
	if strings.EqualFold(host, "localhost") {
		return true
	}
	addr, err := netip.ParseAddr(host)
	return err == nil && addr.IsLoopback()
}
