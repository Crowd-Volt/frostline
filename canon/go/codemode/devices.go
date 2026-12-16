package codemode

import (
	"bytes"
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"
)

var deviceName = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,15}$`)

// DeviceListCommand is the front's command that lists the caller's live devices, one JSON reply: from an agent session the
// core lists that session's own, and an ended device's name is no device any more.
func DeviceListCommand() []string { return []string{"--json", "device", "list"} }

// ListedDevices are the names in that command's reply (its last line); nil when the reply is not a list.
func ListedDevices(reply []byte) *[]string {
	lines := bytes.Split(bytes.TrimSpace(reply), []byte{'\n'})
	var listed struct {
		Devices []struct {
			Device   string `json:"device"`
			Internal bool   `json:"internal"`
		} `json:"devices"`
		OK bool `json:"ok"`
	}
	if json.Unmarshal(lines[len(lines)-1], &listed) != nil || !listed.OK {
		return nil
	}
	names := []string{}
	for _, row := range listed.Devices {
		if !row.Internal {
			names = append(names, row.Device)
		}
	}
	return &names
}

// PinnedDevices reads a delegated authority, the value serve puts in FROSTLINE_MCP_RUN_AUTH ("" is the member's own
// session). limited says the caller is no administrator; names are then the devices it is pinned to, which is all its
// `d.device.list()` shows, and nil without a pin or when the authority cannot be read.
func PinnedDevices(authority string) (names *[]string, limited bool) {
	if authority == "" {
		return nil, false
	}
	var held struct {
		Scopes  []string `json:"scopes"`
		Devices []string `json:"devices"`
	}
	if json.Unmarshal([]byte(authority), &held) != nil {
		return nil, true
	}
	if slices.Contains(held.Scopes, "admin") {
		return nil, false
	}
	if len(held.Devices) == 0 {
		return nil, true
	}
	return &held.Devices, true
}

// IsDeviceName says whether name can be a device's.
func IsDeviceName(name string) bool { return deviceName.MatchString(name) }

// DeviceNames are the names of the lists that can be a device's, each once, in order.
func DeviceNames(lists ...[]string) []string {
	var names []string
	for _, list := range lists {
		for _, name := range list {
			if IsDeviceName(name) && !slices.Contains(names, name) {
				names = append(names, name)
			}
		}
	}
	return names
}

// DeviceNameDeclaration declares DeviceName, the names d.on accepts: the union of devices, never when there is none, any
// string when they were not read (nil).
func DeviceNameDeclaration(devices *[]string) string {
	if devices == nil {
		return "type " + deviceNameType + " = string;"
	}
	quoted := []string{}
	for _, name := range DeviceNames(*devices) {
		quoted = append(quoted, `"`+name+`"`) // a device name has no character that needs escaping
	}
	if len(quoted) == 0 {
		return "type " + deviceNameType + " = never;"
	}
	return "type " + deviceNameType + " = " + strings.Join(quoted, " | ") + ";"
}

// WithDevices is the surface as a caller with these devices sees it: Types and search declare DeviceName as their union.
// nil leaves it any string.
func (s *Surface) WithDevices(devices *[]string) *Surface {
	live := *s
	live.devices = devices
	return &live
}

// SearchFor is Search as the caller sees it: when an item's declaration uses DeviceName, the caller's devices are listed
// and the item declares their union.
func (s *Surface) SearchFor(args []byte, devices func() *[]string) (SearchPage, error) {
	page, err := s.Search(args)
	if err != nil || !slices.ContainsFunc(page.Items, func(entry Entry) bool { return words(entry.Signature)[casefold(deviceNameType)] }) {
		return page, err
	}
	return s.WithDevices(devices()).Search(args)
}

// DeviceNameProblem is frostline_names.device_name_error(name, allow_auto=False): why name cannot be a device's, "" when it can.
func DeviceNameProblem(name string) string {
	switch name {
	case "":
		return ""
	case "auto":
		return "--device auto is for up; name the device"
	}
	for i, r := range name {
		if r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || (i > 0 && r == '-') {
			continue
		}
		return deviceRefusal(name)
	}
	if utf8.RuneCountInString(name) > 16 {
		return deviceRefusal(name)
	}
	return ""
}

func deviceRefusal(name string) string {
	return fmt.Sprintf("device must match [0-9A-Za-z][0-9A-Za-z-]{0,15}: at most 16 characters (got %d), starting with an ASCII letter or digit; the rest may also include hyphens", utf8.RuneCountInString(name))
}
