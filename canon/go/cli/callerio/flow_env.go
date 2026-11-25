package callerio

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"regexp"
	"strings"
	"syscall"
	"unicode/utf8"

	"frostline/schema"
)

const maxFlowEnvSource = 1 << 20

var (
	errFlowEnvAssignment = errors.New("-e takes KEY=VALUE")
	errFlowEnvValue      = errors.New("-e values cannot contain NUL or line breaks")
	errFlowEnvSource     = errors.New("flow env file input exceeds 1 MiB")
	errFlowEnvPrivate    = errors.New("env file must be yours and readable only by you")
	errFlowEnvEncoding   = errors.New("env file must be UTF-8")
	flowEnvName          = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)
	flowEnvLines         = strings.NewReplacer("\r\n", "\n", "\r", "\n", "\v", "\n", "\f", "\n",
		"\x1c", "\n", "\x1d", "\n", "\x1e", "\n", "\u0085", "\n", "\u2028", "\n", "\u2029", "\n")
)

// FlowEnv reads private env files, then applies explicit overrides in order.
// The caller sends the resulting values only in the typed flow environment.
func FlowEnv(ctx context.Context, args schema.RawArgs, home string, stdin io.Reader) (map[string]string, error) {
	var paths, overrides []string
	if raw := args["env_file"]; len(raw) != 0 {
		if err := json.Unmarshal(raw, &paths); err != nil {
			return nil, fmt.Errorf("decode flow env-file arguments: %w", err)
		}
	}
	if raw := args["env"]; len(raw) != 0 {
		if err := json.Unmarshal(raw, &overrides); err != nil {
			return nil, fmt.Errorf("decode flow env arguments: %w", err)
		}
	}
	values := make(map[string]string)
	remaining := int64(maxFlowEnvSource)
	for _, path := range paths {
		if err := readFlowEnv(ctx, path, home, stdin, &remaining, values); err != nil {
			return nil, err
		}
	}
	for _, assignment := range overrides {
		key, value, found := strings.Cut(assignment, "=")
		if !found || !flowEnvName.MatchString(key) {
			return nil, errFlowEnvAssignment
		}
		if strings.ContainsAny(value, "\x00\n\r\v\f\x1c\x1d\x1e\u0085\u2028\u2029") {
			return nil, errFlowEnvValue
		}
		values[key] = value
	}
	delete(args, "env_file")
	delete(args, "env")
	return values, nil
}

func privateSecretFile(ctx context.Context, path, home string, permissionErr error) (*os.File, error) {
	absolute, _, err := absoluteValue(schema.EnvFile, "", path, home)
	if err != nil {
		return nil, fmt.Errorf("resolve private input: %w", err)
	}
	resolved, err := canonical(absolute)
	if err != nil {
		return nil, err
	}
	file, err := OpenFile(ctx, resolved)
	if err != nil {
		return nil, err
	}
	info, err := file.Stat()
	if err != nil {
		_ = file.Close()
		return nil, fmt.Errorf("stat private input: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(stat.Uid) != os.Getuid() || info.Mode().Perm()&0o077 != 0 {
		_ = file.Close()
		return nil, fmt.Errorf("%w: %q", permissionErr, path)
	}
	return file, nil
}

func readFlowEnv(ctx context.Context, path, home string, stdin io.Reader, remaining *int64, values map[string]string) error {
	source := stdin
	if path != "-" {
		file, err := privateSecretFile(ctx, path, home, errFlowEnvPrivate)
		if err != nil {
			return err
		}
		defer func() { _ = file.Close() }()
		source = file
	}
	if source == nil {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(contextReader{ctx: ctx, reader: source}, *remaining+1))
	if err != nil {
		return fmt.Errorf("read flow env file: %w", err)
	}
	if int64(len(data)) > *remaining {
		return errFlowEnvSource
	}
	*remaining -= int64(len(data))
	if !utf8.Valid(data) {
		return errFlowEnvEncoding
	}
	return parseFlowEnv(string(data), values)
}

func parseFlowEnv(text string, values map[string]string) error {
	for index, line := range strings.Split(flowEnvLines.Replace(text), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		key, value, found := strings.Cut(line, "=")
		key = strings.TrimSpace(key)
		if !found || !flowEnvName.MatchString(key) {
			return fmt.Errorf("env file line %d is not KEY=VALUE", index+1)
		}
		value = strings.TrimSpace(value)
		if len(value) >= 2 && value[0] == value[len(value)-1] && (value[0] == '\'' || value[0] == '"') {
			value = value[1 : len(value)-1]
		}
		if strings.ContainsRune(value, 0) {
			return fmt.Errorf("env file line %d contains NUL", index+1)
		}
		values[key] = value
	}
	return nil
}
