#!/usr/bin/env bash
# Regenerate canon/go/vendor. The frostline module vendors only modernc.org/sqlite and its dependencies.
#
# modernc.org/sqlite ships its translated C sources as one large file per GOOS/GOARCH (about 228 MB for every
# platform). Only frostline-core links it, and the core targets linux/arm64; linux/amd64 stays for x86 check runners.
# The front also ships for laptops (cmd/frostline/build.sh: linux and darwin), so what it links, golang.org/x, keeps the
# darwin files too. After `go mod vendor` this removes the .go and .s files whose name restricts them to any other
# platform (the go command's name_GOOS_GOARCH, name_GOOS and name_GOARCH rule). The go command checks
# vendor/modules.txt, not the per-platform files, so the pruned tree builds for the kept platforms.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export GOTOOLCHAIN=go1.25.14 GOFLAGS=-mod=mod GOWORK=off
keep_os=" linux "
keep_arch=" amd64 arm64 "
known_os=" aix android darwin dragonfly freebsd hurd illumos ios js linux nacl netbsd openbsd plan9 solaris wasip1
  windows zos "
known_arch=" 386 amd64 amd64p32 arm armbe arm64 arm64be loong64 mips mipsle mips64 mips64le mips64p32 mips64p32le ppc
  ppc64 ppc64le riscv riscv64 s390 s390x sparc sparc64 wasm "
known_os=${known_os//$'\n'/ } known_arch=${known_arch//$'\n'/ }

go mod tidy
go mod vendor

removed=0
while IFS= read -r -d '' file; do
  stem=${file##*/}
  stem=${stem%.*}
  stem=${stem%_test}
  IFS=_ read -r -a parts <<< "$stem"
  n=${#parts[@]}
  goos="" goarch=""
  if (( n >= 3 )) && [[ $known_os == *" ${parts[n-2]} "* && $known_arch == *" ${parts[n-1]} "* ]]; then
    goos=${parts[n-2]} goarch=${parts[n-1]}
  elif (( n >= 2 )) && [[ $known_os == *" ${parts[n-1]} "* ]]; then
    goos=${parts[n-1]}
  elif (( n >= 2 )) && [[ $known_arch == *" ${parts[n-1]} "* ]]; then
    goarch=${parts[n-1]}
  fi
  os_list=$keep_os
  if [[ $file == vendor/golang.org/x/* ]]; then
    os_list+="darwin "
  fi
  if [[ -n $goos && $os_list != *" $goos "* ]] || [[ -n $goarch && $keep_arch != *" $goarch "* ]]; then
    rm -- "$file"
    removed=$((removed + 1))
  fi
done < <(find vendor -type f \( -name '*.go' -o -name '*.s' \) -print0)
echo "vendor.sh: removed $removed files for other platforms"
