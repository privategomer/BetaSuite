# Native upgrade and offline recovery

In the installed desktop, open **About** and choose **Check for updates** to see
the matching native package and leave for the official release instructions.
Automatic checks are off initially. **Check for updates on launch** in All Settings
permits one release metadata request on a normal launch. Both checks read public
metadata only. Use **Prepare offline recovery** in About or in the preview to
select the official installer for the version that is currently installed. If its
public asset digest is available from the check, the app uses it. Otherwise enter
the SHA-256 from the official release. This works offline with both packages and
the previously obtained digest. The app calls the same `stage` helper described
below. To limit metered traffic, leave launch checks off and choose when to open
release pages or consent to runtime and model downloads.

Close BetaSuite and stop any command-line jobs before replacing it. Stage the currently installed release's official package with the SHA-256 published for that exact asset. Use the helper shipped in the installed engine folder.

```sh
python3 -I /usr/lib/betasuite/engine/upgrade.pyz stage deb --artifact PACKAGE.deb --sha256 SHA256
```

Use `stage rpm` for Fedora. On Windows, run the installed managed `python.exe` with `-I`, the installed `engine\upgrade.pyz`, and `stage nsis --artifact PACKAGE.exe --sha256 SHA256`. Finish first run before upgrading an NSIS install. Install the newer package using NSIS, APT or DNF as usual. The installer hooks also run when installing directly from the downloaded file.

The Linux hooks run as each affected desktop user. Staging registers the account's active profile, including XDG overrides, so the graphical package manager can find it. If you change profile paths, stage again from the intended profile before upgrading. A new installation leaves the user profile to first run.

The helper logs the location of the retained bundle in `upgrade/recovery.log` under the user's state folder. The bundle contains a verified `previous.deb`, `previous.rpm` or `previous.exe`, settings, setup and queue state, the complete SQLite backup, and any managed runtime directories affected by the new pins.

Windows preflight starts a direct Python executable. For a Python-pin change,
the snapshot records each uv minor-version junction immediately under
`runtime\python` whose target is a direct sibling CPython directory for the
same major and minor version. This includes older patch versions and retained
minor versions. The target must contain a direct `python.exe`. Backup copies
the target directory once and records the alias in the manifest. Recovery
recreates the junction at its original location before marking the rollback
complete. Missing targets, external targets, junction chains and other
reparse points are refused.

To roll back before activation, close BetaSuite and run `python3 -I BUNDLE/helper restore deb` on Ubuntu or Kubuntu, or use `restore rpm` on Fedora. On Windows, run `recover.cmd` inside the bundle. The command prints the native offline reinstall command. Execute that command and rerun recovery. Repeating recovery after completion verifies the bundle and installed version and leaves the restored data in place.

The first launch of the new desktop validates the existing settings and catalog, checks the selected managed runtime, and verifies the shell and engine handshake. It reuses matching runtime pins and installed weights. If the pins or configured models require downloads, the desktop asks before fetching them. Close the desktop to pause. A later launch rechecks the completed steps and requests consent for any remaining downloads. Finish initial onboarding on the previous release before updating.

### Downgrade after activation

The pre-upgrade snapshot ends before the new release opens for normal use. A plain restore refuses after activation. To downgrade and keep the changes made since then, close BetaSuite, stage the **currently installed** release's package and SHA-256 with its installed helper, then run the retained bundle's helper with `restore KIND --preserve-current`. Use the independent `recovery-python\python.exe` and `helper` from that bundle on Windows. Run these commands as the desktop user. Follow the native reinstall command in the log and rerun the same restore command.

The helper saves the current settings, catalog, setup and queue state, relevant runtime components and current package before permitting the downgrade. Outputs, the library and sticker files stay in their profile folders throughout. The previous release opens with its own catalog snapshot. Changes made since activation remain in the forward recovery bundle. To return to that release and recover those changes, use the same helper with `repair KIND`, follow its offline reinstall command, and repeat `repair KIND`. Forward repair also saves the profile from the time spent on the previous release. The log records both bundle locations.

## Transaction contract

The record is `upgrade/transaction.json` under the OS state folder. It has integer `format: 1`, package `kind` (`deb`, `rpm`, or `nsis`), `old_version`, `target_version` and `phase`. The helper writes updates by replacing the record atomically.

| Phase | Meaning |
| --- | --- |
| `preparing` | Snapshot started. A retry of the same version can rebuild the incomplete bundle |
| `prepared` | All bundle contents verified. Native payload replacement can begin |
| `installed` | The native package has installed the target. The activation path owns the next transition |
| `activated` | The target's state, catalog, runtime and protocol passed activation checks. Normal writes can resume |
| `restoring` | Offline rollback requested. The previous installer records `rollback_version` after replacing its payload |
| `restored` | The previous package and all saved data are back in place |

The shell, engine and library writer admission hold ordinary writes during `preparing`, `prepared`, `installed` and `restoring`, and while recovery preserves the current profile. Activation consumes an `installed` record whose target matches the installed engine. It preserves the other record fields, including recovery internals that it does not interpret. The helper only opens a post-activation downgrade once it has durably recorded the forward bundle.

Preflight runs the previous engine's cache key calculation under the existing
writer locks before replacing its files. It records the effective detection,
censor and encode keys as `keys_before`. Activation evaluates the installed
engine's keys and saves the resulting `regeneration` in the activated transaction.
The desktop shows this before opening its queue controls. If the previous keys
are unavailable, the desktop reports that the effect is unknown. Neither step
deletes outputs or invalidates caches outside the engine's normal key rules.

## App release metadata for publication

Publish complete app releases under stable tags of the form `vMAJOR.MINOR.PATCH`.
Use these exact asset names, with the version from the tag:

| Native target | Release asset name |
| --- | --- |
| Windows x86-64 NSIS | `BetaSuite-VERSION-windows-x86_64-nsis.exe` |
| Ubuntu and Kubuntu amd64 DEB | `BetaSuite-VERSION-linux-x86_64-deb.deb` |
| Fedora x86-64 RPM | `BetaSuite-VERSION-linux-x86_64-rpm.rpm` |

Upload one asset per target and publish the SHA-256 and provenance for the same
bytes. The desktop reads the public `size` and `digest` (in `sha256:HEX` format)
from each uploaded asset. Keep the human installation, verification and offline
recovery instructions on the release page. Keep model releases on their
separate tag scheme.

The desktop reads one page of up to 100 entries from the repository's GitHub
Releases API. Selection is local. The producer should keep supported releases
visible in that window. Older installed releases can still stage a local
installer with its published checksum.

Optional upgrade impact goes in one versioned comment at the end of the release
body. Keys are the target names from the asset table, without the version or
extension. Notes before the comment remain visible in the app.

```text
<!-- betasuite-update-v1
{
  "windows-x86_64-nsis": {
    "runtime": "The previous managed runtime can be reused.",
    "models": "The configured model is reused if already installed.",
    "extra_download_bytes": 0,
    "extra_disk_bytes": null
  }
}
-->
```

Use release-wide statements that remain true for supported starting versions.
Describe conditional changes in the runtime and model fields. Only supply a byte
estimate when it covers supported upgrade paths, including skipped versions.
The download estimate excludes the offered installer. The extra disk estimate
covers the expanded update, recovery copy and any additional temporary or
runtime storage beyond keeping the offered installer. Leave an unavailable field
or target out, or set its value to null. Zero means measured or known zero.
These previews provide release guidance. Activation determines the actual
runtime and model work for the local profile and asks for consent when needed.

## Native removal fixtures

Windows keeps profile data by default. The confirmation checkbox selects
cleanup before the installed executable and engine resources are deleted.
The silent fixture runs the installed uninstaller in place with
`/S /REMOVEAPPDATA _?=INSTALL_DIRECTORY` to get its actual exit status.
Update mode takes precedence. A blank profile can be removed before first launch.
Once profile data exists, cleanup needs a usable managed or recovery Python.
The uninstaller copies it to private installer scratch so it can remove the
original runtime. It keeps a retry interpreter outside the data roots
until cleanup completes. If no interpreter works, it aborts the selected
cleanup and leaves the installation available for repair or ordinary uninstall.
Cleanup accepts the same managed junction names and sibling targets as
recovery, including older retained minor versions. It removes the junction
itself. A retry can also remove a recognized junction whose sibling was
already removed.

On Linux, the About screen records a choice for 15 minutes for the current
account and package installation. A package change invalidates it. DEB
`prerm remove` and RPM `%preun` on final erase consume the choice while the
package-owned helper is still available. The hook runs the helper as each
account that has made a choice. An ordinary erase retains other profiles.

The cleanup guard is shared with desktop and CLI writers. The per-user
`betasuite-uninstall` directory (Windows `BetaSuite-uninstall`) sits beside
the app data layout and retains the removal log. Cleanup validates the
scope and links before deleting, reports individual failures, and retries
from files that are still present. Under a relocated cache, its known file
patterns and dedicated setup download directory define the removal scope.
