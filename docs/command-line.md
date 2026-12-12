[Desktop docs](README.md) › [Reference](README.md#reference)

# Command-line reference

[Set up BetaSuite from source](../SETUP.md), then run commands from the
checkout with its Python environment active. For desktop installation, see
the [quick start](quick-start.md).

| Command | Purpose |
| --- | --- |
| `python betatv.py` | Process videos in the input folder |
| `python betastare.py` | Process photos in the input folder |
| `python betatv.py --help` | List video flags and accepted values |
| `python betastare.py --help` | List photo flags and accepted values |
| `python betatv.py --version` | Show the version of the code in use |
| `python tools/lib/where.py` | List the current settings, cache, media, and log locations |
| `python tools/lib/where.py inputs outputs` | Show where to put sources and find results |
| `python tools/setup/local_config.py` | Show settings and where their values came from |
| `python tools/setup/verify_env.py` | Check the source installation |

If the list of parts to hide is empty, the CLI asks on first use in an
interactive terminal. To set the list ahead of a run, use the
[local configuration tool](../CONFIG_REFERENCE.md#local-config-your-own-settings).
Output names include [cache keys](../CONFIG_REFERENCE.md#the-three-cache-keys).
A Ctrl+C stops at a safe point so a repeat run can reuse completed work.
A second Ctrl+C exits immediately.

## Overrides

CLI flags apply to that invocation. See [precedence](explanations/precedence.md)
for how they interact with saved settings. For example, run a repeatable
ten-second preview starting two minutes into a video:

```bash
python betatv.py --preview on --preview-seconds 10 --preview-start-seconds 120
```

Add `--backend` and `--variant` to select an installed model for a run.
`BETASUITE_DETECTOR_BACKEND_OVERRIDE` and `BETASUITE_DETECTOR_VARIANT_OVERRIDE`
take precedence over their matching flags. Photos share the backend flags but
have no video preview slice. See the [settings reference](settings/README.md)
for other overrides and their effects.

## Measure, tune, and verify

Follow the [source checkout workflow](guides/measure-tune-verify-cli.md) to
measure a baseline, review and apply a proposal, and compare a second run.
For an installed app, see the [desktop workflow](guides/measure-tune-verify.md).

| Entry point | Purpose |
| --- | --- |
| [betabench](../tools/bench/betabench.py) | Benchmark and compare pipeline stages |
| [Machine tuning](../tools/bench/tune_machine.sh) | Measure machine-specific settings and offer changes |
| [Post-run analysis](../tools/analysis/run_all_analysis.sh) | Review run timings and cached detection evidence |
| [Clean comparison](../tools/tuning/clean_run_both_backends.py) | Run a measured comparison across both detector families |
| [Engine tests](../tests/run_tests.sh) | Run the local engine test suite |
| [Protocol reference](../protocol/README.md) | Read the desktop engine command and event contract |
| [Desktop development](../ui/README.md) | Build and run the desktop app from source |

See [release notes](../CHANGELOG.md) for upgrade costs and the
[release tool](../tools/release/release.py) for the maintainer release workflow.
