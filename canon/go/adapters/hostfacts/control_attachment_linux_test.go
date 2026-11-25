package hostfacts

import (
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/ctrl"
)

func TestCompleteAttachmentByteRejectsTruncation(t *testing.T) {
	if !completeAttachmentByte(1, 0) {
		t.Fatal("complete attachment byte refused")
	}
	for _, flags := range []int{syscall.MSG_TRUNC, syscall.MSG_CTRUNC} {
		if completeAttachmentByte(1, flags) {
			t.Fatalf("truncated message flags %#x accepted", flags)
		}
	}
	if completeAttachmentByte(0, 0) {
		t.Fatal("empty read accepted")
	}
}

func TestCheckedCaptureFileRequiresEverySeal(t *testing.T) {
	for _, seals := range []int{0, unix.F_SEAL_WRITE, controlRequiredSeals} {
		t.Run(fmt.Sprintf("seals_%x", seals), func(t *testing.T) {
			fd, err := unix.MemfdCreate("capture-fixture", unix.MFD_CLOEXEC|unix.MFD_ALLOW_SEALING)
			if err != nil {
				t.Fatal(err)
			}
			file := os.NewFile(uintptr(fd), "capture-fixture")
			defer func() { _ = file.Close() }()
			if _, err = file.WriteString("frame"); err != nil {
				t.Fatal(err)
			}
			if _, err = unix.FcntlInt(file.Fd(), unix.F_ADD_SEALS, seals); err != nil {
				t.Fatal(err)
			}
			duplicate, err := unix.Dup(fd)
			if err != nil {
				t.Fatal(err)
			}
			checked, err := checkedCaptureFile(duplicate)
			if seals != controlRequiredSeals {
				if checked != nil {
					_ = checked.Close()
				} else {
					_ = unix.Close(duplicate)
				}
				if !errors.Is(err, ErrControlPeer) {
					t.Errorf("seal mask %#x returned %v", seals, err)
				}
				return
			}
			if err != nil {
				_ = unix.Close(duplicate)
				t.Fatal(err)
			}
			body, readErr := io.ReadAll(checked)
			closeErr := checked.Close()
			if string(body) != "frame" || readErr != nil || closeErr != nil {
				t.Fatalf("checked frame body %q, read %v, close %v", body, readErr, closeErr)
			}
		})
	}
}

func TestReceiveControlAttachmentReadsSealedFrame(t *testing.T) {
	address := &net.UnixAddr{Name: "@frostline-attachment-" + fmt.Sprint(os.Getpid()), Net: "unix"}
	listener, err := net.ListenUnix("unix", address)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	sender, err := net.DialUnix("unix", nil, address)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = sender.Close() }()
	receiver, err := listener.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = receiver.Close() }()
	if deadlineErr := receiver.SetReadDeadline(time.Now().Add(time.Second)); deadlineErr != nil {
		t.Fatal(deadlineErr)
	}

	fd, err := unix.MemfdCreate("capture", unix.MFD_CLOEXEC|unix.MFD_ALLOW_SEALING)
	if err != nil {
		t.Fatal(err)
	}
	file := os.NewFile(uintptr(fd), "capture")
	defer func() { _ = file.Close() }()
	if _, writeErr := file.WriteString("frame"); writeErr != nil {
		t.Fatal(writeErr)
	}
	if _, sealErr := unix.FcntlInt(file.Fd(), unix.F_ADD_SEALS, controlRequiredSeals); sealErr != nil {
		t.Fatal(sealErr)
	}
	if _, _, sendErr := sender.WriteMsgUnix([]byte{4}, unix.UnixRights(fd), nil); sendErr != nil {
		t.Fatal(sendErr)
	}
	var first [1]byte
	payload, err := ReceiveControlAttachment(receiver, first[:])
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = payload.Close() }()
	body, err := io.ReadAll(payload)
	if err != nil || string(body) != "frame" || first[0] != 4 {
		t.Fatalf("got byte %d and frame %q, error %v", first[0], body, err)
	}

	if _, err := sender.Write([]byte{5}); err != nil {
		t.Fatal(err)
	}
	_, receiveErr := ReceiveControlAttachment(receiver, first[:])
	if !errors.Is(receiveErr, ctrl.ErrNoAttachment) || first[0] != 5 {
		t.Fatalf("error reply frame = %v, attachment error = %v", first, receiveErr)
	}
	if err := sender.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	if _, err := ReceiveControlAttachment(receiver, first[:]); !errors.Is(err, io.EOF) {
		t.Fatalf("closed connection error = %v", err)
	}
}
