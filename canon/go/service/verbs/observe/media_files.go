package observeverbs

import (
	"archive/tar"
	"fmt"
	"io"
	"os"
	"sort"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// The files a capture verb hands over (frame step's PNGs): made private and unlinked, then sent as one folder.

// temp is an unlinked private file holding body.
func temp(body []byte) (*os.File, error) {
	file, err := os.CreateTemp("", "frostline-media-*")
	if err != nil {
		return nil, fmt.Errorf("make a private file: %w", err)
	}
	_ = os.Remove(file.Name())
	if _, err := file.Write(body); err != nil {
		_ = file.Close()
		return nil, fmt.Errorf("fill a private file: %w", err)
	}
	return file, nil
}

// sendTar gives the caller the files as the folder the named slot takes.
func (m *mediaCall) sendTar(slot wire.SlotName, files tarFiles) *service.Reply {
	failed := func(text string) *service.Reply {
		reply := service.FailCode(wire.CodeDeviceFailure, text).Outcome()
		return &reply
	}
	if m.c.Artifact == nil {
		return failed("this call cannot deliver a folder")
	}
	archive, err := temp(nil)
	if err != nil {
		return failed("could not make the export's archive")
	}
	defer func() { _ = archive.Close() }()
	writer := tar.NewWriter(archive)
	names := make([]string, 0, len(files))
	for name := range files {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		info, ierr := files[name].Stat()
		if ierr != nil {
			return failed("could not read the export")
		}
		if writer.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: info.Size(), Typeflag: tar.TypeReg, ModTime: time.Now()}) != nil {
			return failed("could not archive the export")
		}
		if _, cerr := io.Copy(writer, io.NewSectionReader(files[name], 0, info.Size())); cerr != nil {
			return failed("could not archive the export")
		}
	}
	if writer.Close() != nil {
		return failed("could not archive the export")
	}
	size, serr := archive.Seek(0, io.SeekEnd)
	if _, rerr := archive.Seek(0, io.SeekStart); serr != nil || rerr != nil {
		return failed("could not archive the export")
	}
	if err := m.c.Artifact(wire.Artifact{Name: slot, Kind: wire.ArtifactDir, Size: size}, archive); err != nil {
		return failed("could not deliver the export")
	}
	return nil
}
