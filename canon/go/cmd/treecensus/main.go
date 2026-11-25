// Command treecensus runs the guest accessibility-tree validator over recorded trees and counts what it skips.
//
//	treecensus DIR...
//
// Every *.json file under the directories is one wire reply ({"status":"ok","nodes":[...]}). The report is JSON on
// stdout: files read, files the validator refused, nodes seen, nodes dropped or normalized by reason, and the
// structural oddities the validator keeps as they are (duplicate IDs, a parent that is missing or listed after its
// child, a parent cycle). It reads recorded files from the local machine only; nothing here talks to a device.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"frostline/adapters/guest"
	"frostline/domain/observe"
)

type report struct {
	Dropped        map[string]int `json:"dropped_by_reason"`
	Normalized     map[string]int `json:"normalized_by_reason"`
	Kept           map[string]int `json:"kept_as_sent_nodes"`
	KeptFiles      map[string]int `json:"kept_as_sent_files"`
	RefusedFiles   []string       `json:"refused_files,omitempty"`
	SkipFiles      []string       `json:"skip_files,omitempty"`
	Files          int            `json:"files"`
	Refused        int            `json:"refused"`
	Nodes          int            `json:"nodes"`
	NodesKept      int            `json:"nodes_kept"`
	FilesWithSkips int            `json:"files_with_any_skip"`
	RowsFailed     int            `json:"ref_rows_failed"`
}

type nodeShape struct {
	ID     *int64 `json:"i"`
	Parent *int64 `json:"p"`
}

// oddities counts, per tree, the structural shapes the validator keeps unchanged.
func oddities(raw []byte) map[string]int {
	var wire struct {
		Nodes []json.RawMessage `json:"nodes"`
	}
	out := map[string]int{}
	if json.Unmarshal(raw, &wire) != nil {
		return out
	}
	position := map[int64]int{}
	shapes := make([]nodeShape, len(wire.Nodes))
	for i, item := range wire.Nodes {
		_ = json.Unmarshal(item, &shapes[i])
		if shapes[i].ID == nil {
			continue
		}
		if _, dup := position[*shapes[i].ID]; dup {
			out["duplicate-id"]++
		}
		position[*shapes[i].ID] = i
	}
	for i, shape := range shapes {
		if shape.Parent == nil || *shape.Parent < 0 {
			continue
		}
		at, found := position[*shape.Parent]
		switch {
		case !found:
			out["parent-missing"]++
		case at > i:
			out["parent-after-child"]++
		}
		// A cycle: follow parents for at most as many steps as there are nodes.
		cursor, steps := shape.Parent, 0
		for cursor != nil && steps <= len(shapes) {
			next, known := position[*cursor]
			if !known {
				break
			}
			if next == i {
				out["parent-cycle"]++
				break
			}
			cursor = shapes[next].Parent
			steps++
		}
	}
	return out
}

func run(dirs []string) (*report, error) {
	rep := &report{Dropped: map[string]int{}, Normalized: map[string]int{}, Kept: map[string]int{}, KeptFiles: map[string]int{}}
	var paths []string
	for _, dir := range dirs {
		err := filepath.WalkDir(dir, func(path string, entry os.DirEntry, walkErr error) error {
			if walkErr == nil && !entry.IsDir() && strings.HasSuffix(path, ".json") && !strings.HasPrefix(entry.Name(), "_") {
				paths = append(paths, path)
			}
			return walkErr
		})
		if err != nil {
			return nil, fmt.Errorf("walk %s: %w", dir, err)
		}
	}
	slices.Sort(paths)
	for _, path := range paths {
		// #nosec G304 -- the local caller selects the directories of recorded trees.
		raw, err := os.ReadFile(path)
		if err != nil {
			return nil, fmt.Errorf("read %s: %w", path, err)
		}
		rep.Files++
		var count struct {
			Nodes []json.RawMessage `json:"nodes"`
		}
		_ = json.Unmarshal(raw, &count)
		rep.Nodes += len(count.Nodes)
		validated, validateErr := guest.ValidateTree(raw)
		tree, ok := validated.Value()
		if validateErr != nil || !ok {
			rep.Refused++
			rep.RefusedFiles = append(rep.RefusedFiles, filepath.Base(path)+": "+fmt.Sprint(validateErr))
			continue
		}
		skipped := tree.Skipped()
		dropped := 0
		for _, item := range skipped {
			if item.Dropped {
				rep.Dropped[item.Reason]++
				dropped++
			} else {
				rep.Normalized[item.Reason]++
			}
		}
		rep.NodesKept += len(count.Nodes) - dropped
		if len(skipped) != 0 {
			rep.FilesWithSkips++
			rep.SkipFiles = append(rep.SkipFiles, filepath.Base(path))
		}
		for name, n := range oddities(raw) {
			rep.Kept[name] += n
			rep.KeptFiles[name]++
		}
		if _, rowsErr := tree.RefRows(observe.LabelOptions{}, "census", 1); rowsErr != nil {
			rep.RowsFailed++
		}
	}
	return rep, nil
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: treecensus DIR...")
		os.Exit(2)
	}
	rep, err := run(os.Args[1:])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	out, _ := json.MarshalIndent(rep, "", "  ")
	fmt.Println(string(out))
}
