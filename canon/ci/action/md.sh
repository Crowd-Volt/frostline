# shellcheck shell=bash
# Untrusted text (flow, test and app names, paths, a refusal) put into the job summary as markdown that shows it as typed.
# Every ASCII punctuation mark is backslash-escaped (CommonMark allows that for each one), so nothing in it
# opens code, a link, emphasis, a table cell or an HTML tag. A line break becomes a space. GitHub reads some words whatever the
# backslash says: a zero-width space keeps @name from being a mention, #1 and GH-1 a link to an issue, and $5 … $6 a formula.
md_text() {
  printf '%s' "$1" | tr '\r\n\t' '   ' | LC_ALL=C sed -e 's/[]!"#$%&'\''()*+,./:;<=>?[\\^_`{|}~-]/\\&/g' \
    -e 's/@/@\&#8203;/g' -e 's/\\#/&\&#8203;/g' -e 's/\([Gg][Hh]\\-\)\([0-9]\)/\1\&#8203;\2/g' -e 's/\\\$/\&#8203;&\&#8203;/g'
}
