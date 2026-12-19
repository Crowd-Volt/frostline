# shellcheck shell=bash
# Untrusted text (flow, test and app names, paths, a refusal) put into the job summary as markdown that shows it as typed.
# Every ASCII punctuation mark is backslash-escaped (CommonMark allows that for each one), so nothing in it
# opens code, a link, emphasis, a table cell or an HTML tag. An @ cannot start a mention, and a line break becomes a space.
md_text() {
  printf '%s' "$1" | tr '\r\n\t' '   ' | LC_ALL=C sed -e 's/[]!"#$%&'\''()*+,./:;<=>?[\\^_`{|}~-]/\\&/g' -e 's/@/@\&#8203;/g'
}
