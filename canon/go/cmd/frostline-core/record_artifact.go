package main

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

var errRecordArtifact = errors.New("recording output is not a bounded regular tree")

const maxRecordArtifact = 4 << 30
const maxRecordEntries = 50_000

const recordTarName = "artifact.tar"

func (d *recordDirectory) send(ctx context.Context, c *service.Call) error {
	if c.Artifact == nil {
		return errRecordArtifact
	}
	// The worker can still be closing its lease when the completion
	// receipt becomes visible to the legacy stop command.
	deadline := time.NewTimer(time.Second)
	defer deadline.Stop()
	poll := time.NewTicker(20 * time.Millisecond)
	defer poll.Stop()
	for {
		idle, err := d.workerIdle()
		if err != nil {
			return err
		}
		if idle {
			break
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("wait for recording worker: %w", ctx.Err())
		case <-deadline.C:
			return errRecordArtifact
		case <-poll.C:
		}
	}
	reader, err := d.take.OpenFile(recordTarName, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if errors.Is(err, os.ErrNotExist) {
		if buildErr := d.buildArtifact(ctx); buildErr != nil {
			return buildErr
		}
		reader, err = d.take.OpenFile(recordTarName, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	}
	if err != nil {
		return fmt.Errorf("open recording artifact: %w", err)
	}
	defer func() { _ = reader.Close() }()
	st, err := reader.Stat()
	if err != nil || !privateTakeMode(st, 0o600) || st.Size() < 1 || st.Size() > maxRecordArtifact {
		return errRecordArtifact
	}
	if exportErr := d.markExported(); exportErr != nil {
		return exportErr
	}
	return streamRecording(ctx, c, reader, st.Size())
}

// The caller receives only a pipe. It cannot keep the archive inode alive.
func streamRecording(ctx context.Context, c *service.Call, source *os.File, size int64) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	readEnd, writeEnd, err := os.Pipe()
	if err != nil {
		return fmt.Errorf("create recording stream: %w", err)
	}
	defer func() { _ = readEnd.Close() }()
	defer func() { _ = writeEnd.Close() }()
	stop := context.AfterFunc(ctx, func() { _ = writeEnd.Close() })
	defer stop()
	copied := make(chan error, 1)
	go func() {
		_, copyErr := io.CopyN(writeEnd, source, size)
		_ = writeEnd.Close()
		copied <- copyErr
	}()
	if sendErr := c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: size}, readEnd); sendErr != nil {
		_ = writeEnd.Close()
		<-copied
		return sendErr
	}
	return <-copied
}

// buildArtifact publishes one named, quota-accounted archive. Further stop
// calls stream the same archive through independent pipes.
func (d *recordDirectory) buildArtifact(ctx context.Context) error {
	output, err := d.take.OpenRoot("output")
	if err != nil {
		return fmt.Errorf("open recording output: %w", err)
	}
	defer func() { _ = output.Close() }()
	file, err := os.CreateTemp(d.path, ".artifact-*.tar")
	if err != nil {
		return fmt.Errorf("create recording artifact: %w", err)
	}
	name := filepath.Base(file.Name())
	defer func() {
		_ = file.Close()
		_ = d.take.Remove(name)
	}()
	budget := &recordArchiveBudget{dst: file, remaining: maxRecordArtifact}
	if packErr := packRecording(ctx, output, budget); packErr != nil {
		return packErr
	}
	if syncErr := file.Sync(); syncErr != nil {
		return fmt.Errorf("sync recording artifact: %w", syncErr)
	}
	if closeErr := file.Close(); closeErr != nil {
		return fmt.Errorf("close recording artifact: %w", closeErr)
	}
	if err := d.take.Rename(name, recordTarName); err != nil {
		return fmt.Errorf("retain recording artifact: %w", err)
	}
	return nil
}

type recordArchiveBudget struct {
	dst       io.Writer
	remaining int64
}

func (b *recordArchiveBudget) Write(data []byte) (int, error) {
	if int64(len(data)) > b.remaining {
		return 0, errRecordArtifact
	}
	n, err := b.dst.Write(data)
	b.remaining -= int64(n)
	return n, err
}

func packRecording(ctx context.Context, root *os.Root, dst io.Writer) error {
	writer := tar.NewWriter(dst)
	count := 0
	walkErr := fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if name == "." {
			return nil
		}
		count++
		if count > maxRecordEntries || strings.Count(name, "/") >= 32 || strings.ContainsAny(name, "\\\x00") {
			return errRecordArtifact
		}
		if entry.IsDir() {
			info, err := entry.Info()
			if err != nil {
				return fmt.Errorf("inspect recording directory: %w", err)
			}
			st, ok := info.Sys().(*syscall.Stat_t)
			if !ok || int(st.Uid) != os.Geteuid() {
				return errRecordArtifact
			}
			return writer.WriteHeader(&tar.Header{Name: name, Typeflag: tar.TypeDir})
		}
		if !entry.Type().IsRegular() {
			return errRecordArtifact
		}
		return writeRecordEntry(ctx, root, writer, name)
	})
	return errors.Join(walkErr, writer.Close())
}

func writeRecordEntry(ctx context.Context, root *os.Root, writer *tar.Writer, name string) error {
	file, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return fmt.Errorf("open recording entry: %w", err)
	}
	defer func() { _ = file.Close() }()
	st, err := file.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() > maxRecordArtifact {
		return errRecordArtifact
	}
	info, ok := st.Sys().(*syscall.Stat_t)
	if !ok || int(info.Uid) != os.Geteuid() || info.Nlink != 1 {
		return errRecordArtifact
	}
	header := &tar.Header{Name: name, Typeflag: tar.TypeReg, Size: st.Size(), Mode: int64(st.Mode().Perm() & 0o111)}
	if err := writer.WriteHeader(header); err != nil {
		return fmt.Errorf("header for recording entry: %w", err)
	}
	if _, err := io.CopyN(cancelWriter{ctx: ctx, dst: writer}, file, st.Size()); err != nil {
		return fmt.Errorf("copy recording entry: %w", err)
	}
	return nil
}
