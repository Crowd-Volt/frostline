# Cutting a release from public main

> **Agents, read this before any command on this page.** The GitHub login on the build machine is the maintainer's own.
> An approval given with it from there proves nothing about a person. No agent ever approves a release run, starts one
> without the word of the person who owns the release, or changes the rules of the `release` environment.

A release of this repository is built from a commit of its `main` on the box. The box checks it and uploads it as an
unsigned draft. A GitHub Actions workflow then checks the draft again, signs it and publishes it. No other repository is
involved, and the box holds no right to sign.

| Tool | Where it runs | What it does |
| --- | --- | --- |
| `canon/ci/release_cut.py` | the box, as the release user | runs every check; with `--go`, uploads an **unsigned draft** |
| `canon/darling/pack_source.py` | the box | packs the source of the Darling core and names it in the kit |
| `canon/ci/release_proof.py` | the box | puts the results of the checks into one receipt; it runs no check |
| `.github/workflows/release-sign.yml` → `canon/ci/release_publish.py` | GitHub Actions, `release` environment | checks the draft again from scratch, signs `SHA256SUMS` last, publishes, reads back |
| `canon/ci/release_checks.py` | both | the shared checks |
| `canon/ci/release_sign.py` | the workflow | asks Azure Key Vault for the signature; `check` compares the vault key with `release-key.pub` |

The signature is ES256 over the SHA-256 of `SHA256SUMS`, written in DER. Users check it with
`openssl dgst -sha256 -verify release-key.pub -signature SHA256SUMS.sig SHA256SUMS`.

## Two numbers

A release has two numbers, and they are not the same:

- **The tag**, `vX.Y.Z`, is the version people read: v0.2.0, then v0.3.0.
- **The kit's number** is in the names of the files: `frostline-kit-canon4.38.48.tar`, `install-canon4.38.48.sh`,
  `frostline-sample-paritylab-canon4.38.48.tar.gz`. The next kit is 4.38.49, whatever the tag says.

The installer reads its number out of its own file name. An installed Frostline compares it with its own number, and
refuses a lower one as an older release. The kits before v0.1.0 already had numbers from 4 on. So a kit named after the
tag, `canon0.3.0`, would be older than the 4.38.48 that everybody has: no one could update to it, and the release could
not be repaired afterwards.

That is why the kit's number only ever goes up. It is the `release` in `canon/darling/series-at.json` (step 1). Both tools
read it from the commit, demand it in every file name and every identity file of the kit, and refuse a release whose
number is not above the highest one published so far.

## Who runs what

**On the box: the release user.** This is an ordinary account (uid is not 0) that owns its own fresh clone of the
repository. It is not a root-owned checkout: run as the user, git refuses a root-owned checkout ("dubious ownership").
`release_cut.py` refuses to run as root, and root's `gh` is not signed in anyway. The user's `gh` is signed in as a
maintainer with write access to the repository, either through `gh auth login` (credentials in `~/.config/gh`) or
through `GH_TOKEN` exported in the release shell.

```sh
git clone https://github.com/<owner>/<repo>.git ~/release-<X.Y.Z> && cd ~/release-<X.Y.Z> && git checkout <commit>
python3 canon/ci/release_cut.py ...          # re-executes itself as /usr/bin/python3 -I -B
```

The tool refuses to start if any of these are set: `LD_*`, `PYTHON*`, `SSL_*`, `OPENSSL_*`, `GH_CONFIG_DIR`,
`GH_ENTERPRISE_TOKEN`, `GH_HOST`, `GH_REPO`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` and `XDG_CONFIG_HOME`. Each one changes
which code, trust anchors or account a tool would use. The tool runs `/usr/bin/git`, `/usr/bin/gh`,
`/usr/bin/openssl` and `/usr/bin/python3` with an environment built from an allowlist: `PATH=/usr/bin:/bin`, `HOME`,
`LANG`, and `GH_TOKEN` when it is set. git runs without system or user config, without fsmonitor and without hooks.

**In GitHub: the release environment.** Somebody starts the `release-sign` workflow from `main`. Before the job runs, the
`release` environment's required reviewer approves it. Only a job in that environment can act as the Azure identity that
may sign. No tool here asks who started the run or who approved it. Two forms work, and the environment's rule
`prevent_self_review` must fit the one in use:

- **One person does both**, in the browser: starts the run and approves it. `prevent_self_review` is `false`.
- **Another account starts it**, and the reviewer approves it in the browser. `prevent_self_review` can be `true`.

A run started with the login of the build machine counts as started by the owner of that login. With
`prevent_self_review` set, that person cannot approve it. In either form the approval is the one step that a person has to
do themselves, in the browser. An approval sent with a login that agents can use is not one.

## Signing: GitHub OIDC to Azure Key Vault

The release key is an ECDSA P-256 key in a Premium vault's HSM. It cannot be exported, and every signature is in the
vault's audit log. One Azure identity may sign, a user-assigned managed identity with these properties:

- it holds **Key Vault Crypto User** on the release key alone, and no other role on the vault or above it;
- its only credential is a federated credential whose subject is exactly `repo:<owner>/<repo>:environment:release`, with
  this repository's owner and name. No client secret exists.

So a signature needs a run of this repository's `release-sign` workflow that the `release` environment admitted. The box's
VM identity has no role on the key; root removed it on 12-21.

The Azure side, for an owner to run after review. Every `<...>` is a placeholder:

```sh
sub=<subscription-id>; rg=<resource-group>; id=<identity-name>
az identity create --subscription "$sub" -g "$rg" -n "$id" -l <location>
az identity federated-credential create --subscription "$sub" -g "$rg" --identity-name "$id" -n github-release-environment \
  --issuer https://token.actions.githubusercontent.com \
  --subject 'repo:<owner>/<repo>:environment:release' \
  --audiences api://AzureADTokenExchange
principal=$(az identity show --subscription "$sub" -g "$rg" -n "$id" --query principalId -o tsv)
key_scope="$(az keyvault show --subscription "$sub" -n <vault-name> --query id -o tsv)/keys/<key-name>"
az role assignment create --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
  --role "Key Vault Crypto User" --scope "$key_scope"

# check: the key's crypto roles, inherited ones included, are this identity's alone
az role assignment list --scope "$key_scope" --include-inherited --query "[].{who:principalId, role:roleDefinitionName, at:scope}" -o table
# check: the VM identity holds nothing on the vault
az role assignment list --assignee <vm-identity-object-id> --all --query "[?contains(scope, '<vault-name>')]" -o table   # empty
```

The subject must equal the `sub` claim of the run's token **byte for byte**, and Azure compares it with case. The owner
and name are spelt in the claim as GitHub spells them, so confirm the case from a run before relying on the credential. A
mismatch fails closed: Azure refuses the login and nothing is signed.

The GitHub side, for a repository admin. The `release` environment admits `main` only. Fill in `prevent_self_review` for
the form in use ("Who runs what"):

```sh
repo=<owner>/<repo>
gh api -X PUT "repos/$repo/environments/release" --input - <<'JSON'
{"prevent_self_review": <true or false>, "reviewers": [{"type": "User", "id": <reviewer-user-id>}],
 "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
gh api -X POST "repos/$repo/environments/release/deployment-branch-policies" -f name=main -f type=branch
gh secret set AZURE_CLIENT_ID --env release -R "$repo"        # az identity show ... --query clientId -o tsv
gh secret set AZURE_TENANT_ID --env release -R "$repo"
gh secret set AZURE_SUBSCRIPTION_ID --env release -R "$repo"
gh secret set RELEASE_SCRUB_WORDS --env release -R "$repo" < <private word list file>
gh variable set FROSTLINE_RELEASE_VAULT --env release -R "$repo" --body <vault-name>
```

**Who can sign, then.** These are the only paths to a signature:

- a `release-sign` run on `main` that the reviewer approves;
- anyone who can change that: a repository admin can change the environment's rules or approve for the reviewer, and the
  login on the build machine is an admin's (see the first lines of this page). A change to the workflow reaches `main` only
  through a reviewed pull request;
- an Azure principal that can create role assignments on the vault.

The workflow's job has `id-token: write` and `contents: write`, and nothing else. Its actions are pinned by commit.
`export.py` check 6 allows those two write permissions in `release-sign.yml` alone, and only while it runs on
`workflow_dispatch` alone, as one job, in the `release` environment.

## The box's metadata guard (defence in depth)

The box no longer signs, but its VM identity may hold other rights, so the guard stays. `/etc/imds-guard.nft` lets only
uid 0 reach `169.254.169.254`. Measured on the box: an ordinary user got no answer, and neither did a container on Docker's
default bridge network or the device slice. Root got 200. The guard does **not** stop these, which all reach the metadata
service as the VM identity:

- `docker run --network host` (any member of the docker group);
- passwordless sudo;
- the LXC host and sibling containers.

Check the table itself, not the unit's state. `/etc/nftables.conf` starts with `flush ruleset`, so any reload of
`nftables.service` empties the guard while its unit still reads active:

```sh
sudo nft list table inet imds_guard     # the table and its rules, not "No such file or directory"
```

## Before a release is unlocked

Two locks hold, and both must open:

- **The code lock.** `release_checks.LOCKED` names what is missing. While it is set, `release_cut.py --go` and the
  workflow both refuse. Opening it is a reviewed pull request that sets it to `None`.
- **The box lock.** `release_cut.py --go` also refuses unless `FROSTLINE_RELEASE_GO_UNLOCKED=1` is set in the release shell.

Before the first release, both of these must be done. They are not caveats:

1. **The review of these tools.** The code lock stays until the person who owns the release has read them.
2. **The Azure and GitHub setup above.** The first signing run checks it end to end. If the vault key is not
   `release-key.pub`, openssl refuses the signature and nothing is uploaded.

## What a release has to pass

The tools check the files themselves: the kit's number, its contents, its claim, its core's patches and inputs, its
source archive, private words, the signature. What they cannot check is that the kit works. That is this table. Each row is
run by its own script on the machine it needs, on **the files of the release** and not on an earlier build:

| Row | What has to work |
| --- | --- |
| `first-install` | the install line on an empty machine |
| `update-little-room` | an update from the last release with too little room: it says so and changes nothing |
| `update-much-room` | an update from the last release with room |
| `update-while-in-use` | the same while somebody starts a device |
| `rollback` | back to the last release after the update |
| `settings` | `frostline up settings`, a tap, `frostline down` |
| `react-native` | a React Native app starts and answers taps |
| `https-page` | a web page over HTTPS, in many starts |
| `xctest` | a logic, a hosted and a UI test through `frostline test xctest` |
| `prebuilt-fit` | every prebuilt part of the kit fits the sources beside it |

`release_proof.py` puts the results into `PROOF-RECEIPT.json` (step 3). It refuses a row that is missing, failed, or ran on
other files. Without the receipt, `release_cut.py --go` and the workflow both refuse. The receipt is uploaded with the
draft and published with the release, so its commands name no machine, person or home folder. `SHA256SUMS` cannot list it,
because the receipt names the digest of `SHA256SUMS`.

The receipt says what somebody ran. It is not proof against somebody who writes a false row.

## One release, step by step

1. **Claim the number.** Open a pull request that writes the kit's next number, and nothing else, then merge it:

   ```sh
   python3 canon/darling/core_public.py series-at --release 4.38.49 --private-commit "$(git rev-parse origin/main)"
   ```

   This is the kit's number, not the tag's version ("Two numbers"). `private_commit` keeps its old name: for a public
   release it names the commit of `main` the claim was written on. The record pins every core patch and the scripts that
   build the core. If one of them changes on `main` afterwards, the core build refuses the old claim: write a new one.
2. **Build on the box**, from a clean checkout of the commit to release, in the capped device slice
   ([canon/docs/DEV-BOX.md](../docs/DEV-BOX.md)). Put `ASSETS` outside the checkout. [BUILDING.md](../../BUILDING.md)
   section 5 has the commands for the core and lists the inputs. A release needs two inputs more than its example names:

   - `download=DIR`: the folders `layouts/` and `manifests/` that let a new machine fetch the iOS runtime from Apple. They are
     not in the repository. Take them from the last release's kit (`stack/setup/`), as long as the iOS version is the
     same. Without this input the builder makes a kit that cannot download the runtime, and the tools here refuse it.
   - `record=DIR`: the recorded launches ("**`--bootstrap`.**" in BUILDING.md section 5).

   ```sh
   # after core_public.py compose, build and record, and before anything in CORE is removed
   python3 canon/darling/pack_source.py --core CORE --assets ASSETS
   bash canon/stack/kit/build.sh --inputs INPUTS.json --out ASSETS --release X.Y.Z      # the kit's number
   mv ASSETS/frostline-kit-canon4.12.tar ASSETS/frostline-kit-canonX.Y.Z.tar
   mv ASSETS/install.sh ASSETS/install-canonX.Y.Z.sh
   python3 canon/stack/kit/pin_kit.py ASSETS/install-canonX.Y.Z.sh ASSETS/frostline-kit-canonX.Y.Z.tar
   ```

   The source archive comes first, because the kit names it with its sha256 (`stack/SOURCE-OFFER.json`). `pack_source.py`
   refuses when the checkout is not the one the core was built from.

   `build.sh --release` refuses unless the checkout is clean (nothing changed or untracked). It checks again after the
   seal and after the kit is built. `make_kit412.py` checks the tree itself before it writes the kit's build record
   (`stack/KIT-RELEASE.json`: `build_commit`, `build_tree_clean`), so the environment alone never makes a kit "clean". A
   release kit is an uncompressed `.tar`; do not pass `--zstd`. Then add the sample app
   (`frostline-sample-paritylab-canonX.Y.Z.tar.gz`) and CanvasKit, and write `SHA256SUMS` over every file in `ASSETS`.
3. **Prove it.** Run the table ("What a release has to pass") on these files, and write one object for each row into
   `ROWS.json`, as `release_proof.py --help` describes it. Then:

   ```sh
   python3 canon/ci/release_proof.py --commit SHA --assets ASSETS --rows ROWS.json
   ```

   It writes `ASSETS/PROOF-RECEIPT.json`, or says which row does not hold.
4. **Dry run, then upload the draft**, as the release user, from the clean clone:

   ```sh
   python3 canon/ci/release_cut.py --repo <owner>/<repo> --tag vX.Y.Z --commit SHA --assets ASSETS --notes NOTES.md --words WORDS.json
   python3 canon/ci/release_cut.py --repo <owner>/<repo> --tag vX.Y.Z --commit SHA --assets ASSETS --notes NOTES.md --words WORDS.json \
       --expect-sums DIGEST --go
   ```

   `WORDS.json` is the private scrub word list. It is kept on the box and never committed. The dry run prints the sha256 of
   `SHA256SUMS`; retype it as `DIGEST`. The tool copies `ASSETS` once into a fresh 0700 folder, and every check and the
   upload read that copy. Its checks:

   - the interpreter, the user, the environment and the tools, as described under "Who runs what";
   - `<owner>/<repo>` is the repository whose numeric id the tool pins, not a fork, and public;
   - the checkout's own git config sets no `core.fsmonitor`, `core.hooksPath`, `http.*`, `include.*`, `includeIf.*`,
     `alias.*` or `url.*`. This is read before git fetches anything;
   - the commit is on `main` in a fresh fetch, and the checkout's `release-key.pub` is the one `main` has;
   - the checkout is that commit, with nothing changed, untracked or ignored (`git status --porcelain
     --untracked-files=all --ignored`), and no file is marked skip-worktree or assume-unchanged (`git ls-files -v`);
   - the tag is `vX.Y.Z`, and neither the tag nor a release of it exists. Only gh's exact `gh: Not Found (HTTP 404)` counts
     as free;
   - `SHA256SUMS` lists exactly the folder's files (all but itself and the receipt), with their digests, and its own
     sha256 is `--expect-sums`. A `SHA256SUMS.sig` in the folder is refused, and so is anything that is not a regular file;
   - the kit's number, which `series-at.json` at the commit claims, is above every published one ("Two numbers");
   - there is exactly one kit, `frostline-kit-canonX.Y.Z.tar`, one installer pinned to it, and the sample, all three with
     that number;
   - the kit holds only regular files, directories and hard links to a file listed before them. Every member is under
     `./`, with one member per path, also after normalising. The kit is unpacked once, and its content digest is
     recomputed from those files and must equal `KIT-FILES.json`'s list and digest, `core.json`'s and `KIT-VERSION.json`'s.
     Its claim and build record are read from the unpacked tree, and must match `series-at.json` at the commit, name the
     commit, and record a clean tree. All four identity files claim the same number, and none is marked as no release;
   - the kit's core was built from the commit's own patches, in their order, and from its pinned inputs. Both are read from
     the commit with git and compared with what the kit records;
   - the kit can download the iOS runtime by itself (it is no import-only kit);
   - the release ships exactly the source archive the kit names, with its sha256 and size. The archive is the source of this
     core (its commit and patch order), and holds no hash of an Apple file that the core's binaries do not hold;
   - with `--go`, the proof receipt names this commit and this `SHA256SUMS`, and every row of the table passed on them;
   - the scrub gate finds no word in any file, the receipt, the notes or the title.

   With `--go`, it checks the tag again, makes a draft prerelease targeting the commit with every file and the receipt,
   and no signature, and reads the draft back. It prints the digest to give the workflow.
5. **Sign and publish.** This is the step that others see. **No agent approves this run, and none starts it without the word
   of the person who owns the release.** Start the workflow from `main`, in the browser or with this command. Then the
   reviewer approves it, in the browser, in the `release` environment:

   ```sh
   gh workflow run release-sign.yml -R <owner>/<repo> --ref main -f tag=vX.Y.Z -f sums_sha256=DIGEST
   ```

   `release_publish.py` checks the draft again from scratch:

   - the repository is the pinned one, the tag does not exist, and the release is a draft prerelease;
   - the draft targets a full commit on `main`, and has the release's title and no signature;
   - it downloads every file of the draft into a fresh 0700 folder, and GitHub's digest of each must be the bytes;
   - every check of step 4 on the files runs again on them, the kit's number and the receipt included;
   - the scrub runs with the word list from the environment's secret.

   Then, signing last:

   1. it checks the tag free once more;
   2. the vault signs exactly the checked `SHA256SUMS` bytes;
   3. openssl checks the signature against `main`'s `release-key.pub`. A signature that does not verify is a signing
      failure, and it is never uploaded;
   4. it uploads `SHA256SUMS.sig`, reads the draft back, publishes it (which makes the tag at the commit), and reads the
      release back. Following an annotated tag, it reaches the commit. Both times the title and the notes must still be the
      ones it checked. GitHub can be some seconds late: while something is only missing, the tool asks again for up to a
      minute. An answer that is wrong (another digest, commit, title or text) fails at once.

   On any failure from the upload on, the signature is deleted and the release is moved back to draft. If that fails too,
   the last line says so, and someone must take the release down by hand. A run that stops before the upload leaves no
   signature anywhere: the signature exists only in the run's temporary folder.

### After a failed publication

When the run fails after it published, the release is a draft again, but **the tag stays on GitHub**. The last line says
so. (When it says that the tag cannot be read, look at the repository's page of tags: it may have come since.) The next
run is refused, because the tag exists. No tool deletes a public tag: for a moment the release was public, and somebody may
have fetched it. The person who owns the release decides:

- **The files are right** (GitHub was late, or the notes were changed): put the notes right, delete the tag in the browser
  (the repository's page of tags), and start the workflow again with the same draft and the same `DIGEST`. Whoever fetched
  the release has the same bytes.
- **The files are wrong**: leave the tag. Start again at step 1 with the next number for the kit and the next version for
  the tag, so that no number ever means two different files. Delete the draft.

## What changed from the private release path

Until 12-21 a release went through three steps:

1. A lab canary built and proved a commit of the private repository.
2. `release.py promote` signed it and published it there.
3. `release_public.sh` copied the signed release to this repository, tagged on an export of that commit.

Now there is one repository, one build on the box, and one signing run in GitHub Actions. The export and the copy step are
gone, and so is signing on a VM. The lab canary is gone too: the table in "What a release has to pass" is where a release
is proven.
