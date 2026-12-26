#!/usr/bin/env bash
# The comment's picture pairs (preview/say/action.yml): GitHub shows a picture in a comment only from an address, and an artifact has none. So the
# pairs of one pull request go on a branch of their own that holds nothing else, each file named by its sum, and the comment names the commit.
#   FL_PAIRS     the folder of pairs; none in it is fine
#   FL_BRANCH    the branch, such as frostline-review
#   FL_NUMBER    the pull request
#   FL_REPO      owner/name, and GH_TOKEN with contents: write
# Writes the step output url: the address of the folder at the new commit, or nothing.
set -euo pipefail
fail() { echo "::error::$1" >&2; exit 1; }
[[ ${FL_BRANCH:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$ ]] || fail "pictures-branch must be a plain branch name"
[[ ${FL_NUMBER:-} =~ ^[1-9][0-9]{0,9}$ ]] || fail "the pull request has no number"
[[ ${FL_REPO:-} =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || fail "the repository has no name"
server=${GITHUB_SERVER_URL:-https://github.com}
shopt -s nullglob
pairs=("$FL_PAIRS"/*.png)
(( ${#pairs[@]} )) || exit 0
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
# the token goes to git in the environment, never in an address, a command line or a file
export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0="http.$server/.extraheader" GIT_CONFIG_KEY_1=core.hooksPath GIT_CONFIG_VALUE_1=/dev/null
GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)"
export GIT_CONFIG_VALUE_0
git init -q "$work/r"
cd "$work/r"
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
remote=${FL_REMOTE:-$server/$FL_REPO.git}
for try in 1 2 3; do
  if git fetch -q --depth 1 "$remote" "refs/heads/$FL_BRANCH" 2> /dev/null; then
    git checkout -q -B pictures FETCH_HEAD
  else
    git checkout -q --orphan pictures
  fi
  rm -rf -- "pull-$FL_NUMBER"   # the last push's pairs of this pull request
  mkdir -p "pull-$FL_NUMBER"
  for f in "${pairs[@]}"; do
    [[ ${f##*/} =~ ^[0-9a-f]{32}\.png$ ]] || fail "a picture has another name than its sum"
    cp -- "$f" "pull-$FL_NUMBER/"
  done
  git add -A
  git diff --cached --quiet || git commit -q -m "Pictures for pull request $FL_NUMBER"
  # another pull request's job may have pushed meanwhile: then once more from what is there now
  if git push -q "$remote" "HEAD:refs/heads/$FL_BRANCH"; then
    echo "url=$server/$FL_REPO/raw/$(git rev-parse HEAD)/pull-$FL_NUMBER" >> "${GITHUB_OUTPUT:-/dev/stdout}"
    exit 0
  fi
  sleep "$try"
done
fail "the pictures could not be pushed to $FL_BRANCH"
