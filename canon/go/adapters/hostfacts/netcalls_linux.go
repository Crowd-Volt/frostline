package hostfacts

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"os"
	"syscall"

	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/netcalls"
)

// The two files of `net fake` in the device's folder (runtime/linux-ui-observer/net_calls.m): the fakes, which the core writes, and
// how often each was met, which the app's observer counts.
const (
	netBookFile = "frostline-net.json"
	netHitsFile = "frostline-net.hits"
	netBookMax  = 32 << 20 // net_calls.m FILE_MAX
	netHitsMax  = 4 * (netcalls.FakesMax + 1)
)

func (o observer) netFrames(ctx context.Context) (*guest.Directory, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	return dir, nil
}

func (o observer) NetBook(ctx context.Context) ([]byte, error) {
	dir, err := o.netFrames(ctx)
	if err != nil {
		return nil, err
	}
	defer func() { _ = dir.Close() }()
	return netFile(ctx, dir, netBookFile, netBookMax)
}

func (o observer) SetNetBook(ctx context.Context, book []byte) error {
	dir, err := o.netFrames(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = dir.Close() }()
	return setNetBook(ctx, dir, book)
}

func (o observer) NetHits(ctx context.Context) ([]uint32, error) {
	dir, err := o.netFrames(ctx)
	if err != nil {
		return nil, err
	}
	defer func() { _ = dir.Close() }()
	return netHits(ctx, dir)
}

// netFile is a file of dir, nil when it is not there.
func netFile(ctx context.Context, dir *guest.Directory, name string, limit int64) ([]byte, error) {
	snapshot, err := dir.ReadFile(ctx, name, limit)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, ClassifyRead(err)
	}
	raw, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", name, err)
	}
	return raw, nil
}

// setNetBook writes the file whole under another name and gives it its own in one step, so the app never reads a part of it.
func setNetBook(ctx context.Context, dir *guest.Directory, book []byte) error {
	if err := dir.Remove(ctx, netBookFile); err != nil && !errors.Is(err, os.ErrNotExist) {
		return ClassifyRead(err)
	}
	written, err := dir.PublishFrom(ctx, netBookFile, bytes.NewReader(book), netBookMax)
	if err != nil {
		return ClassifyRead(err)
	}
	if err := written.Keep(); err != nil {
		return fmt.Errorf("keep the fakes: %w", err)
	}
	return nil
}

func netHits(ctx context.Context, dir *guest.Directory) ([]uint32, error) {
	raw, err := netFile(ctx, dir, netHitsFile, netHitsMax)
	if err != nil {
		return nil, err
	}
	hits := make([]uint32, netcalls.FakesMax+1)
	if raw == nil { // no fake was met yet
		return hits, nil
	}
	for n := range min(len(raw)/4, len(hits)) {
		hits[n] = binary.LittleEndian.Uint32(raw[4*n:])
	}
	return hits, nil
}

// netFakeRows is the folder of the waiting fakes in the agent folder: one file per device name, "default" for the caller's own.
const netFakeRows = "net-fakes"

// NetWaitingRows is ports.NetWaiting by AppLinkRows' rules: every folder on the way pinned, no link followed, a file replaced in one
// rename, nobody else's to read.
type NetWaitingRows struct {
	State string
	UID   uint32
}

func netFakeRow(device model.DeviceID) (string, error) {
	if device == "" {
		return "default.json", nil
	}
	if !deviceRE.MatchString(string(device)) {
		return "", ErrControlPeer
	}
	return string(device) + ".json", nil
}

func (r NetWaitingRows) folder(made bool) (*os.File, error) {
	agent, err := openDeviceState(r.State, r.UID, "")
	if err != nil {
		return nil, fmt.Errorf("pin the agent folder: %w", err)
	}
	defer func() { _ = agent.Close() }()
	if made {
		if err = syscall.Mkdirat(int(agent.Fd()), netFakeRows, 0o700); err != nil && !errors.Is(err, syscall.EEXIST) {
			return nil, fmt.Errorf("make the fakes' folder: %w", err)
		}
	}
	return openShotDirectory(agent, netFakeRows, r.UID)
}

// Read is the device's file, nil when it has none.
func (r NetWaitingRows) Read(_ context.Context, device model.DeviceID) ([]byte, error) {
	name, err := netFakeRow(device)
	if err != nil {
		return nil, err
	}
	folder, err := r.folder(false)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer func() { _ = folder.Close() }()
	fd, err := syscall.Openat(int(folder.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("open the waiting fakes: %w", err)
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	if !ownedRegular(fd, r.UID) {
		return nil, errors.New("the waiting fakes are not a lone file of the host user's")
	}
	raw, err := io.ReadAll(io.LimitReader(file, netBookMax+1))
	if err != nil || len(raw) > netBookMax {
		return nil, errors.New("the waiting fakes cannot be read whole")
	}
	return raw, nil
}

// Write puts book in its place; nil removes it.
func (r NetWaitingRows) Write(_ context.Context, device model.DeviceID, book []byte) error {
	name, err := netFakeRow(device)
	if err != nil {
		return err
	}
	folder, err := r.folder(book != nil)
	if book == nil && errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	defer func() { _ = folder.Close() }()
	dir := int(folder.Fd())
	if book == nil {
		if err = syscall.Unlinkat(dir, name); err != nil && !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("remove the waiting fakes: %w", err)
		}
		return nil
	}
	stage := ".set-" + rand.Text()
	fd, err := syscall.Openat(dir, stage, syscall.O_CREAT|syscall.O_EXCL|syscall.O_WRONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("write the waiting fakes: %w", err)
	}
	file := os.NewFile(uintptr(fd), stage)
	_, err = file.Write(book)
	if err = errors.Join(err, file.Close()); err == nil {
		err = syscall.Renameat(dir, stage, dir, name)
	}
	if err != nil {
		_ = syscall.Unlinkat(dir, stage)
		return fmt.Errorf("write the waiting fakes: %w", err)
	}
	return nil
}
