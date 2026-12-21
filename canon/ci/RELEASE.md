# Cutting a release from public main

A release of this repository is built from a commit of its `main` on the box. The box checks it and uploads it as an
unsigned draft. A GitHub Actions workflow then checks the draft again, signs it and publishes it. No other repository is
involved, and the box holds no right to sign.

| Tool | Where it runs | What it does |
| --- | --- | --- |
| `canon/ci/release_cut.py` | the box, as the release user | runs every check; with `--go`, uploads an **unsigned draft** |
| `canon/ci/release_proof.py` | the box | writes the proof receipt. **For now a stub that refuses.** |
| `.github/workflows/release-sign.yml` → `canon/ci/release_publish.py` | GitHub Actions, `release` environment | checks the draft again from scratch, signs `SHA256SUMS` last, publishes, reads back |
| `canon/ci/release_checks.py` | both | the shared checks |
| `canon/ci/release_sign.py` | the workflow | asks Azure Key Vault for the signature; `check` compares the vault key with `release-key.pub` |

The signature is ES256 over the SHA-256 of `SHA256SUMS`, written in DER. Users check it with
`openssl dgst -sha256 -verify release-key.pub -signature SHA256SUMS.sig SHA256SUMS`.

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

The proof (step 3) installs the kit with `sudo`, so it needs an account that may use sudo. Nothing in the release needs
root after that.

**In GitHub: the release environment.** A maintainer starts the `release-sign` workflow from `main`. Before the job
runs, the `release` environment's required reviewer (the founder) approves it. Only a job in that environment can act as
the Azure identity that may sign.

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

The GitHub side, for a repository admin. The `release` environment admits `main` only, and its reviewer cannot be the
person who started the run:

```sh
repo=<owner>/<repo>
gh api -X PUT "repos/$repo/environments/release" --input - <<'JSON'
{"prevent_self_review": true, "reviewers": [{"type": "User", "id": <reviewer-user-id>}],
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
- anyone who can change that: a repository admin can change the environment's rules, and a change to the workflow reaches
  `main` only through a reviewed pull request;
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

Each of these blocks a release. They are not caveats:

1. **`release_check.py`, ported** (not written yet). The private release path's checks of the kit (its release mark, its core record and the
   series it was built from) must run on the assets, in both tools, and refuse in the same way.
2. **The proof receipt.** `release_proof.py` is a stub: it refuses and writes no receipt. The runner it describes must be
   written and measured on the box first. Without a receipt, `release_cut.py --go` and the workflow both refuse, and so
   does a receipt for another commit, another `SHA256SUMS` or a failed check. The format:

   ```json
   {"format": "frostline-release-proof/1", "commit": "<40 hex>", "sums_sha256": "<64 hex>",
    "time": "YYYY-MM-DDTHH:MM:SSZ", "result": "pass",
    "checks": [{"name": "install", "command": ["..."], "rc": 0, "ok": true},
               {"name": "up-settings", ...}, {"name": "tap", ...}, {"name": "down", ...}]}
   ```

   The receipt is `PROOF-RECEIPT.json` in the assets folder. It is uploaded with the draft and published with the
   release. `SHA256SUMS` cannot list it, because the receipt names the digest of `SHA256SUMS`.
3. **The input pins** (not written yet). Both tools must refuse unless the kit core's `input_pins` equal the pins this repository holds at the
   commit being released.
4. **The Azure and GitHub setup above** (not done yet: root runs it after review). The first signing run checks it end to
   end. If the vault key is not `release-key.pub`, openssl refuses the signature and nothing is uploaded.

## One release, step by step

1. **Claim the version.** Open a pull request that writes the release claim for the commit it releases, then merge it:

   ```sh
   python3 canon/darling/core_public.py series-at --release X.Y.Z --private-commit "$(git rev-parse origin/main)"
   ```

   The field keeps its old name (`private_commit`). For a public cut it names the public main commit the claim was written
   on. The kit build reads the claim, and both tools refuse a kit whose claim is not the `series-at.json` of the commit
   being released.
2. **Build on the box**, from a clean checkout of that commit, in the capped device slice
   ([canon/docs/DEV-BOX.md](../docs/DEV-BOX.md)). Put `ASSETS` outside the checkout. [BUILDING.md](../../BUILDING.md)
   lists the inputs.

   ```sh
   bash canon/stack/kit/build.sh --inputs INPUTS.json --out ASSETS --release X.Y.Z
   mv ASSETS/frostline-kit-canon4.12.tar ASSETS/frostline-kit-X.Y.Z.tar && mv ASSETS/install.sh ASSETS/install-X.Y.Z.sh
   python3 canon/stack/kit/pin_kit.py ASSETS/install-X.Y.Z.sh ASSETS/frostline-kit-X.Y.Z.tar
   ```

   `build.sh --release` refuses unless the checkout is clean (nothing changed or untracked). It checks again after the
   seal and after the kit is built. `make_kit412.py` checks the tree itself before it writes the kit's build record
   (`stack/KIT-RELEASE.json`: `build_commit`, `build_tree_clean`), so the environment alone never makes a kit "clean". A
   release kit is an uncompressed `.tar`; do not pass `--zstd`. Then add the sample app
   (`frostline-sample-paritylab-X.Y.Z.tar.gz`), the Darling source tarball and CanvasKit, and write `SHA256SUMS` over every
   file in `ASSETS`.
3. **Prove it on the box.** `python3 canon/ci/release_proof.py --commit SHA --assets ASSETS` installs the kit, runs
   `frostline up settings`, a tap and `frostline down` in the device slice, and writes `ASSETS/PROOF-RECEIPT.json`.
   (Not yet: the stub refuses. See "Before a release is unlocked".)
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
   - there is exactly one kit, `frostline-kit-X.Y.Z.tar`, one installer pinned to it, and the sample;
   - the kit holds only regular files, directories and hard links to a file listed before them. Every member is under
     `./`, with one member per path, also after normalising. The kit is unpacked once, and its content digest is
     recomputed from those files and must equal `KIT-FILES.json`'s list and digest, `core.json`'s and `KIT-VERSION.json`'s.
     Its claim and build record are read from the unpacked tree, and must match `series-at.json` at the commit, name the
     commit, and record a clean tree;
   - with `--go`, the proof receipt names this commit and this `SHA256SUMS`, and records every check passed;
   - the scrub gate finds no word in any file, the receipt, the notes or the title.

   With `--go`, it checks the tag again, makes a draft prerelease targeting the commit with every file and the receipt,
   and no signature, and reads the draft back. It prints the digest to give the workflow.
5. **Sign and publish.** Start the workflow from `main`, then the reviewer approves it in the `release` environment:

   ```sh
   gh workflow run release-sign.yml -R <owner>/<repo> --ref main -f tag=vX.Y.Z -f sums_sha256=DIGEST
   ```

   `release_publish.py` checks the draft again from scratch:

   - the repository is the pinned one, the tag does not exist, and the release is a draft prerelease;
   - the draft targets a full commit on `main`, and has the release's title and no signature;
   - it downloads every file of the draft into a fresh 0700 folder, and GitHub's digest of each must be the bytes;
   - every check of step 4 runs again on those files: `SHA256SUMS` against `DIGEST`, the kit's members and content
     digest, its claim against the commit, and the receipt;
   - the scrub runs with the word list from the environment's secret.

   Then, signing last:

   1. it checks the tag free once more;
   2. the vault signs exactly the checked `SHA256SUMS` bytes;
   3. openssl checks the signature against `main`'s `release-key.pub`. A signature that does not verify is a signing
      failure, and it is never uploaded;
   4. it uploads `SHA256SUMS.sig`, reads the draft back, publishes it (which makes the tag at the commit), and reads the
      release back. Following an annotated tag, it reaches the commit.

   On any failure from the upload on, the signature is deleted and the release is moved back to draft. If that fails too,
   the last line says so, and someone must take the release down by hand. A run that stops before the upload leaves no
   signature anywhere: the signature exists only in the run's temporary folder.

## What changed from the private release path

Until 12-21 a release went through three steps:

1. A lab canary built and proved a commit of the private repository.
2. `release.py promote` signed it and published it there.
3. `release_public.sh` copied the signed release to this repository, tagged on an export of that commit.

Now there is one repository, one build on the box, and one signing run in GitHub Actions. The export and the copy step are
gone, and so is signing on a VM. The lab canary's stages (board, native gates, chain) are not part of these tools yet.
Until they are, step 3 is where a release is proven, and the PR states what it ran.
