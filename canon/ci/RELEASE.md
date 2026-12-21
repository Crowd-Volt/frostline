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

**Who can sign, honestly.** Any process on the signing box can ask the metadata service for the identity's token and call
the vault directly, bypassing every check in `release_cut.py`. The key is safe from theft, because it cannot be exported and
every signature is in the vault's audit log. It is not behind a human gate. To add one, either move the role to a VM that
runs nothing else, or grant it for one release and remove it right after.

## One release, step by step

1. **Claim the version.** Open a pull request that writes the release claim for the commit it releases, then merge it:

   ```sh
   python3 canon/darling/core_public.py series-at --release X.Y.Z --private-commit "$(git rev-parse origin/main)"
   ```

   The field keeps its old name (`private_commit`). For a public cut it names the public main commit the claim was written
   on. The kit build reads the claim. `release_cut.py` refuses a kit whose claim is not the `series-at.json` of the commit
   being released.
2. **Build on the box**, from a clean checkout of that commit, in the capped device slice
   ([canon/docs/DEV-BOX.md](../docs/DEV-BOX.md)). [BUILDING.md](../../BUILDING.md) lists the inputs.

   ```sh
   bash canon/stack/kit/build.sh --inputs INPUTS.json --out ASSETS --release X.Y.Z
   mv ASSETS/frostline-kit-canon4.12.tar ASSETS/frostline-kit-X.Y.Z.tar && mv ASSETS/install.sh ASSETS/install-X.Y.Z.sh
   python3 canon/stack/kit/pin_kit.py ASSETS/install-X.Y.Z.sh ASSETS/frostline-kit-X.Y.Z.tar
   ```

   Then add the sample app (`frostline-sample-paritylab-X.Y.Z.tar.gz`, gated by `canon/ci/sample_gate.py`), the Darling
   source tarball and CanvasKit, and write `SHA256SUMS` over every file in `ASSETS`.
3. **Prove it on the box.** Install the kit (`sudo bash ASSETS/install-X.Y.Z.sh --yes`). Run `frostline up settings`, a tap
   and `frostline down` inside the device slice. Then run the release's device checks.
4. **Dry run, then publish:**

   ```sh
   python3 canon/ci/release_cut.py --repo OWNER/NAME --tag vX.Y.Z --commit SHA --assets ASSETS --notes NOTES.md --words WORDS.json
   python3 canon/ci/release_cut.py --repo OWNER/NAME --tag vX.Y.Z --commit SHA --assets ASSETS --notes NOTES.md --words WORDS.json --go
   ```

   `WORDS.json` is the private scrub word list, kept on the box and never committed. The tool refuses if any of these fail:

   - the tag is not `vX.Y.Z`, or the tag or a release of it already exists;
   - the commit is not on `main` in a fresh fetch;
   - `SHA256SUMS` does not list exactly the folder's files, with their digests;
   - there is not exactly one kit and one installer pinned to it, or the sample is missing;
   - the kit's release claim does not match;
   - the scrub gate finds a word in any asset, in the notes or in the title.

   With `--go` it then:

   1. signs `SHA256SUMS` and checks the signature with openssl;
   2. makes a draft prerelease with every asset and `SHA256SUMS.sig`;
   3. compares GitHub's digest of each asset with the bytes it checked;
   4. publishes the draft, which makes the tag;
   5. reads the release back.

   If the read-back is wrong, it moves the release back to draft.

## What changed from the private release path

Until 12-21 a release went through three steps:

1. A lab canary built and proved a commit of the private repository.
2. `release.py promote` signed it and published it there.
3. `release_public.sh` copied the signed release to this repository, tagged on an export of that commit.

Now there is one repository, one build on the signing box, and one publish. Both the export and the copy step are gone. The
lab canary's stages (board, native gates, chain) are not part of this tool yet. Until they are, step 3 is where a release is
proven, and the PR states what it ran.
