#include "textflag.h"

// The program's entry point (build.sh): SP is as the kernel left it, argc at 0, argv from 8 on. With a first argument that begins with
// "@r" the wait of rest.go comes first; then the runtime's own entry, with the same SP.
TEXT main·restEntry(SB),NOSPLIT|NOFRAME,$0
	MOVD	0(RSP), R1
	CMP	$2, R1
	BLT	start
	MOVD	16(RSP), R0
	MOVBU	0(R0), R1
	CMP	$'@', R1
	BNE	start
	MOVBU	1(R0), R1
	CMP	$'r', R1
	BNE	start
	MOVD	ZR, g
	MOVD	·restStart(SB), R26
	MOVD	0(R26), R1
	CALL	(R1)
start:
	JMP	_rt0_arm64_linux(SB)
