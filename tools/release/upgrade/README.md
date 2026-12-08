# Native upgrade and offline recovery

Close BetaSuite and stop any command-line jobs before replacing it. Stage the currently installed release's official package with the SHA-256 published for that exact asset. Use the helper shipped in the installed engine folder.

```sh
python3 -I /usr/lib/betasuite/engine/upgrade.pyz stage deb --artifact PACKAGE.deb --sha256 SHA256
```

Use `stage rpm` for Fedora. On Windows, run the installed managed `python.exe` with `-I`, the installed `engine\upgrade.pyz`, and `stage nsis --artifact PACKAGE.exe --sha256 SHA256`. Finish first run before upgrading an NSIS install. Install the newer package using NSIS, APT or DNF as usual. The installer hooks also run when installing directly from the downloaded file.

The Linux hooks run as each affected desktop user. Staging registers the account's active profile, including XDG overrides, so the graphical package manager can find it. If you change profile paths, stage again from the intended profile before upgrading. A new installation leaves the user profile to first run.

The helper logs the location of the retained bundle in `upgrade/recovery.log` under the user's state folder. The bundle contains a verified `previous.deb`, `previous.rpm` or `previous.exe`, settings, setup and queue state, the complete SQLite backup, and any managed runtime directories affected by the new pins.

To roll back before activation, close BetaSuite and run `python3 -I BUNDLE/helper restore deb` on Ubuntu or Kubuntu, or use `restore rpm` on Fedora. On Windows, run `recover.cmd` inside the bundle. The command prints the native offline reinstall command. Execute that command and rerun recovery. Repeating recovery after completion verifies the bundle and installed version and leaves the restored data in place.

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

The shell, engine and library writer admission must hold ordinary writes during `preparing`, `prepared`, `installed` and `restoring`. Activation may consume an `installed` record whose target matches the installed engine. The `bundle`, `manifest_sha256`, and native installer identity fields are recovery internals and must survive phase changes. Recovery refuses an `activated` record, since that snapshot predates any unprotected writes.
