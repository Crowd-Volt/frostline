package guest

import (
	"syscall"
	"unsafe"
)

const (
	atEmptyPath = 0x1000
	statxBasic  = 0x7ff // STATX_BASIC_STATS
	statxBtime  = 0x800
)

// statxTime and statxRecord are the kernel's struct statx_timestamp and struct statx (256 bytes; Linux 4.11+).
type statxTime struct {
	Sec  int64
	Nsec uint32
	_    int32
}

type statxRecord struct {
	Mask           uint32
	Blksize        uint32
	Attributes     uint64
	Nlink          uint32
	UID            uint32
	GID            uint32
	Mode           uint16
	_              uint16
	Ino            uint64
	Size           uint64
	Blocks         uint64
	AttributesMask uint64
	Atime          statxTime
	Btime          statxTime
	Ctime          statxTime
	Mtime          statxTime
	RdevMajor      uint32
	RdevMinor      uint32
	DevMajor       uint32
	DevMinor       uint32
	MntID          uint64
	DioMemAlign    uint32
	DioOffsetAlign uint32
	_              [12]uint64
}

// statFD is statx of an open descriptor, birth time included where the filesystem keeps one.
func statFD(fd int) (statxRecord, error) {
	var st statxRecord
	empty, err := syscall.BytePtrFromString("")
	if err != nil {
		return st, err //nolint:wrapcheck // cannot fail for an empty string
	}
	_, _, errno := syscall.Syscall6(sysStatx, uintptr(fd), uintptr(unsafe.Pointer(empty)), atEmptyPath, //nolint:gosec // Linux statx ABI
		statxBasic|statxBtime, uintptr(unsafe.Pointer(&st)), 0) //nolint:gosec // Linux statx ABI
	if errno != 0 {
		return st, errno
	}
	return st, nil
}

// device is the dev_t of a statx record, encoded as stat(2) reports it (glibc makedev).
func (s *statxRecord) device() uint64 {
	major, minor := uint64(s.DevMajor), uint64(s.DevMinor)
	return minor&0xff | (major&0xfff)<<8 | (minor&^0xff)<<12 | (major&^0xfff)<<32
}

// birth is the birth time in ns, or 0 where the filesystem keeps none.
func (s *statxRecord) birth() uint64 {
	if s.Mask&statxBtime == 0 {
		return 0
	}
	return uint64(s.Btime.Sec)*1e9 + uint64(s.Btime.Nsec) //nolint:gosec // a timestamp
}
