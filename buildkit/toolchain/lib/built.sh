# Which key built a part of the kit. Sourced by setup.sh.
#
# The record lies beside the part (<part>.built-from). It is removed before the part is built again and written only after that succeeded, so it names
# the key of the bytes that are there. A part is built again when it is missing or when its record names another key.

built_record() { printf '%s.built-from' "${1%/}"; }

built_from() {  # built_from PART KEY
  local record; record=$(built_record "$1")
  [ -e "$1" ] && [ -f "$record" ] && [ "$(cat "$record")" = "$2" ]
}
forget_built() { rm -f "$(built_record "$1")"; }
record_built() { printf '%s\n' "$2" > "$(built_record "$1")"; }
