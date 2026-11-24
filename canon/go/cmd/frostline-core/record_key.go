package main

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/schema"
)

var errRecordKey = errors.New("recording requires one deferred action and a canonical absolute output path")

type recordAction uint8

const (
	recordBackground recordAction = iota + 1
	recordStop
	recordStatus
)

// recordKey binds a deferred take to the authenticated UID and the front's
// caller-local path. The path is an opaque identifier on the service host.
func recordKey(uid uint32, args *schema.RecordArgs) (string, recordAction, error) {
	if args == nil || args.Out == nil {
		return "", 0, errRecordKey
	}
	path := *args.Out
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || path == "/" ||
		len(path) > 4095 || strings.ContainsRune(path, 0) {
		return "", 0, errRecordKey
	}
	var action recordAction
	for _, choice := range []struct {
		enabled *bool
		action  recordAction
	}{
		{args.Background, recordBackground},
		{args.Stop, recordStop},
		{args.Status, recordStatus},
	} {
		if choice.enabled == nil || !*choice.enabled {
			continue
		}
		if action != 0 {
			return "", 0, errRecordKey
		}
		action = choice.action
	}
	if action == 0 {
		return "", 0, errRecordKey
	}
	digest := sha256.Sum256([]byte(strconv.FormatUint(uint64(uid), 10) + "\x00" + path))
	return "take-" + strconv.FormatUint(uint64(uid), 10) + "-" + hex.EncodeToString(digest[:]), action, nil
}
