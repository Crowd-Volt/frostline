# Cutting a release from public main

A release of this repository is built from a commit of its `main` on the signing box and published there. No other
repository is involved. Nothing is copied from anywhere first. Two tools take part:

- `canon/ci/release_cut.py` checks the release and publishes it. Without `--go`, it runs every check and changes nothing.
- `canon/ci/release_sign.py` signs `SHA256SUMS` with the release key, which never leaves Azure Key Vault.

## The signing box

The box that signs is a VM whose managed identity holds **Key Vault Crypto User** on the release key alone. No other
identity or person holds that role. The vault's name is the box's own setting, not the repository's:

```sh
export FROSTLINE_RELEASE_VAULT=<the vault's name>       # in the release shell only
python3 canon/ci/release_sign.py check                  # RELEASE KEY OK: the vault key ... is canon/ci/release-key.pub
```

`check` signs nothing. It reads the vault's public key and compares it with the committed `canon/ci/release-key.pub`. The
token comes from the VM's instance metadata service, so no credential is stored anywhere, and on any other machine the
vault refuses. The signature is ES256 over the SHA-256 of `SHA256SUMS`, written in DER. Users check it with
`openssl dgst -sha256 -verify release-key.pub -signature SHA256SUMS.sig SHA256SUMS`.

**Who can sign.** The vault gives a token to whatever reaches the VM's instance metadata service, and a process holding that
token can call the vault directly, without any check in `release_cut.py`. The key cannot be stolen, because it cannot be
exported and every signature is in the vault's audit log. What limits who can sign is who can reach the metadata service.

A precondition of every release: the box's metadata guard is installed and active. `/etc/imds-guard.nft` is loaded by the
systemd unit `imds-guard.service`. It lets only uid 0 reach `169.254.169.254` and refuses traffic forwarded from containers
and from the device slice. It was measured on the box: an ordinary user got no answer, root got 200, a Docker container got
no answer and the device slice got no answer. Check it before a release:

```sh
systemctl is-active imds-guard.service     # active
```

What the guard does not cover:

- **Any account that can become root** (sudo, or membership of a group that grants it) can sign. The signers are exactly the
  box's sudo-capable accounts, plus root's own services.
- **Any `az login` whose identity has rights on the key** (Key Vault Crypto User or more on it, or a role that can grant
  that) can sign from anywhere, without the metadata service. The guard does nothing about it. Keep the key's role
  assignments to the box's managed identity alone, and check them before a release.

To narrow this further, move the role to a VM that runs nothing else, or grant it for one release and remove it right after.

## Before `--go` is unlocked

`release_cut.py --go` refuses outright unless `FROSTLINE_RELEASE_GO_UNLOCKED=1` is set. Do not set it until all of these
exist. Each one blocks a release. They are not caveats:

1. **`release_check.py`, ported.** The private release path's checks of the kit (its release mark, its core record and the
   series it was built from) run on the assets before signing, and refuse in the same way.
2. **A proof receipt.** Step 3 below writes a receipt of what ran on the box. `release_cut.py` reads it and refuses unless
   the receipt's recorded `SHA256SUMS` digest equals the bytes being signed.
3. **The input pins.** `release_cut.py` refuses unless the kit core's `input_pins` equal the pins this repository holds at
   the commit being released.

`--expect-sums DIGEST` already exists. `--go` requires it, and `release_cut.py` refuses unless the sha256 of the
`SHA256SUMS` it checked is that digest. The operator retypes it from the dry run's output, so it is not pasted from
the same process that signs.

## One release, step by step

1. **Claim the version.** Open a pull request that writes the release claim for the commit it releases, then merge it:

   ```sh
   python3 canon/darling/core_public.py series-at --release X.Y.Z --private-commit "$(git rev-parse origin/main)"
   ```

   The field keeps its old name (`private_commit`). For a public cut it names the public main commit the claim was written
   on. The kit build reads the claim. `release_cut.py` refuses a kit whose claim is not the `series-at.json` of the commit
   being released.
2. **Build on the box**, from a clean checkout of that commit (nothing changed or untracked: `build.sh --release` refuses
   anything else), in the capped device slice
   ([canon/docs/DEV-BOX.md](../docs/DEV-BOX.md)). [BUILDING.md](../../BUILDING.md) lists the inputs.

   ```sh
   bash canon/stack/kit/build.sh --inputs INPUTS.json --out ASSETS --release X.Y.Z
   mv ASSETS/frostline-kit-canon4.12.tar ASSETS/frostline-kit-X.Y.Z.tar && mv ASSETS/install.sh ASSETS/install-X.Y.Z.sh
   python3 canon/stack/kit/pin_kit.py ASSETS/install-X.Y.Z.sh ASSETS/frostline-kit-X.Y.Z.tar
   ```

   The kit records the commit it was built from, and that the tree was clean (`stack/KIT-RELEASE.json`: `build_commit`,
   `build_tree_clean`). A release kit is an uncompressed `.tar`; do not pass `--zstd`. Then add the sample app
   (`frostline-sample-paritylab-X.Y.Z.tar.gz`), the Darling source tarball and CanvasKit, and write `SHA256SUMS` over every
   file in `ASSETS`. This repository has no gate for the sample app yet, so check it by hand in step 3.
3. **Prove it on the box.** Install the kit (`sudo bash ASSETS/install-X.Y.Z.sh --yes`). Run `frostline up settings`, a tap
   and `frostline down` inside the device slice. Then run the release's device checks.
4. **Dry run, then publish.** Run both from a clean checkout of the commit being released:

   ```sh
   python3 canon/ci/release_cut.py --repo OWNER/NAME --tag vX.Y.Z --commit SHA --assets ASSETS --notes NOTES.md --words WORDS.json
   python3 canon/ci/release_cut.py --repo OWNER/NAME --tag vX.Y.Z --commit SHA --assets ASSETS --notes NOTES.md --words WORDS.json \
       --expect-sums DIGEST --go
   ```

   `WORDS.json` is the private scrub word list, kept on the box and never committed. The dry run prints the sha256 of
   `SHA256SUMS`. Retype it as `DIGEST`. `--go` is locked (see "Before `--go` is unlocked"). The tool copies `ASSETS` once into
   a fresh 0700 folder, and every check, the signature and the upload read that copy. It refuses if any of these fail:

   - `gh`, `git` and `openssl` are not at `/usr/bin`, or `GH_HOST` or `GH_REPO` is set. The tools run with those variables,
     `GIT_*` and proxy variables removed;
   - `OWNER/NAME` is not the repository whose numeric id the tool pins, or it is a fork, or it is not public;
   - the tag is not `vX.Y.Z`, or the tag or a release of it exists, or GitHub does not answer an explicit Not Found;
   - the commit is not on `main` in a fresh fetch;
   - the checkout is not that commit, or it has changed or untracked files, or its `release-key.pub` is not the one on `main`;
   - `SHA256SUMS` does not list exactly the folder's files, with their digests, or its own sha256 is not `--expect-sums`;
   - there is not exactly one kit `frostline-kit-X.Y.Z.tar` and one installer pinned to it, or the sample is missing;
   - the kit's release claim does not match `series-at.json` at the commit, its `series_at` is not the commit, or its build
     record does not name the commit and a clean tree;
   - the scrub gate finds a word in any asset, in the notes or in the title.

   With `--go` it then:

   1. signs exactly the `SHA256SUMS` bytes it checked, and checks the signature with openssl;
   2. makes a draft prerelease with every asset and `SHA256SUMS.sig`;
   3. compares GitHub's digest of each asset with the bytes it checked;
   4. checks again that the tag does not exist, then publishes the draft, which makes the tag;
   5. reads the release back.

   If the read-back is wrong, it moves the release back to draft. If that fails too, it says the release is still public,
   and someone must take it down by hand.

## What changed from the private release path

Until 12-21 a release went through three steps:

1. A lab canary built and proved a commit of the private repository.
2. `release.py promote` signed it and published it there.
3. `release_public.sh` copied the signed release to this repository, tagged on an export of that commit.

Now there is one repository, one build on the signing box, and one publish. Both the export and the copy step are gone. The
lab canary's stages (board, native gates, chain) are not part of this tool yet. Until they are, step 3 is where a release is
proven, and the PR states what it ran.
