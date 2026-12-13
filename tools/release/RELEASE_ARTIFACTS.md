# Native release artifacts

The installer workflow builds one final x86-64 NSIS, DEB and RPM per run. It hashes and stages each package before building the synthetic prior-version fixture. Fresh install, CPU setup, synthetic render and playback, shutdown, native upgrade, offline recovery and uninstall use the staged files. The Windows gate includes matching and changed Python pins, refusal of an external junction, and removal with old uv aliases. The offline fixture invokes only the retained package and local recovery interpreter. For client acceptance disconnect the VM during recovery to verify the same procedure without network access.

The three canonical asset names and optional release-body comment are defined in [the update metadata contract](upgrade/README.md#app-release-metadata-for-publication). The old CLI release tool refuses desktop release versions starting at 2.0.0. The release owner retains the tag, release PR review, and publication steps.

## Trust and acquisition

- Pull requests and ordinary dispatches run the installer checks with read-only permissions and keep binaries on the runner
- Use a push from a reviewed merge onto protected `worktree-m16b-installer-release` or protected `worktree-mr-release-review` for private acceptance. The workflow checks the protected ref and exact commit and runs the installer checks. Each tested package is sealed for the pinned recipient before upload, even when its matching source is publicly available. Download the ciphertext from that exact run after the installer checks pass. Match the run ref, commit and attempt against the decrypted `provenance.json` before handing it to the kit verifier
- After the workflow is on the default branch, the protected default branch can opt in to staging with `stage_release`. The stable tag path requires a protected tag matching `VERSION` and tag commit ancestry on the default branch. Only these two release modes can attest. The attestation job runs after all three installers pass, with OIDC and attestation permissions confined to that job
- GitHub Actions artifacts in a public repository are downloadable by signed-in users with repository read access. Plaintext uploads require an owner-controlled release run and successful HTTPS verification of the matching source archive. The owner publishes the app from the stable tag run
- Keep a single successful run attempt together. Use **Re-run all jobs** if needed. A partially rerun attempt cannot assemble a candidate release from different attempts

GitHub requires the workflow on the default branch for manual dispatch. The protected milestone push supports sealed candidate transfer before then. [Event rules](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch) · [Artifact access](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)

For a private local candidate, use a disposable x64 Windows build VM with Git, PowerShell 7, Node 22, Python from `.python-version`, rustup and the MSVC desktop C++ tools. Check out the reviewed commit cleanly and run from the checkout root:

```powershell
$transfer = Join-Path $env:TEMP 'betasuite-installer-transfer'
./tools/release/installer_ci_windows_build.ps1 $transfer
```

Run `installer_ci_windows_smoke.ps1` from the transfer directory against the same transfer directory in a fresh Windows VM/snapshot without the build checkout or an existing profile. The fixture requires the same Python and its launcher on PATH. Keep the transfer storage private and controlled by the build operator. Record the reviewed commit, tree, package SHA-256 and size, FFmpeg archive SHA-256, installed shell SHA-256, Windows build environment and smoke result. The local manifest is an audit record. Hosted release authenticity is verified with the repository's signed workflow attestation.

## Sealed pre-main transfer

The protected milestone push stages encrypted NSIS, DEB and RPM candidates. Commit the temporary **public certificate only** at `tools/release/candidate-recipient.pem` and its SHA-256 over DER bytes as `sealed_candidate_recipient_sha256` in the source-review record. Use a short-lived RSA certificate without personal metadata. The recipient controls and retains the private key outside the repository and CI. Remove the public certificate and pin after the candidate run.

Each protected milestone job verifies the exact package and its reviewed source binding. With the pinned recipient certificate it seals the package, checksums and provenance using OpenSSL CMS with AES-256-GCM and RSA-OAEP SHA-256. The Windows archive also carries the unsigned shell and installer smoke record. GitHub receives only ciphertext in the corresponding `sealed-{nsis,deb,rpm}-ATTEMPT` artifact. The recipient can verify the matching source with the reviewed local ZIP for offline acceptance.

Download the ciphertext from the expected protected branch run. Match its run, ref, commit and attempt, then decrypt on the private host. Abort on any OpenSSL error. The authenticated encryption protects the payload against changes. Trust in the build comes from selecting the protected workflow run and verifying its recorded commit and package digest. Set `RUN_REF` to the exact full ref from that run (`refs/heads/worktree-m16b-installer-release` or `refs/heads/worktree-mr-release-review`).

```sh
openssl cms -decrypt -binary -inform DER -in windows-candidate.cms \
  -recip PUBLIC_CERT.pem -inkey PRIVATE_KEY.pem -out candidate.zip
python3 -m zipfile -e candidate.zip CANDIDATE_DIRECTORY
python3 tools/release/release_artifacts.py usb CANDIDATE_DIRECTORY USB_DIRECTORY \
  --commit COMMIT --ref "$RUN_REF" --source-bundle VERIFIED_WINDOWS_SOURCE.zip
```

Use a fresh private directory for decryption and keep the verified source ZIP with the private transfer evidence. For either Linux package, select that format with `release_artifacts.py verify KIND CANDIDATE_DIRECTORY --commit COMMIT --ref "$RUN_REF" --source-bundle VERIFIED_LINUX_SOURCE.zip` before the private Kubuntu or Fedora checks.

## Windows USB acceptance

Stage the checked package and verifier from the decrypted protected-branch candidate or the checked private build. Use the reviewed checkout and the exact commit. For offline transfer, pass `--source-bundle PATH` with the verified Windows archive. The tool checks the archive against its independently reviewed digest. Keep the source archive available to the private candidate recipient. Omitting the local path fetches the reviewed source over HTTPS.

```sh
python3 tools/release/release_artifacts.py usb CANDIDATE_DIRECTORY USB_DIRECTORY --commit COMMIT
```

The command verifies the complete NSIS file, the smoke report's two unsigned binaries, and the corresponding source archive before copying. Repeating it with identical bytes checks the same candidate on the destination. The USB contains its verifier and manifests and needs no other project files at walkthrough time.

For the clean Windows client walkthrough:

1. Start a clean Windows 10 or 11 x64 VM or clean account with default Defender real-time protection and SmartScreen settings. Use PowerShell 7 to run `windows_candidate_check.ps1` from the kit
2. Open the script's local, Internet-zone-marked installer in Explorer. Record the exact dialog title and publisher text, or record that no dialog appeared. Record SmartScreen warnings and Defender detections or quarantines separately. Keep the original installer bytes for every subsequent check
3. Complete ordinary first run and render and play a short synthetic H.264 clip. A local FFmpeg can generate the clip with `ffmpeg -f lavfi -i testsrc2=size=320x240:rate=24 -frames:v 24 -c:v libx264 -pix_fmt yuv420p sample.mp4`. Check normal shutdown and the absence of a watchdog action
4. Record the installed shell, uv and managed Python digests and any blocks or quarantines. The script records Authenticode using `Get-AuthenticodeSignature`. `NotSigned` is the expected state for the first candidate; a Defender or SmartScreen decision is a separate observation
5. Return the transcript via the private evidence route. Run the offline recovery walkthrough using the preserved matching previous package and checksum when exercising an update. The synthetic prior-version package is a fixture for CI and makes no public compatibility promise

The approved Windows distribution route is unsigned. The current workflow asserts that both the installer and the installed shell are unsigned.

## Scan reporting and network inventory

Use hash lookup from a trusted operator environment with `VT_API_KEY` already set. Run once for the exact installer and each exact installed shell, uv and Python executable, using `--sha256` when only a recorded digest is available. The command sends only the hash. It stores counts, scan time when returned and engine names that flagged the file. Keep the report with the acceptance evidence.

```sh
python3 tools/release/virustotal_report.py --file PACKAGE --output scan.json
```

Compare with the saved M0c result of 3 malicious / 71 verdicts. Count malicious, suspicious, harmless and undetected as verdicts, and report failures, timeouts and unsupported types separately. Zero malicious results in a returned report, an unknown hash, an empty analysis, missing credentials, an API error and zero engine verdicts are distinct outcomes. Engine sets and results can change on a later lookup. Exit status 2 means the command produced a report without usable verdicts. File submission and false-positive reporting require separate approval after source coverage, run trust and exact hashes are verified. No CI secret or automatic submission is used. [File report endpoint](https://docs.virustotal.com/reference/file-info) · [File upload endpoint](https://docs.virustotal.com/reference/files-scan)

| Activity | Endpoint and data |
| --- | --- |
| Version check | `api.github.com/repos/OWNER/REPO/releases?per_page=100`, one public metadata request on demand or opt-in launch |
| App package and source | `github.com/OWNER/REPO/releases/`, reviewed source HTTPS URL, and observed GitHub asset redirect `release-assets.githubusercontent.com` |
| CI artifact download and attestation | `api.github.com` Actions and repository attestations endpoints, GitHub artifact download service, GitHub Actions OIDC and Sigstore for provenance |
| First run | `github.com/astral-sh/uv/releases/`, `github.com/astral-sh/python-build-standalone/releases/`, their asset redirects, configured Python package indexes and wheel hosts, and project model release assets. Default Python indexes use `pypi.org` and `files.pythonhosted.org`, with the PyTorch wheel host used when selected by the runtime requirements |
| Native prerequisites | Ubuntu/Kubuntu APT sources and Fedora DNF repositories from the target system; Fedora OpenH264 repository as enabled on the target; Windows WebView2 system runtime or its Microsoft bootstrap distribution |
| VirusTotal tooling | `GET https://www.virustotal.com/api/v3/files/SHA256` with credential in a request header; no redirects followed |
| Clean client checks | Defender and SmartScreen may contact Microsoft using OS policy; capture actual OS outcomes and final redirect hosts in acceptance evidence |

Build-time tooling also uses GitHub Actions and upstream installer tools, the npm and Cargo registries, the pinned Rust distribution, package image registries and the pinned FFmpeg archive release. Container base digest, application dependency lock digests and observed tool versions are recorded in provenance. OS package repositories, the hosted image/tool cache and some installer tools can change between runs. The workflow preserves the exact tested output and does not claim a bit-for-bit app rebuild.

## Preparing publication

For each desktop app release, complete the Windows checklist before publication.

- [ ] Run the [clean Windows walkthrough](#windows-usb-acceptance) on the exact NSIS `.exe` intended for the release. Record its SHA-256, the installed shell's SHA-256 and Authenticode status for both. Verify that Defender real-time protection is on and record any detections, quarantines or SmartScreen warnings or blocks. Stop and investigate a detection, a block or any unexpected security warning
- [ ] Add a Windows callout to `NOTES_FILE`. State the signing status and report the exact dialog title and publisher text observed on the clean client, or say that no prompt appeared. Use only observations tied to the release installer's SHA-256. Link to the desktop setup guide for the release tag
- [ ] Review the generated release notes and make sure `SHA256SUMS` lists the installer under its exact public asset name with the same SHA-256 recorded in the clean-client check. Include both the notes and `SHA256SUMS` on the official app release page
- [ ] Put matching FFmpeg source links next to the app downloads. Link NSIS to [Windows x64 corresponding source](https://github.com/privategomer/BetaSuite/releases/download/ffmpeg-8.0.1-betasuite-1/ffmpeg-8.0.1-windows-x64-corresponding-source.zip) and DEB and RPM to [Linux x86-64 corresponding source](https://github.com/privategomer/BetaSuite/releases/download/ffmpeg-8.0.1-betasuite-1/ffmpeg-8.0.1-linux-x64-betasuite-1-source.zip). Confirm the links and SHA-256 values against the release's attested source records
- [ ] Ensure the stable app release tag contains `.github/workflows/security-policy.yml`, then manually publish the complete release. The `published` event uses the tagged ref, so an older tag without the workflow will not start this refresh. The job checks out current protected default for its policy code, skips prereleases and dependency releases, and opens an ordinary PR for any change to the marked table in [`SECURITY.md`](../../SECURITY.md). If the tag lacks the workflow or no event run appears, use **Run workflow** on protected default for an inventory refresh
- [ ] Review and merge the policy PR through the protected default-branch process. If GitHub holds checks on a bot-created PR pending workflow approval, a user with write access selects **Approve workflows to run** in the merge box. If PR creation is blocked, download the `security-policy-refresh` artifact, apply `security-policy.patch` on a branch from the protected default branch, and open a normal PR. Use **Run workflow** on the protected default branch to retry a failed refresh. Reruns with no table change create no commit or PR

Suggested release-page callout for an unsigned installer. Replace the
bracketed text with the exact-candidate result and link before publication.

> **Windows installer.** This installer is unsigned. In a clean Windows
> test of this exact installer, [give the dialog title and publisher text,
> or state that no prompt appeared]. Prompts can vary by Windows version
> and policy. An unknown publisher means Windows could not verify the
> publisher. Antivirus detections are separate. Verify the installer
> against `SHA256SUMS` on this page using [link to the desktop setup guide].
> Stop on a hash mismatch, security block, or antivirus detection. Keep
> Defender enabled.

Download the three `release-*-ATTEMPT` artifacts from the successful stable tag run, including their directories, and use a current GitHub CLI authenticated for attestation verification:

```sh
python3 tools/release/release_artifacts.py prepare DOWNLOAD_DIRECTORY READY_DIRECTORY \
  --repo OWNER/REPO --run RUN_ID --attempt ATTEMPT --version VERSION --commit COMMIT \
  --notes NOTES_FILE
```

Optionally pass `--impact IMPACT_JSON` to generate the update comment. This command checks the release tag, commit, workflow identity, hosted runner attestations, all three package digests, build manifests and source records. It assembles the release body and checksum and provenance files locally. Review malware and clean client evidence, source availability and upgrade measurements before publishing the staged package bytes manually. Check GitHub's uploaded asset names, sizes and `sha256:` digests against the staged set. [Attestation verification](https://cli.github.com/manual/gh_attestation_verify)

The policy workflow listens for GitHub's `published` release event and also supports a manual retry from the protected default branch. Release events use the tagged commit and ref, and GitHub requires the workflow file to be present at the event's associated ref. This workflow explicitly checks out current protected default for policy code. It runs only when the triggering payload is a complete stable BetaSuite app release. Dependency and prerelease publications are summarized as skipped. The workflow uses a serialized run group and narrowly declared contents and pull-request permissions. It pushes table updates to its automation-owned source branch and opens an ordinary PR against the protected default branch. The release owner continues to publish stable app releases manually. A `GITHUB_TOKEN`-created PR can hold its checks in the existing **Approve workflows to run** review step. See [release event behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#release), [workflow behavior](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflows), and [workflow dispatch rules](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow#triggering-a-workflow-from-a-workflow).

## FFmpeg corresponding source

FFmpeg and ffprobe are separate programs invoked by the application and bundled as executables. GPLv3 §5 describes aggregation of separate works. GPLv3 §1 covers the preferred form for modifying the covered work, including source and scripts used to generate, install and run it, and distinguishes System Libraries and qualifying general-purpose tools. GPLv3 §6(d) describes providing equivalent network access to Corresponding Source at no additional charge when offering object code for download. Serve the matching source beside the corresponding download or give clear directions next to the object code to an equivalent source location under the distributor's responsibility. An archive link to FFmpeg itself and the installed license leave the linked non-system dependencies and build scripts uncovered. [GPLv3](https://www.gnu.org/licenses/gpl-3.0.html)

The reviewed candidate pins and status are described in [the FFmpeg source audit](FFMPEG_SOURCE.md). Build a separate collection per platform from the exact recipe, generated Dockerfile, source and dependency archives, recursive sources, patches, lockfiles and instructions to reconstruct the source tree. The source inventory records each input's upstream locator, full commit, version or SVN revision, local archive filename and verified SHA-256. Include the generation and build inputs used for that platform. The format is:

```json
{
  "format": 1,
  "binary_archive_sha256": "FFMPEG_BINARY_ARCHIVE_SHA256",
  "inputs": [
    {
      "file": "source-input.tar.gz",
      "upstream": "https://example.org/project",
      "revision": "EXACT_SOURCE_REVISION",
      "sha256": "SOURCE_ARCHIVE_SHA256"
    }
  ]
}
```

Store it as `SOURCE-INPUTS.json` beside the files and run `release_artifacts.py source-pack INPUT_DIRECTORY OUTPUT.zip`. Use `source-verify OUTPUT.zip --binary-sha256 DIGEST` to verify the embedded binding and all members. Review completeness against the actual configuration and build recipe before promoting it. Record the exact `binary_archive_sha256` and source ZIP `source_sha256` under the appropriate platform in `ffmpeg-source-review.json` in a reviewed change. Add the approved stable HTTPS `source_url` for release staging. The release gate fetches and verifies that exact source archive before uploading any plaintext installer. The packer verifies archive integrity and deliberately leaves the correspondence decision to review.
