#!/bin/bash
# export_split.sh TREE OUT: format-patch every base..HEAD commit of the canon3 Darling tree into OUT/raw (darling-root
# paths) and per submodule into OUT/xnu and OUT/darlingserver (paths relative to src/external/<sub>, git apply -p1 there).
set -eu
T=$1; OUT=$2
rm -rf $OUT/raw $OUT/xnu $OUT/darlingserver $OUT/libkqueue $OUT/libpthread $OUT/mldr; mkdir -p $OUT/raw $OUT/xnu $OUT/darlingserver $OUT/libkqueue $OUT/libpthread $OUT/mldr
n=0
for c in $(git -C $T rev-list --reverse base..HEAD); do
  n=$((n+1))
  git -C $T format-patch -q --zero-commit --no-signature -1 $c --start-number $n -o $OUT/raw
  for sub in xnu darlingserver libkqueue libpthread; do
    if git -C $T diff-tree --no-commit-id --name-only -r $c | grep -q "^src/external/$sub/"; then
      git -C $T format-patch -q --zero-commit --no-signature -1 $c --start-number $n --relative=src/external/$sub -o $OUT/$sub
    fi
  done
  # canon4.11: mldr (src/startup/mldr, darling-root, not a submodule): D59 import, D61 lab 3 0197
  if git -C $T diff-tree --no-commit-id --name-only -r $c | grep -q "^src/startup/mldr/"; then
    git -C $T format-patch -q --zero-commit --no-signature -1 $c --start-number $n --relative=src/startup/mldr -o $OUT/mldr
  fi
done
ls $OUT/raw $OUT/xnu $OUT/darlingserver $OUT/libkqueue $OUT/libpthread $OUT/mldr
