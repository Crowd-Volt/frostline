package rn

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"unicode"
)

const (
	// ConfigName is the optional project defaults file. Frostline reads it and never writes it.
	ConfigName     = ".frostline.yaml"
	configMaxBytes = 4096
	// MaxBackends is how many backend ports `rn up` forwards besides Metro: a box member holds at most eight forwards.
	MaxBackends = 7
)

var (
	errConfig    = errors.New("rn config")
	configAppRx  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$`)
	configKeyRx  = regexp.MustCompile(`^([A-Za-z_]+):(?: +(.*))?$`)
	configItemRx = regexp.MustCompile(`^ *- +(.+)$`)
	configPortRx = regexp.MustCompile(`^[1-9][0-9]{0,4}$`)
	flagPortRx   = regexp.MustCompile(`^[0-9]{1,5}$`)
)

// Config is what .frostline.yaml may set. A nil Forward means the file did not say.
type Config struct {
	App     string
	Ready   string
	Forward []int
	Metro   int
	Has     struct{ Forward, Metro, App, Ready bool }
}

func configError(where, format string, args ...any) error {
	return fmt.Errorf("%w: %s%s", errConfig, where, fmt.Sprintf(format, args...))
}

func configScalar(text, where string) (string, error) {
	if text != "" && (text[0] == '"' || text[0] == '\'') {
		if len(text) < 2 || text[len(text)-1] != text[0] || strings.ContainsRune(text[1:len(text)-1], rune(text[0])) || strings.Contains(text[1:len(text)-1], `\`) {
			return "", configError(where, "a quoted value is one pair of quotes with no escapes")
		}
		text = text[1 : len(text)-1]
	} else if text != "" && (strings.ContainsRune("&*!|>{}[]%@`#,?", rune(text[0])) || strings.HasPrefix(text, "- ") || strings.Contains(text, ": ") || strings.HasSuffix(text, ":")) {
		return "", configError(where, "use a plain value, or quote it")
	}
	if strings.Contains(text, "://") {
		return "", configError(where, "URLs are not allowed here")
	}
	if text == "" || strings.IndexFunc(text, func(r rune) bool { return !unicode.IsPrint(r) }) >= 0 {
		return "", configError(where, "the value is empty or not printable")
	}
	return text, nil
}

func configPort(text, where string) (int, error) {
	n, _ := strconv.Atoi(text)
	if !configPortRx.MatchString(text) || n < 1024 || n > 65535 {
		return 0, configError(where, "a port is a whole number from 1024 to 65535")
	}
	return n, nil
}

// configLine is the line without its comment: a # at the start or after a space, outside quotes.
func configLine(line string) string {
	var quote byte
	for i := 0; i < len(line); i++ {
		char := line[i]
		switch {
		case quote != 0:
			if char == quote {
				quote = 0
			}
		case (char == '"' || char == '\'') && (i == 0 || strings.IndexByte(" [,", line[i-1]) >= 0):
			quote = char
		case char == '#' && (i == 0 || line[i-1] == ' '):
			return strings.TrimRight(line[:i], " \t\r")
		}
	}
	return strings.TrimRight(line, " \t\r")
}

// ParseConfig reads the strict YAML subset of .frostline.yaml: no YAML library, no anchors, tags, escapes or nesting.
func ParseConfig(text string) (Config, error) {
	var out Config
	block := false
	for number, raw := range strings.Split(text, "\n") {
		where := fmt.Sprintf("%s line %d: ", ConfigName, number+1)
		if strings.Contains(raw, "\t") {
			return out, configError(where, "use spaces, not tabs")
		}
		line := configLine(strings.TrimSuffix(raw, "\r"))
		if line == "" || (line == "---" && !out.anyKey()) {
			continue
		}
		if item := configItemRx.FindStringSubmatch(line); item != nil {
			if !block {
				return out, configError(where, "a list item belongs under forward:")
			}
			port, err := configPort(item[1], where)
			if err != nil {
				return out, err
			}
			out.Forward = append(out.Forward, port)
			continue
		}
		entry := configKeyRx.FindStringSubmatch(line)
		if entry == nil {
			return out, configError(where, `expected "key: value" without indentation`)
		}
		key, value := entry[1], strings.TrimSpace(entry[2])
		block = false
		if err := out.set(key, value, where, &block); err != nil {
			return out, err
		}
	}
	return out, nil
}

func (c *Config) anyKey() bool { return c.Has.Forward || c.Has.Metro || c.Has.App || c.Has.Ready }

func (c *Config) set(key, value, where string, block *bool) error {
	var seen *bool
	switch key {
	case "forward":
		seen = &c.Has.Forward
	case "metro":
		seen = &c.Has.Metro
	case "app":
		seen = &c.Has.App
	case "ready_label":
		seen = &c.Has.Ready
	default:
		return configError(where, "unknown key %.40s (allowed: app, metro, forward, ready_label)", key)
	}
	if *seen {
		return configError(where, "%s appears twice", key)
	}
	*seen = true
	switch key {
	case "forward":
		c.Forward = []int{}
		switch {
		case value == "":
			*block = true
		case strings.HasPrefix(value, "[") && strings.HasSuffix(value, "]"):
			inner := strings.TrimSpace(value[1 : len(value)-1])
			for _, part := range splitNonEmpty(inner) {
				port, err := configPort(strings.TrimSpace(part), where)
				if err != nil {
					return err
				}
				c.Forward = append(c.Forward, port)
			}
		default:
			return configError(where, "forward is a list of ports, like [3000, 4000]")
		}
	case "metro":
		port, err := configPort(value, where)
		if err != nil {
			return err
		}
		c.Metro = port
	default:
		text, err := configScalar(value, where)
		if err != nil {
			return err
		}
		if key == "app" {
			if !configAppRx.MatchString(text) {
				return configError(where, "app is the name of an added app (letters, digits, . _ - and spaces)")
			}
			c.App = text
			return nil
		}
		if len(text) > 200 || strings.HasPrefix(text, "-") {
			return configError(where, "ready_label is a screen label of at most 200 characters that does not start with -")
		}
		c.Ready = text
	}
	return nil
}

func splitNonEmpty(text string) []string {
	if text == "" {
		return nil
	}
	return strings.Split(text, ",")
}

// ReadConfig reads .frostline.yaml from the project root: the nearest folder from start up with a package.json or .git,
// else start itself. It returns the file's path ("" when there is none).
func ReadConfig(start string) (Config, string, error) {
	root := start
	for dir := start; ; dir = filepath.Dir(dir) {
		if exists(filepath.Join(dir, "package.json")) || exists(filepath.Join(dir, ".git")) {
			root = dir
			break
		}
		if filepath.Dir(dir) == dir {
			break
		}
	}
	path := filepath.Join(root, ConfigName)
	data, err := readConfigFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return Config{}, "", nil
	}
	if err != nil {
		return Config{}, path, err
	}
	cfg, err := ParseConfig(data)
	return cfg, path, err
}

func exists(path string) bool {
	_, err := os.Lstat(path)
	return err == nil
}

// readConfigFile opens the file as a plain, caller-owned file that other accounts cannot write (never a link).
func readConfigFile(path string) (string, error) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- the project's own defaults file, checked below
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return "", err //nolint:wrapcheck // the caller tests for absence
		}
		return "", fmt.Errorf("cannot read %s (it must be a plain file, not a link): %w", path, err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return "", fmt.Errorf("rn: %w", err)
	}
	if !info.Mode().IsRegular() || info.Mode().Perm()&0o002 != 0 || !ownedByCaller(info) {
		return "", fmt.Errorf("%w: %s must be a plain file of yours that other accounts cannot write", errConfig, path)
	}
	data, err := io.ReadAll(io.LimitReader(file, configMaxBytes+1))
	if err != nil {
		return "", fmt.Errorf("rn: %w", err)
	}
	if len(data) > configMaxBytes {
		return "", fmt.Errorf("%w: %s is larger than %d bytes", errConfig, path, configMaxBytes)
	}
	if !isUTF8(data) {
		return "", fmt.Errorf("%w: %s is not UTF-8 text", errConfig, path)
	}
	return string(data), nil
}

// ForwardPorts reads --forward 3000 --forward 4000, or --forward 3000,4000.
func ForwardPorts(values []string) ([]int, error) {
	ports := []int{}
	for _, value := range values {
		for _, text := range strings.Split(value, ",") {
			n, _ := strconv.Atoi(text)
			if !flagPortRx.MatchString(text) || n < 1 || n > 65535 {
				return nil, fmt.Errorf("%w: --forward takes ports from 1 to 65535, like --forward 3000 or --forward 3000,4000", errConfig)
			}
			ports = append(ports, n)
		}
	}
	return ports, nil
}
