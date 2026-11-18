#!/usr/bin/env python3
"""Run a build with filesystem writes limited to explicit output directories."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import platform
import struct
import sys


def restrict(outputs,scope=3):
    if platform.system()!='Linux' or platform.machine()!='aarch64':
        raise RuntimeError('source guard requires the measured Linux ARM lane')
    libc=ctypes.CDLL(None,use_errno=True)
    libc.syscall.restype=ctypes.c_long
    def call(n,*args):
        rc=libc.syscall(ctypes.c_long(n),*args)
        if rc<0:
            error=ctypes.get_errno();raise OSError(error,os.strerror(error))
        return rc
    # Linux asm-generic UAPI. ABI 3 adds the truncate restriction.
    abi=call(444,ctypes.c_void_p(),ctypes.c_size_t(0),ctypes.c_uint(1))
    if abi<3:raise RuntimeError('Landlock ABI 3 required; unprotected fallback refused')
    write=(1<<1)|sum(1<<bit for bit in range(4,15))
    # Landlock ABI 6 scopes: 1 = no connect/send to an abstract unix socket made outside this domain, 2 = no signal to a
    # process outside it (lab 3 v141, #768 C1: 28/28 ready, 0 faults with both on). ABI < 6 keeps the write-only ruleset.
    scoped=scope if abi>=6 else 0
    attr=ctypes.create_string_buffer(struct.pack('=QQQ',write,0,scoped) if scoped else struct.pack('=Q',write))
    rules=call(444,ctypes.byref(attr),ctypes.c_size_t(24 if scoped else 8),ctypes.c_uint(0))
    try:
        for path,rights in [(str(Path(p).resolve(strict=True)),write) for p in outputs]+[('/dev/null',1<<1)]:
            fd=os.open(path,os.O_PATH|os.O_CLOEXEC)
            try:
                rule=ctypes.create_string_buffer(struct.pack('=Qi',rights,fd))
                call(445,ctypes.c_int(rules),ctypes.c_uint(1),ctypes.byref(rule),ctypes.c_uint(0))
            finally:os.close(fd)
        if libc.prctl(38,1,0,0,0):
            error=ctypes.get_errno();raise OSError(error,os.strerror(error))
        call(446,ctypes.c_int(rules),ctypes.c_uint(0))
    finally:os.close(rules)
    return abi


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--allow-output',action='append',required=True)
    ap.add_argument('command',nargs=argparse.REMAINDER)
    args=ap.parse_args();command=args.command
    if command and command[0]=='--':command=command[1:]
    if not command:ap.error('command required')
    abi=restrict(args.allow_output)
    print(json.dumps({'source_write_guard':'Landlock','abi':abi,'allowed_outputs':args.allow_output,
                      'source_data_writes_allowed':False}),file=sys.stderr,flush=True)
    os.execvp(command[0],command)

if __name__=='__main__':
    raise SystemExit(main())
