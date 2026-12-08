# Native upgrade and offline recovery

Close BetaSuite and stop any command-line jobs before replacing it. Stage the currently installed release's official package with the SHA-256 published for that exact asset. Use the helper shipped in the installed engine folder.

```sh
python3 -I /usr/lib/betasuite/engine/upgrade.pyz stage deb --artifact PACKAGE.deb --sha256 SHA256
```

Use `stage rpm` for Fedora. On Windows, run the installed managed `python.exe` with `-I`, the installed `engine\upgrade.pyz`, and `stage nsis --artifact PACKAGE.exe --sha256 SHA256`. Finish first run before upgrading an NSIS install. Install the newer package using NSIS, APT or DNF as usual. The installer hooks also run when installing directly from the downloaded file.

The Linux hooks run as each affected desktop user. Staging registers the account's active profile, including XDG overrides, so the graphical package manager can find it. If you change profile paths, stage again from the intended profile before upgrading. A new installation leaves the user profile to first run.

The helper logs the location of the retained bundle in `upgrade/recovery.log` under the user's state folder. The bundle contains a verified `previous.deb`, `previous.rpm` or `previous.exe`, settings, setup and queue state, the complete SQLite backup, and any managed runtime directories affected by the new pins.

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
