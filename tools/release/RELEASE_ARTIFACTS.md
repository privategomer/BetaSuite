# Native release artifacts

The installer workflow builds one final x86-64 NSIS, DEB and RPM per run. It hashes and stages each package before building the synthetic prior-version fixture. Fresh install, CPU setup, synthetic render and playback, shutdown, native upgrade, offline recovery and uninstall use the staged files. The Windows gate includes matching and changed Python pins, refusal of an external junction, and removal with old uv aliases. The offline fixture invokes only the retained package and local recovery interpreter. For client acceptance disconnect the VM during recovery to verify the same procedure without network access.

The three canonical asset names and optional release-body comment are defined in [the update metadata contract](upgrade/README.md#app-release-metadata-for-publication). The old CLI release tool refuses desktop release versions starting at 2.0.0. The release owner retains the tag, release PR review, and publication steps.

## Trust and acquisition

- Pull requests and ordinary dispatches run the installer checks with read-only permissions and keep binaries on the runner
- Before the workflow is on the default branch, use a push from a reviewed merge onto the explicitly named protected installer milestone branch. The workflow checks the protected ref and exact commit, runs the same installer checks and can stage the tested Windows package after the Windows FFmpeg source gate. The job has no signing or publication credentials. It can export only the candidate NSIS files. Download `candidate-nsis-ATTEMPT` from that exact protected push run after the installer checks pass. Match the run ref, commit and attempt against `provenance.json` before handing it to the kit verifier
- After the workflow is on the default branch, the protected default branch can opt in to staging with `stage_release`. The stable tag path requires a protected tag matching `VERSION` and tag commit ancestry on the default branch. Only these two release modes can attest. The attestation job runs after all three installers pass, with OIDC and attestation permissions confined to that job
- GitHub Actions artifacts in a public repository are downloadable by signed-in users with repository read access. Treat all artifact uploads as distribution. Both modes check the platform's reviewed source archive before upload. The tag job does not implicitly create a GitHub release
- Keep a single successful run attempt together. Use **Re-run all jobs** if needed. A partially rerun attempt cannot assemble a candidate release from different attempts

GitHub requires the workflow on the default branch for manual dispatch. The milestone push can be used before that, subject to live protection and source verification. [Event rules](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch) · [Artifact access](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)

For a private local candidate, use a disposable x64 Windows build VM with Git, PowerShell 7, Node 22, Python from `.python-version`, rustup and the MSVC desktop C++ tools. Check out the reviewed commit cleanly and run from the checkout root:

```powershell
$transfer = Join-Path $env:TEMP 'betasuite-installer-transfer'
./tools/release/installer_ci_windows_build.ps1 $transfer
```

Run `installer_ci_windows_smoke.ps1` from the transfer directory against the same transfer directory in a fresh Windows VM/snapshot without the build checkout or an existing profile. The fixture requires the same Python and its launcher on PATH. Keep the transfer storage private and controlled by the build operator. Record the reviewed commit, tree, package SHA-256 and size, FFmpeg archive SHA-256, installed shell SHA-256, Windows build environment and smoke result. The local manifest is an audit record. Hosted release authenticity is verified with the repository's signed workflow attestation.

## Windows USB acceptance

Stage the checked package and verifier from the successful protected-branch run, or from the checked private build. Use the reviewed checkout and the exact commit. For local verification with an existing source archive, pass `--source-bundle PATH`. Without that argument the tool fetches the reviewed source from its recorded HTTPS URL.

```sh
python3 tools/release/release_artifacts.py usb CANDIDATE_DIRECTORY USB_DIRECTORY --commit COMMIT
```

The command verifies the complete NSIS file, the smoke report's two unsigned binaries, and the corresponding source archive before copying. Repeating it with identical bytes checks the same candidate on the destination. The USB contains its verifier and manifests and needs no other project files at walkthrough time.

For the clean Windows client walkthrough:

1. Start a clean Windows 10 or 11 x64 VM or clean account with default Defender real-time protection and SmartScreen settings. Use PowerShell 7 to run `windows_candidate_check.ps1` from the kit
2. Open the script's local, Internet-zone-marked installer in Explorer. Record the publisher and exact SmartScreen or Defender observation. Keep the original installer bytes for every subsequent check
3. Complete ordinary first run and render and play a short synthetic H.264 clip. A local FFmpeg can generate the clip with `ffmpeg -f lavfi -i testsrc2=size=320x240:rate=24 -frames:v 24 -c:v libx264 -pix_fmt yuv420p sample.mp4`. Check normal shutdown and the absence of a watchdog action
4. Record the installed shell, uv and managed Python digests and any blocks or quarantines. The script records Authenticode using `Get-AuthenticodeSignature`. `NotSigned` is the expected state for the first candidate; a Defender or SmartScreen decision is a separate observation
5. Return the transcript via the private evidence route. Run the offline recovery walkthrough using the preserved matching previous package and checksum when exercising an update. The synthetic prior-version package is a fixture for CI and makes no public compatibility promise

SignPath evaluation remains open. Any later approved Windows signing route must use an isolated, trusted workflow with verified inputs and separate signing authorization. Sign and timestamp the shell before bundling, then sign and timestamp the installer. Run the full checks on those final signed bytes and verify both signatures and certificate identity before hashing, attesting and scanning. The current workflow asserts unsigned shell and installer and has no signing integration.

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

Download the three `release-*-ATTEMPT` artifacts from the successful stable tag run, including their directories, and use a current GitHub CLI authenticated for attestation verification:

```sh
python3 tools/release/release_artifacts.py prepare DOWNLOAD_DIRECTORY READY_DIRECTORY \
  --repo OWNER/REPO --run RUN_ID --attempt ATTEMPT --version VERSION --commit COMMIT \
  --notes NOTES_FILE
```

Optionally pass `--impact IMPACT_JSON` to generate the update comment. This command checks the release tag, commit, workflow identity, hosted runner attestations, all three package digests, build manifests and source records. It assembles the release body and checksum and provenance files locally. Review malware and clean client evidence, source availability and upgrade measurements before publishing the staged package bytes manually. Check GitHub's uploaded asset names, sizes and `sha256:` digests against the staged set. [Attestation verification](https://cli.github.com/manual/gh_attestation_verify)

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

Store it as `SOURCE-INPUTS.json` beside the files and run `release_artifacts.py source-pack INPUT_DIRECTORY OUTPUT.zip`. Use `source-verify OUTPUT.zip --binary-sha256 DIGEST` to verify the embedded binding and all members. Review completeness against the actual configuration and build recipe before promoting it. Add the exact `binary_archive_sha256`, source ZIP `source_sha256` and stable HTTPS `source_url` under the appropriate platform in `ffmpeg-source-review.json` in a reviewed change. The distribution gate fetches and verifies that exact source archive before any package becomes accessible. The packer verifies archive integrity and deliberately leaves the correspondence decision to review.
