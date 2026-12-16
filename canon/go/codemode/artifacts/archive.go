package artifacts

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

const (
	// blockSize and recordSize are tarfile's BLOCKSIZE and RECORDSIZE; copySize its copy buffer.
	blockSize  = 512
	recordSize = 20 * blockSize
	copySize   = 16 << 10
	nameLength = 100
	posixMagic = "ustar\x0000"
)

// tarStream is Python's tarfile.open(fileobj=BoundedWriter, mode="w|"): its _Stream holds what is written until a record is
// full, so the bound sees the archive in records of 10240 bytes, as the Python module's does.
type tarStream struct {
	out    *bounded
	buf    []byte
	offset int64
}

func (s *tarStream) write(p []byte) error {
	s.offset += int64(len(p))
	s.buf = append(s.buf, p...)
	for len(s.buf) > recordSize {
		if err := s.out.write(s.buf[:recordSize]); err != nil {
			return err
		}
		s.buf = s.buf[recordSize:]
	}
	return nil
}

// close ends the archive as TarFile.close does: two zero blocks, zeros up to a whole record, and what is held.
func (s *tarStream) close() error {
	if err := s.write(make([]byte, 2*blockSize)); err != nil {
		return err
	}
	if rest := s.offset % recordSize; rest > 0 {
		if err := s.write(make([]byte, recordSize-rest)); err != nil {
			return err
		}
	}
	if len(s.buf) > 0 {
		if err := s.out.write(s.buf); err != nil {
			return err
		}
		s.buf = nil
	}
	return nil
}

// writeArchive is frostline_artifacts.write_archive: the complete folder at sourceFD as a POSIX (pax) tar archive, byte for byte
// what Python's tarfile writes (Python 3.12): members in the folder's own order, no owner and no time, folders 0700 and files
// 0600, bounded in bytes, depth and entry count. A link or an entry that cannot be opened refuses the whole folder.
func writeArchive(sourceFD int, dest *os.File, limit int64) (int64, error) {
	a := &archiver{stream: &tarStream{out: &bounded{dest: dest, limit: limit}}}
	if err := a.walk(sourceFD, "", 0); err != nil {
		return 0, err
	}
	if err := a.stream.close(); err != nil {
		return 0, err
	}
	return a.stream.out.bytes, nil
}

type archiver struct {
	stream *tarStream
	count  int
}

func (a *archiver) walk(fd int, parent string, depth int) error {
	if depth > maxDepth {
		return refuse("budget", "artifact directory is too deep")
	}
	names, err := listFD(fd)
	if err != nil {
		return err
	}
	for _, name := range names {
		a.count++
		if a.count > MaxFiles {
			return refuse("budget", "artifact has too many entries")
		}
		if err := a.member(fd, parent, name, depth); err != nil {
			return err
		}
	}
	return nil
}

// member adds one entry of the folder at fd (opened without following a link) to the archive.
func (a *archiver) member(fd int, parent, name string, depth int) error {
	child, err := openAt(fd, name)
	if err != nil {
		return refuse("path", "artifact contains an unreadable file or link")
	}
	defer closeFD(child)
	var st unix.Stat_t
	if err := unix.Fstat(child, &st); err != nil {
		return &os.PathError{Op: "fstat", Path: parent + name, Err: err}
	}
	path := parent + name
	switch st.Mode & unix.S_IFMT {
	case unix.S_IFDIR:
		if err := a.stream.write(tarHeader(path+"/", '5', 0o700, 0)); err != nil {
			return err
		}
		return a.walk(child, path+"/", depth+1)
	case unix.S_IFREG:
		if st.Size > a.stream.out.limit-a.stream.out.bytes {
			return refuse("budget", "artifact exceeds the caller byte limit")
		}
		if err := a.stream.write(tarHeader(path, '0', 0o600, st.Size)); err != nil {
			return err
		}
		return a.content(child, st.Size)
	}
	return refuse("path", "artifact contains a special file")
}

// content copies exactly size bytes of the file at fd (tarfile.copyfileobj), then pads them to a whole block.
func (a *archiver) content(fd int, size int64) error {
	buf := make([]byte, copySize)
	for left := size; left > 0; {
		want := buf[:min(left, copySize)]
		if n, err := readFull(fd, want); err != nil || n < len(want) {
			if err != nil {
				return err
			}
			return errors.New("unexpected end of data")
		}
		if err := a.stream.write(want); err != nil {
			return err
		}
		left -= int64(len(want))
	}
	if rest := size % blockSize; rest > 0 {
		return a.stream.write(make([]byte, blockSize-rest))
	}
	return nil
}

// readFull reads until p is full or the file ends.
func readFull(fd int, p []byte) (int, error) {
	done := 0
	for done < len(p) {
		n, err := unix.Read(fd, p[done:])
		if errors.Is(err, unix.EINTR) {
			continue
		}
		if err != nil {
			return done, &os.PathError{Op: "read", Path: "artifact member", Err: err}
		}
		if n == 0 {
			break
		}
		done += n
	}
	return done, nil
}

// tarHeader is TarInfo.tobuf in tarfile's PAX_FORMAT: a ustar block, after a pax block that holds the name when it is not ASCII
// or longer than 100 bytes.
func tarHeader(name string, kind byte, mode, size int64) []byte {
	var out []byte
	if !ascii(name) || len(name) > nameLength {
		records := paxRecords(name)
		out = append(out, ustarBlock("././@PaxHeader", 'x', 0, int64(len(records)))...)
		out = append(out, records...)
		if rest := len(records) % blockSize; rest > 0 {
			out = append(out, make([]byte, blockSize-rest)...)
		}
	}
	return append(out, ustarBlock(asciiReplace(name), kind, mode, size)...)
}

// paxRecords is the extended header's records: the path, its bytes as they are when they are not UTF-8 (hdrcharset=BINARY).
func paxRecords(name string) []byte {
	var records []byte
	if !utf8.ValidString(name) {
		records = append(records, "21 hdrcharset=BINARY\n"...)
	}
	const keyword = "path"
	length := len(keyword) + len(name) + 3
	n, p := 0, 0
	for {
		n = length + len(fmt.Sprint(p))
		if n == p {
			break
		}
		p = n
	}
	return append(records, fmt.Sprintf("%d %s=%s\n", p, keyword, name)...)
}

// ustarBlock is tarfile._create_header: no owner, no time, no device fields (Python 3.12 leaves them empty).
func ustarBlock(name string, kind byte, mode, size int64) []byte {
	b := make([]byte, blockSize)
	copy(b[0:nameLength], name)
	octal(b[100:108], mode&0o7777)
	octal(b[108:116], 0)
	octal(b[116:124], 0)
	octal(b[124:136], size)
	octal(b[136:148], 0)
	copy(b[148:156], "        ")
	b[156] = kind
	copy(b[257:265], posixMagic)
	sum := 0
	for _, c := range b {
		sum += int(c)
	}
	copy(b[148:155], fmt.Sprintf("%06o\x00", sum))
	return b
}

// octal is tarfile.itn: digits-1 octal digits and a NUL.
func octal(field []byte, n int64) {
	copy(field, fmt.Sprintf("%0*o\x00", len(field)-1, n))
}

func ascii(s string) bool {
	for i := range len(s) {
		if s[i] >= 0x80 {
			return false
		}
	}
	return true
}

// asciiReplace is the name encoded "ascii" with "replace": each character past ASCII (or byte that is not UTF-8) a '?'.
func asciiReplace(s string) string {
	if ascii(s) {
		return s
	}
	var b bytes.Buffer
	for i := 0; i < len(s); {
		r, size := utf8.DecodeRuneInString(s[i:])
		if r < utf8.RuneSelf && size == 1 {
			b.WriteByte(s[i])
		} else {
			b.WriteByte('?')
		}
		i += size
	}
	return b.String()
}
