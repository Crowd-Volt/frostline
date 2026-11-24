package wire

import (
	"encoding/json"
	"fmt"
	"io/fs"
	"strings"
)

// RWDirDeleted lists paths removed from a writable directory slot.
type RWDirDeleted struct {
	Name  SlotName `json:"name"`
	Paths []string `json:"paths"`
}

// DecodeEvent decodes the change notification for a writable directory slot.
func DecodeEvent(frame Event) (RWDirDeleted, error) {
	if frame.Kind != EventRWDirDeleted {
		return RWDirDeleted{}, refuse("unexpected directory change event kind")
	}
	if err := Validate(frame.Data); err != nil {
		return RWDirDeleted{}, err
	}
	form := shape{req: map[string]member{"name": m(kString), "paths": m(kAny)}}
	if err := form.match(frame.Data); err != nil {
		return RWDirDeleted{}, err
	}
	var deleted RWDirDeleted
	if err := json.Unmarshal(frame.Data, &deleted); err != nil {
		return RWDirDeleted{}, fmt.Errorf("directory change payload: %w", err)
	}
	if !reName.MatchString(string(deleted.Name)) {
		return RWDirDeleted{}, refuse("invalid directory change slot")
	}
	for _, path := range deleted.Paths {
		if path == "." || !fs.ValidPath(path) || strings.ContainsAny(path, "\\\x00") {
			return RWDirDeleted{}, refuse("invalid directory deletion path")
		}
	}
	return deleted, nil
}
