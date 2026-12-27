#!/usr/bin/env bash
# The compiler ends a macro plugin with an empty message (a length of 0 in 8 bytes) and then closes the pipe. A plugin built with swift-syntax before 603
# takes the empty message for broken JSON, prints an error and leaves with exit status 1, in every build.
# usage: plugin-exit.sh DIR     every program DIR/*Macros has to end without a word, after the empty message and after a closed pipe
set -uo pipefail
wrong=0
for plugin in "${1:?usage: plugin-exit.sh DIR}"/*Macros; do
  for how in message closed; do
    if [ $how = message ]; then said=$(printf '\0\0\0\0\0\0\0\0' | timeout 10 "$plugin" 2>&1); code=$?
    else said=$(timeout 10 "$plugin" < /dev/null 2>&1); code=$?; fi
    if [ $code = 0 ] && [ -z "$said" ]; then echo "ok    $(basename "$plugin") $how"
    else echo "FAIL  $(basename "$plugin") $how, exit status $code: ${said:0:160}"; wrong=1; fi
  done
done
exit $wrong
