[Desktop docs](../README.md) › [Command-line reference](../command-line.md#measure-tune-and-verify)

# Measure, tune, and verify from a source checkout

Run these Bash examples from the checkout root with the Python environment
from [source setup](../../SETUP.md) active and FFmpeg on `PATH`. On Windows the
Python helpers also run from PowerShell. The shell variables and `mapfile`
example below use Bash.

Use the default OS layout for this comparison. Open a shell with
`BETASUITE_DATA_ROOT` unset so the separate input, output and cache overrides
in the commands can take effect.

## Measure a baseline

Close other heavy programs and let any BetaSuite jobs finish. Use a short,
representative source video and complete the CLI's first-use part selection
before timing. Check the effective input folder and current run settings first.
Keep `move_completed_sources` off so the source stays available for both runs.

```bash
python tools/lib/where.py config inputs outputs output/logs output/stats
python tools/setup/local_config.py show --preview off --logging on --stats on
```

Replace `./sample.mp4` with the video to test. The two timed runs use separate
output and cache folders so neither can reuse the other's processing work.
Use a fresh comparison directory for each pair of runs.

```bash
work=$(mktemp -d)
mkdir -p "$work/input/uncensored_vids"
cp ./sample.mp4 "$work/input/uncensored_vids/sample.mp4"
video="$work/input/uncensored_vids/sample.mp4"

run_sample() {
    local run="$work/$1"
    time env BETASUITE_INPUT_DIR="$work/input" \
        BETASUITE_OUTPUT_DIR="$run/output" BETASUITE_CACHE_DIR="$run/cache" \
        python betatv.py --preview off --logging on --stats on
}

run_sample before
```

Record the `real` elapsed time and open the result under
`$work/before/output/censored_vids`. Keep the same flags, power state, and
background load for the comparison. The test runs write normal logs and stats
to the configured state folders. The source copy, caches, and outputs for the
comparison are under `$work`.

## Tune without editing settings

Run the preflight check and wait if it reports that the machine is busy. It
exits with status 3 in that case. Use `measure` to write a proposal for review
without applying it. This example measures inventory and the encoder and
limits the encode sample to two seconds.

```bash
python tools/bench/tune_machine.py preflight
python tools/bench/tune_machine.py measure --video "$video" \
    --out-dir "$work/measure" --skip detect prefetch render scan --encode-seconds 2
python -m json.tool "$work/measure/results.json"
python -m json.tool "$work/measure/proposal.json"
```

For a broader measurement, use `--skip scan` and omit `--encode-seconds 2`.
That also tests the detection batch, read-ahead depth, render workers, decoder
threads, and render memory. Add `--narrow detect prefetch render` to test
values near the current ones in those stages. Pass an absolute `--video` path
to control the test source. Without it, the tuner looks in the configured
input folders for the source with the most pixels per frame. `scan` measures
workers for the benchmark tool.

| File in the measurement folder | What to check |
| --- | --- |
| `tune_machine.log` | Source, stage progress, warnings, and each stage's summary |
| `results.json` | Settings in use under `results.inventory.in_effect`, measurements in each stage, and time spent testing in `stage_seconds` |
| `proposal.json` | Each setting's proposed `value` and the `reason` it was chosen |
| `proposal.args` | The same settings as one `NAME=VALUE` argument per line |

Start with the current setting's row and the candidate's row. Lower
milliseconds per frame or sample means faster detection or read-ahead. Higher
frames per second means faster rendering or encoding. Check memory and any
failed rows too. The detection batch test compares counts per detected label on
the same frames. The encoder test checks quality against the current encoder.
Inventory can propose enabling or disabling GPU use based on hardware and
available providers. Later stages then measure with that proposed GPU setting.

A skipped stage is absent from `results`. Check each stage for an `error`
even when `measure` exits successfully. Other stages can still contribute a
proposal. An empty proposal can reflect a gain within measurement noise,
failed checks, or stages that could not supply evidence. Ctrl+C stops a direct
measurement and may leave partial artifacts. Use a new output folder when
retrying so you can tell which results belong to which attempt.

## Apply a reviewed proposal and verify it

Check the proposed keys in the [settings reference](../settings/README.md)
for what they change and [what work they repeat](../explanations/regeneration.md).
For example, [render workers](../settings/render_workers.md) can affect time
and memory on new renders, while [changing encoder](../settings/encode_video_codec.md)
can require new encoded output. Review encoder, preset, and quality together
if the proposal changes codec. Record any previous values so you can restore
them if needed.

Run this block only if you want to save the reviewed settings. `set` validates
the edit before writing and `check` validates the saved file. Keep each line of
`proposal.args` as a single argument, including any quotes in the value.

```bash
mapfile -t proposed < "$work/measure/proposal.args" &&
if ((${#proposed[@]})); then
    python tools/setup/local_config.py set --section hardware "${proposed[@]}"
fi &&
python tools/setup/local_config.py check &&
python tools/setup/local_config.py show --preview off --logging on --stats on
```

`set` writes to the active [local config file](../../SETUP.md#7-your-local-config).
`show` reports the selected
file, the effective values, and whether they come from the shipped defaults,
local settings, or the supplied run flags. `--path` selects a different file
for the helper. To have the engine and tuner use that file too, set
`BETASUITE_LOCAL_CONFIG` to its absolute path in the same shell. The helper
logs to `local_config.log` in the logs folder by default.

Resolve any validation errors before continuing. Keep the same flags and
source and run the second sample after checking the effective values. Look for
any run overrides that win over the saved settings.

```bash
run_sample after
```

Compare the `real` time, then play the copy under
`$work/after/output/censored_vids` and check the same moments for coverage,
visible quality, and audio if present. Use the run log (`betasuite.log` by
default) and `betasuite_stats.jsonl` in the stats folder to confirm both runs
completed equivalent work. `total_seconds` is the recorded time for the video.
Check the reported model, batch size, and providers alongside `show` to see
what the run used. If an existing result or cached work was reused, record
that before drawing a speed conclusion. If time or output is worse, restore a
previous local value with `set` or remove a newly added override with `unset`,
then recheck it.

The direct tuner writes measurement artifacts and temporary work while reading
the source. The normal run cache and settings are untouched until you run
`betatv.py` or explicitly edit settings. The interactive `tools/bench/tune_machine.sh`
wrapper puts artifacts and `tune_machine_run.log` under `output/benchmarks`
as resolved by `where.py`. It offers to write the proposal after measurement.
Declining leaves the settings alone. `TUNE_YES=1` accepts the write without
prompting, so use the direct `measure` command for a read-only review.
