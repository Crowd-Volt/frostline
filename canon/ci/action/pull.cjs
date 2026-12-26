// The review's two talks with GitHub (preview/find, preview/say and preview/action.yml): which pull request a finished build belongs to, and the one
// comment on it. No word of the pull request, its branch or its artifacts decides anything here: GitHub's own answers do.
'use strict';
const fs = require('fs');

/**
 * The pull request that a `workflow_run` was built for: the open one into this repository whose head is this commit of this branch, as GitHub itself
 * says. (`workflow_run.pull_requests` is empty for a fork's.)
 */
async function find({ github, context }) {
  const run = context.payload.workflow_run;
  if (!run || run.event !== 'pull_request') return { why: 'the build was not for a pull request' };
  if (run.conclusion !== 'success') return { why: 'the build did not end well' };
  if (!run.head_repository) return { why: 'the pull request’s repository is gone' };
  const head = `${run.head_repository.owner.login}:${run.head_branch}`;
  const open = await github.paginate(github.rest.pulls.list, { ...context.repo, state: 'open', head, per_page: 100 });
  const mine = open.filter((p) => p.head.sha === run.head_sha && p.head.repo && p.head.repo.id === run.head_repository.id
    && p.base.repo.full_name === `${context.repo.owner}/${context.repo.repo}`);
  if (mine.length !== 1) return { why: mine.length ? 'more than one pull request has this commit' : 'a newer push took its place, or it is closed' };
  const p = mine[0];
  // The commit where the branch began. `base.sha` is the newest one of main when the pull request was last pushed to: against that one, all that
  // main got meanwhile would look as if this pull request had taken it away.
  const { data } = await github.rest.repos.compareCommitsWithBasehead({ ...context.repo, basehead: `${p.base.sha}...${p.head.sha}`, per_page: 1 });
  return { number: p.number, base: data.merge_base_commit.sha, head: p.head.sha, own: p.head.repo.full_name === p.base.repo.full_name };
}

/**
 * What the comment, the page and the order of the flows need of it: the title, the text and the change are words to compare and to show, nothing else.
 * PATCH gets the change; GitHub refuses a very large one, and then there is none.
 */
async function pull({ github, context, number, file, patch }) {
  const { data: p } = await github.rest.pulls.get({ ...context.repo, pull_number: number });
  fs.writeFileSync(file, JSON.stringify({ number: p.number, title: p.title, body: p.body || '', url: p.html_url, head: p.head.sha, base: p.base.sha }));
  if (patch) {
    const change = await github.rest.pulls.get({ ...context.repo, pull_number: number, mediaType: { format: 'diff' } }).then((r) => String(r.data), () => '');
    fs.writeFileSync(patch, change.slice(0, 4 << 20));
  }
  return p;
}

/**
 * One comment, renewed. It is ours only when the account behind this token wrote it. A result for a commit that is no longer the newest stays unsaid.
 */
async function comment({ github, context, core, number, head, marker, text, by = 'github-actions[bot]' }) {
  if (!/^[\w.:-]{1,80}$/.test(marker)) throw new Error('the marker is not a plain word');
  const { data: p } = await github.rest.pulls.get({ ...context.repo, pull_number: number });
  if (head && p.head.sha !== head) {
    core.notice(`not said: ${head.slice(0, 12)} is no longer the newest commit of pull request ${number}`);
    return null;
  }
  const mark = `<!-- ${marker} -->`, body = `${mark}\n${text}`;
  if (body.length > 65000) throw new Error('the comment is too long');
  const there = await github.paginate(github.rest.issues.listComments, { ...context.repo, issue_number: number, per_page: 100 });
  const mine = there.find((c) => c.user && c.user.login === by && (c.body || '').startsWith(mark));
  const { data } = mine
    ? await github.rest.issues.updateComment({ ...context.repo, comment_id: mine.id, body })
    : await github.rest.issues.createComment({ ...context.repo, issue_number: number, body });
  return data.html_url;
}

module.exports = { find, pull, comment };
