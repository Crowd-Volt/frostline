package pyruntime

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"syscall"
)

// wavHeader is the length of the device's WAV header (frostline_audio.HEADER), rewritten on the copy for the bytes on disk.
const wavHeader = 44

// maxBudgetRate is the highest rate a capture's copy is sized for (the device records at 48 kHz).
const maxBudgetRate = 48000

// KeepAudio writes a device's audio capture into the folder dst in the runtime's format (frostline_audio.copy and find): device.wav
// with a header for the frames of the capture's size bytes, then those frames, and its device.json (meta) when it has one. The
// device writes the capture, so its size is not trusted: no more is copied than maxSeconds of the capture's rate (a sparse file
// of the device's must not fill the host's disk). Each file is written beside its name and renamed into place, never through a
// link; a failed copy leaves no partial file. It answers the size of the copied device.wav.
func KeepAudio(dst *os.File, wav io.ReaderAt, size int64, meta []byte, maxSeconds float64) (int64, error) {
	rate := int64(48000)
	var m struct {
		Rate *json.Number `json:"rate"`
	}
	if json.Unmarshal(meta, &m) == nil && m.Rate != nil {
		if r, err := m.Rate.Int64(); err == nil && r > 0 && r <= math.MaxUint32/4 {
			rate = r
		}
	}
	frames := max(0, (size-wavHeader)/4)
	// the budget's rate is not the device's word: a device.json that names a huge rate must not raise it
	if most := int64(max(0, maxSeconds) * float64(min(rate, maxBudgetRate))); frames > most {
		frames = most
	}
	if frames*4 > math.MaxUint32-36 {
		frames = (math.MaxUint32 - 36) / 4
	}
	n, err := publish(dst, "device.wav", func(out *os.File) error {
		if _, err := out.Write(wavHead(rate, frames)); err != nil {
			return fmt.Errorf("write the header: %w", err)
		}
		copied, err := io.Copy(out, io.NewSectionReader(wav, wavHeader, frames*4))
		if err == nil && copied != frames*4 {
			err = io.ErrUnexpectedEOF
		}
		return err
	})
	if err == nil && meta != nil {
		_, err = publish(dst, "device.json", func(out *os.File) error {
			if _, werr := out.Write(meta); werr != nil {
				return fmt.Errorf("write the capture's record: %w", werr)
			}
			return nil
		})
	}
	return n, err
}

// wavHead is a 16-bit stereo PCM header for frames at rate.
func wavHead(rate, frames int64) []byte {
	data := uint32(frames * 4) //nolint:gosec // at most MaxUint32-36, by the caller
	hz := uint32(rate)         //nolint:gosec // 1 to MaxUint32/4, by the caller
	h := make([]byte, 0, wavHeader)
	h = append(h, "RIFF"...)
	h = le32(h, 36+data)
	h = append(h, "WAVEfmt "...)
	h = le32(h, 16)
	h = le16(h, 1)
	h = le16(h, 2)
	h = le32(h, hz)
	h = le32(h, hz*4)
	h = le16(h, 4)
	h = le16(h, 16)
	h = append(h, "data"...)
	return le32(h, data)
}

func le32(b []byte, v uint32) []byte {
	return append(b, byte(v), byte(v>>8), byte(v>>16), byte(v>>24))
}

func le16(b []byte, v uint16) []byte { return append(b, byte(v), byte(v>>8)) }

// publish writes name in dir through a new private file renamed into place (no link is followed, no file the device made or
// linked is written into) and answers the size written; a failed write leaves nothing.
func publish(dir *os.File, name string, write func(*os.File) error) (int64, error) {
	d := int(dir.Fd())
	tmp := "." + name + ".tmp"
	if err := syscall.Unlinkat(d, tmp); err != nil && !errors.Is(err, syscall.ENOENT) {
		return 0, fmt.Errorf("clear %s: %w", tmp, err)
	}
	fd, err := syscall.Openat(d, tmp, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return 0, fmt.Errorf("create %s: %w", tmp, err)
	}
	out := os.NewFile(uintptr(fd), tmp)
	werr := write(out)
	var size int64
	if st, serr := out.Stat(); serr == nil {
		size = st.Size()
	}
	if cerr := out.Close(); werr != nil || cerr != nil {
		_ = syscall.Unlinkat(d, tmp)
		return 0, fmt.Errorf("write %s: %w", name, errors.Join(werr, cerr))
	}
	if err := syscall.Renameat(d, tmp, d, name); err != nil {
		_ = syscall.Unlinkat(d, tmp)
		return 0, fmt.Errorf("publish %s: %w", name, err)
	}
	return size, nil
}
