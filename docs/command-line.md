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
| `python tools/setup/local_config.py show` | Show settings and where their values came from |
| `python tools/setup/verify_env.py` | Check the source installation |

## Find input, result and settings files

The source and desktop tools use per-kind OS folders by default. To find the
specific video, photo, model and log directories, pass their names to the
same path tool that the setup scripts use.

```bash
python tools/lib/where.py resources/uncensored_vids output/censored_vids
python tools/lib/where.py resources/uncensored_pics output/censored_pics
python tools/lib/where.py resources/model output/logs
```

The tool prints one absolute path per argument. `local_config.py show`
prints the active settings filename, including overrides. If you have an
older library, see [copying a 1.x installation](../SETUP.md#copy-a-betasuite-1x-installation)
or [using a 1.x tree in place](../SETUP.md#use-the-1x-layout-in-place).

## Choose what to hide on first use

On first use with no saved selection, an interactive terminal prompts for
parts to hide. In normal mode, **Default** or **Skip** saves exposed breasts
and vulvas. **None** saves an explicitly empty list. The desktop and CLI use
the same saved choices. An unattended run that needs a selection prints the
command to save one and exits before processing. To choose parts ahead of
time, use the [local configuration tool](../CONFIG_REFERENCE.md#local-config-your-own-settings).
Use this command to save the same selection as **Default**.

```bash
python tools/setup/local_config.py set "items_to_censor=['exposed_breast', 'exposed_vulva']"
```

Photos and videos use the same per-frame detection and rendering decisions
for equivalent input and settings. Video adds tracking and other time-based
effects. Output names include [cache keys](../CONFIG_REFERENCE.md#the-three-cache-keys).
A Ctrl+C stops at a safe point so a repeat run can reuse completed work.
A second Ctrl+C exits immediately.

## Overrides

CLI flags apply to that invocation. See [precedence](explanations/precedence.md)
for how they interact with saved settings. On a video long enough for the
whole slice, this command runs a repeatable 8.04-second preview starting
at 30.04 seconds:

```bash
python betatv.py --preview on --preview-seconds 8.04 --preview-start-seconds 30.04
```

Both flags accept fractional seconds. Preview work uses the resolved
start and length after accounting for the source's duration. Keep both
values fixed to compare the same window. Use `--preview off` for a full
video run, including when preview mode is enabled in the saved settings.

Add `--backend` and `--variant` to select an installed model for a run.
`BETASUITE_DETECTOR_BACKEND_OVERRIDE` and `BETASUITE_DETECTOR_VARIANT_OVERRIDE`
take precedence over their matching flags. Photos share the backend flags but
have no video preview slice. See the [settings reference](settings/README.md)
for other overrides and their effects.

## Correct a local override

Use `python tools/setup/local_config.py show` to see where values came
from and `python tools/setup/local_config.py check` to validate the local
file. If validation reports a type, range or scope error, correct the
value at the named path or remove your override to inherit the next
applicable value.

Remove a retired NudeNet `candidate_floor` entry. Use
[`global_min_prob`](../CONFIG_REFERENCE.md#global_min_prob) for an
intentional floor change across all models. Remove `min_prob` and
`min_prob_continue` from video-type profiles. Set label thresholds at
the [detector, variant or reverse scope](../CONFIG_REFERENCE.md#detection-and-label-thresholds)
where you want them to apply.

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
