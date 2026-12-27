"""One installer of the kit alone, or any number of builds together: locks that belong to the open file, so they end with the process that holds it."""
import fcntl
import os
import struct
import sys


def acquire(fd, *, exclusive=False):
    # struct flock of 64-bit Linux. The one lock needs a file open for writing; a build of another account can open it for reading only.
    lock = struct.pack('@hh4xqqi4x', fcntl.F_WRLCK if exclusive else fcntl.F_RDLCK, os.SEEK_SET, 0, 0, 0)
    fcntl.fcntl(fd, fcntl.F_OFD_SETLKW, lock)


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] not in ('shared', 'exclusive'):
        sys.exit('usage: kit_install_lock.py shared|exclusive FD')
    acquire(int(sys.argv[2]), exclusive=sys.argv[1] == 'exclusive')
