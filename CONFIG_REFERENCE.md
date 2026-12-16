# BetaSuite configuration reference

Every setting in `betaconfig.py`: what it does, what actually changes on
screen when you change it, and why the shipped values are what they are.

`betaconfig.py` itself holds values and one-line headers only. This is
where the reasoning lives.

**Contents**

- [How to read this document](#how-to-read-this-document)
- [The three cache keys](#the-three-cache-keys)
- [Where data lives: `BETASUITE_DATA_ROOT`](#where-data-lives-betasuite_data_root)
- [Detector backend](#detector-backend)
- [Detection sampling](#detection-sampling)
- [Detection and label thresholds](#detection-and-label-thresholds)
- [Geometry sanity filter](#geometry-sanity-filter)
- [Class suppression](#class-suppression)
- [Cross-size dedup](#cross-size-dedup)
- [Tracking and smoothing](#tracking-and-smoothing)
- [Track confirmation](#track-confirmation)
- [Shot-cut detection](#shot-cut-detection)
- [Censor styles](#censor-styles)
- [Reverse mode](#reverse-mode)
- [Person segmentation](#person-segmentation)
- [Area safety and time safety](#area-safety-and-time-safety)
- [Rendering and encoding](#rendering-and-encoding)
- [Library catalog](#library-catalog)
- [Preview mode](#preview-mode)
- [Logging and stats](#logging-and-stats)
- [Hardware](#hardware)
- [Miscellaneous](#miscellaneous)
- [The settings registry](#the-settings-registry)
- [Why the shipped values are what they are](#why-the-shipped-values-are-what-they-are)
- [Re-deriving values from your own footage](#re-deriving-values-from-your-own-footage)

---

## How to read this document

Each setting gets four things:

**What it is**: the mechanical definition.
**The analogy**: a way to hold the idea, when the mechanics alone are
hard to reason about.
**What you see**: what actually changes in the output, described
concretely.
**How to pick a value**: and, where one exists, which `betabench`
command derives it from your own footage.

A setting marked **per-backend** lives inside
`detector_backend[<name>]`, not at the top level. Setting it at the top
level is silently ignored at runtime, so validation treats it as an
error at startup instead.

### One caution about every number in this file

The values shipped in `betaconfig.py` were fitted to particular footage
under a particular configuration. Framing, subject distance, and the
detector variant all move these distributions. A number derived from one
library is a starting point for another, not a constant.

Where a value's evidence no longer describes the current configuration,
it says so.

---

## The three cache keys

Output filenames look like this:

```
clip-a1b2c3d4e5f6a7b8-320-9-d5418a7-c3bd954-e1638.mp4
     └── source hash ──┘ │  │ └ det ┘ └ cen ┘ └enc┘
                     sizes fps
```

Three keys identify the inputs to raw detection, censoring and video encoding.
A new result can reuse work from earlier stages when their inputs still match.

| Key | Covers | Changing it means |
|---|---|---|
| `d<6>` **detection** | backend, model variant, detection size, sample fps, `global_min_prob`, the backend's own detection tunables | find parts again and make a new result |
| `c<6>` **censor** | effective label tuning, tracking, suppression, styles and sticker contents, overlap, geometry, dedup, structure profiles, shot settings and applicable person-mask identity | redraw the result using compatible detections |
| `e<4>` **encode** | codec, CRF, preset, container | reuse compatible detections and draw and encode new video chunks as needed |

[Shot scans](#shot-cut-detection) and [person masks](#person-segmentation)
have their own caches. See [what the updated caches rebuild](docs/explanations/regeneration.md#what-the-updated-caches-rebuild)
for the cost on the first relevant run after upgrading.

`../output/cache/run_keys/<kind>-<key>.json` holds each key's full
expansion, so a filename from months ago can be decoded back into the
settings that produced it.

**Why this matters.** Previously the filename carried a narrow hash
that deliberately excluded every tracking setting. Re-running with a
changed `track_max_gap` produced the same filename, silently overwrote
the previous output, and left nothing to compare. Now anything that
changes the bytes on disk changes the name.

`nn_batch_size` is deliberately **not** in any key: batching changes how
many frames go into one inference call, never which detections come out.
That claim is enforced by `tests/test_detector_invariants.py` rather
than assumed.

**The censor key is load-bearing, and it has been wrong before.** A run
whose output file already exists at the resolved name is skipped
outright, before any scanning or detection work. That skip is only
correct while the key covers *everything* that changes rendered bytes,
a setting that changes output but not the key means a tuning run quietly
reuses the previous render and reports it as the new result, which is
indistinguishable from the setting having no effect.

Shot-cut settings were missing for exactly this reason, and hid well:
they have their own separate scan cache, so lowering `shot_cut_threshold`
*did* correctly rescan and find more cuts, then reused a video rendered
from the old ones. Structure profiles hid differently, they override
per-label values *after* those values resolve, so the key's `labels`
entry looked complete while describing settings the render never used.

`tests/test_censor_key_coverage.py` now drives each setting the way a
person tuning would and asserts the key moves. Add a setting that
changes rendered output, add it to `censor_identity()` and to that file.

> **Changed:** structure profiles, `default_style_min_dwell_seconds`,
> `default_profile_enabled`, `shot_cut_threshold` and
> `shot_cut_detection_enabled` joined the censor key. Existing rendered
> outputs get new filenames on the next run. Nothing is lost, the old
> files remain, under their old names, but a full re-render is a real
> cost, so expect it rather than being surprised by it.

> **Changed:** per-label `size_smoothing`, `style_min_dwell_seconds`
> and `paired_style_max_age` joined the censor key's `labels` entry.
> Tracking read them from a backend's or model variant's
> `item_overrides`, and the key did not. Every config that censors
> something re-renders once, for the same reason as above.

---

## Local config: your own settings

`betaconfig.py` is the shipped defaults. Put your own values in
**`betaconfig_local.py`** in the [settings folder](#where-data-lives-betasuite_data_root).
The desktop app and CLI read that same file by default.
`python tools/setup/local_config.py show` prints the active filename.
With [the opt-in 1.x layout](SETUP.md#use-the-1x-layout-in-place), the default
local file sits beside `betaconfig.py` in the source checkout.

> Copy a setting into `betaconfig_local.py` to change it. Delete the
> line to go back to the default.

Why: the same person is often both developer and user, and personal
values in `betaconfig.py` were either committed as everyone's defaults
(NVENC at cq 21 once was) or cleaned out of every commit by hand. The
local config replaces the old machine config
(`../resources/betaconfig_machine.py`), which split settings by "is it
hardware". The split that matters is "is it mine or shipped":
`console_palette` is a taste, not a property of the machine, and had
nowhere to go.

Precedence, lowest first:

    betaconfig.py  <  betaconfig_local.py  <  command-line flags

**What it may set.** Use a supported configuration key at the scope where
it applies. An unknown top-level name is reported with a suggestion when
available. For example, `render_worker` suggests `render_workers`. Use
[the label threshold scopes](#detection-and-label-thresholds) when setting
`min_prob` or `min_prob_continue`.

**How a value merges.**

| the local value is | effect |
|---|---|
| a number, string, `None`, list or tuple | replaces the default whole |
| a dict, over a dict in `betaconfig.py` | merges key by key, at every depth |
| a complete censor style (a dict with a `'type'` key) | replaces the default style whole |

So `detector_backend = { 'nudenet_v3': { 'nn_batch_size': 8 } }`
changes one number and keeps the rest of that block, and
`default_censor_style = { 'strength': 80 }` tweaks one key, while
`default_censor_style = { 'type': 'pixel', 'pattern': 'mosaic',
'strength': 20 }` replaces the style, so a blur's `'method'` never
carries into a pixel style. A list such as a `censor_style` list or
`items_to_censor` is always replaced whole.

A key inside a dict that `betaconfig.py`'s dict does not have is merged
in. Where validation does not check that block's keys (a detector
backend's own block, `person_backend`), it is warned about, with the
closest existing key when there is one, since a misspelt key there would
otherwise be silently ignored. Inside `item_overrides`, reverse mode's
`windows` and `overrides`, validation already rejects a misspelt key, so
a new label or per-label key there (the tuners write them) is not warned
about; `tests/test_shipped_defaults.py` checks each of those maps is
validated.

A key cannot be removed from one of `betaconfig.py`'s dicts here; set
it to its off value instead.

**Visibility.** Every validated run logs one info line,
`local overrides active: encode_crf=21, console_palette='deuteranopia',
detector_backend['nudenet_v3']['nn_batch_size']=8 (from ...)`, with a
value shown when it is short (40 characters or fewer) and its kind
otherwise (`<list of 4>`). The overrides change the effective values
that the cache keys and the stats record read, so a local
`encode_crf` changes the encode key, a local per-label tracking setting
(`min_track_hits`, say) the censor key, and a local `global_min_prob`
the detection key, exactly as editing `betaconfig.py` would
(`tests/test_local_config.py` checks each). Each stats row also lists the overridden names in
`local_overrides`.

**Format.** Plain `name = value` lines in Python syntax, read with
`ast.literal_eval` and never executed. A line that cannot be applied (an
unknown name, an expression, an `import`, a setting set twice) or a file
that does not parse is skipped and printed when anything imports
`betaconfig`, and stops `betatv.py` at validation with the file's name
and line. Importing never fails because of it, since every tool imports
`betaconfig`, including the one that explains the problem.

For a rejected override, correct the reported setting or remove it to use
the next applicable value. A quoted number such as
`global_min_prob = "0.12"` is a string. Use an unquoted finite number in
the allowed range, such as `global_min_prob = 0.12`, then run
`python tools/setup/local_config.py check`. For threshold conflicts,
the CLI and desktop Settings show both values and the exact setting
paths that supplied them, including inherited values. In All Settings,
search for the reported path to find and repair a saved override.

**Working with it.**

```
python tools/setup/local_config.py                every setting, its value, and where it came from (default, local, CLI)
python tools/setup/local_config.py show --backend retinanet_v2 --render-workers 3
                                                  the same with betatv.py's flags applied on top
python tools/setup/local_config.py init           an empty file with a short header (never rewrites one)
python tools/setup/local_config.py set console_palette=deuteranopia encode_crf=21
python tools/setup/local_config.py set detector_backend.nudenet_v3.nn_batch_size=8
python tools/setup/local_config.py unset encode_crf
python tools/setup/local_config.py check          exit 1 if the file has a problem
python tools/setup/local_config.py migrate        move the old machine config in
tools/bench/tune_machine.sh                        measure this machine, then offer to write the results
```

`set` checks a change the way `betatv.py` would and writes nothing if it
would fail; edits keep your own lines and comments, and `unset` deletes
the line. A dotted name sets one key inside a dict setting. Setup
creates the file (header only) and sets `gpu_enabled` in it when the
install does not match `betaconfig.py`'s value. Setup, `tune_machine.sh`
and `migrate` write under a `# --- hardware (written by tune_machine)`
header, so their lines stay apart from yours. `auto_tune.py --apply`
writes its accepted values here too (comment `set by auto_tune <run>`),
and `ab_compare.sh decide` prints the `local_config.py set` command
that adopts its result. No tool writes `betaconfig.py`. The old name
`tools/setup/machine_config.py` still works: it forwards to
`local_config.py` with a one-line note.

**Moving an encoder.** NVENC's quality scale is not x264's, so a local
config that switches between them should set `encode_crf` too, or the
shipped x264 CRF is read as NVENC's cq. Validation warns when it does
not.

**Migrating from the machine config.** `../resources/betaconfig_machine.py`
is no longer read. While it exists, validation, `show`, `check` and
`verify_env.py` print one line naming it and the command:

```
python tools/setup/local_config.py migrate
```

It copies each setting that differs from `betaconfig.py` into the
hardware section, keeping each line's trailing comment, skips the ones
equal to the default, keeps the local value (and says so) where the
local config already sets a different one, validates the result, and
renames the old file to `betaconfig_machine.py.migrated`. It never
overwrites an earlier `.migrated` file. A second run, or a run after an
interrupted one, is a success that changes nothing more.

`BETASUITE_LOCAL_CONFIG` points at another file, or `none` (or empty) to
ignore it, along with the old-file check. The test suite sets `none`, so
tests see the shipped defaults on every machine, and then censors
`exposed_vulva` and `exposed_breast` (`tests/__init__.py`), since most of
it is about censoring.

### Example local config

**Basic censoring.** A fresh install censors nothing: `items_to_censor`
ships empty, and `betatv.py` stops before any detection with a message
naming the setting. One line in `betaconfig_local.py` gives the
censoring the shipped tuning was built for, with the shipped styles
(blur, mosaic, hex and bars, no stickers):

```python
items_to_censor = [ 'exposed_vulva', 'exposed_breast' ]
```

or, without opening the file:

```bash
python tools/setup/local_config.py set "items_to_censor=['exposed_vulva', 'exposed_breast']"
```

**Example.** Copy the choices you want to override.

```python
# BetaSuite local config: your own settings, kept out of git.
# (the header local_config.py init writes)

console_palette = 'deuteranopia'
log_level = 'debug'
detector_backend = { 'nudenet_v3': { 'model_variant': '640m' } }
items_to_censor = [ 'exposed_vulva', 'exposed_breast' ]

reverse = {
    'windows': {
        'face_femme': { 'activates_background': True, 'width_area_safety': 1.0,
                        'height_area_safety': 1.0, 'censor_shape': 'ellipse',
                        'censor_style': { 'type': 'show', 'feather': 0.3 } },
    },
    'person_windows': { 'enabled': True },
}

item_overrides = {
    'exposed_vulva': {
        'censor_style': [
            { 'type': 'blur', 'method': 'box', 'strength': 70, 'feather': 0.10, 'weight': 21.98, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
            { 'type': 'blur', 'method': 'box', 'strength': 85, 'feather': 0.15, 'weight': 21.98, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
            { 'type': 'blur', 'method': 'box', 'strength': 85, 'feather': 0.20, 'weight': 12.09, 'width_area_safety': -0.25, 'height_area_safety': 0.00 },
            { 'type': 'blur', 'method': 'box', 'strength': 100, 'feather': 0.20, 'weight': 21.98, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },

            { 'type': 'sticker', 'dir': '../resources/stickers/vulva/', 'weight': 7.25, 'feather': 0.15, 'width_area_safety': 0.10, 'height_area_safety': 0.10 },
            { 'type': 'sticker', 'dir': '../resources/stickers/vulva/', 'weight': 7.25, 'feather': 0.20, 'width_area_safety': 0.25, 'height_area_safety': 0.25 },
            { 'type': 'sticker', 'dir': '../resources/stickers/vulva/', 'weight': 7.47, 'feather': 0.25, 'width_area_safety': 0.50, 'height_area_safety': 0.50 },
        ],
    },
    'exposed_breast': {
        'censor_style': [
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 40, 'feather': 0.25, 'weight': 2.12, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 50, 'feather': 0.27, 'weight': 4.54, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 60, 'feather': 0.45, 'weight': 4.54, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 70, 'feather': 0.55, 'weight': 4.54, 'width_area_safety': -0.05, 'height_area_safety': -0.05 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 50, 'feather': 0.27, 'weight': 2.12, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 60, 'feather': 0.45, 'weight': 2.12, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },

            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 20, 'feather': 0.25, 'weight': 2.78, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 5.56, 'width_area_safety':  0.10, 'height_area_safety':  0.10 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 5.56, 'width_area_safety':  0.05, 'height_area_safety':  0.05 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 50, 'feather': 0.45, 'weight': 5.56, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 2.78, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 2.78, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },

            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 20, 'feather': 0.25, 'weight': 2.78, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 5.56, 'width_area_safety':  0.10, 'height_area_safety':  0.10 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 5.56, 'width_area_safety':  0.05, 'height_area_safety':  0.05 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 50, 'feather': 0.45, 'weight': 5.56, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 2.78, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 2.78, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },

            { 'type': 'bar', 'shape': 'box', 'color': (0, 0, 0), 'merge': 'none', 'thickness': 1.0,   'feather': 0.15,  'weight': 4.00, 'width_area_safety': -0.35, 'height_area_safety': 0.00 },
            { 'type': 'bar', 'shape': 'box', 'color': (0, 0, 0), 'merge': 'none', 'thickness': 1.0,   'feather': 0.15,  'weight': 4.00, 'width_area_safety': -0.45, 'height_area_safety': 0.00 },
            { 'type': 'bar', 'shape': 'box', 'color': (0, 0, 0), 'merge': 'none', 'thickness': 1.0,   'feather': 0.15,  'weight': 4.00, 'width_area_safety': -0.55, 'height_area_safety': 0.00 },

            { 'type': 'sticker', 'dir': '../resources/stickers/breasts/', 'weight': 2.81, 'feather': 0.25, 'width_area_safety': 0.00, 'height_area_safety': 0.00 },
            { 'type': 'sticker', 'dir': '../resources/stickers/breasts/', 'weight': 5.06, 'feather': 0.15, 'width_area_safety': 0.07, 'height_area_safety': 0.07 },
            { 'type': 'sticker', 'dir': '../resources/stickers/breasts/', 'weight': 5.06, 'feather': 0.20, 'width_area_safety': 0.13, 'height_area_safety': 0.13 },
            { 'type': 'sticker', 'dir': '../resources/stickers/breasts/', 'weight': 5.06, 'feather': 0.25, 'width_area_safety': 0.25, 'height_area_safety': 0.25 },
        ],
    },
}

# --- hardware (written by tune_machine) --------------------------------
gpu_enabled = 1  # set by setup
render_decode_threads = 0  # tune_machine <run>
render_worker_mb_per_megapixel = 230  # tune_machine <run>
encode_video_codec = 'h264_nvenc'
encode_preset = 'p5'
encode_crf = 21
```

What each part does:

| lines | effect |
|---|---|
| `console_palette`, `log_level` | taste: colors without red against green, and a log file that keeps debug lines |
| `model_variant = '640m'` | selects the larger model. Install it in **Models** or follow the [source model setup](SETUP.md#6-models). Other NudeNet settings are inherited |
| `items_to_censor` | selects parts to censor. Other detections can supply evidence for promotion, suppression, and reverse-mode decisions |
| `reverse` | with reverse mode enabled, a visible Female face window can activate the background. Qualifying whole-person outlines are shown separately. The frame style, trigger settings and fade are inherited |
| `item_overrides` | the shipped style mixes with sticker entries added. A `censor_style` list replaces the shipped one whole, so the list has every entry, not only the stickers. The sticker folders must hold your own `.png` files first |
| the hardware section | written by setup and `tune_machine.sh`, so it fits one machine; measure yours rather than copying these |

### `tools/bench/tune_machine.sh`

One command that measures what this machine's hardware settings should
be, on your own footage, and asks before writing them. About 15 to 30
minutes; close anything heavy first. It asks before starting if a betatv
run, the load average or the GPU says the machine is busy.

| stage | what it times | proposes |
|---|---|---|
| inventory | nothing: CPU, memory, GPU and driver, hardware encoders, onnxruntime providers, OpenCV's decoders, the settings in effect | `gpu_enabled`: 1 when onnxruntime has CUDAExecutionProvider and nvidia-smi sees a GPU, 0 when either is missing. Decided, not timed; the later stages run with it |
| detect | ms per frame at batch 1, 2, 4, 8, 16 on the same frames, and whether the detections stay the same | `nn_batch_size` |
| prefetch | the real detection loop with 0, 1, 2 and 4 batches decoded ahead | `detection_prefetch_frames` |
| render | decode + the real chunk encode at several worker counts, each with OpenCV's decoder threads and with the cores shared out, memory sampled | `render_workers`, `render_decode_threads`, `render_worker_mb_per_megapixel` |
| encode | `betabench encode` | `encode_*` |
| scan | `betabench concurrency`'s scan workers | `structure_scan_workers` |

A value is proposed only when it beats the current one by more than 3%,
or by more than the stage's own run-to-run spread when that is larger:
detection times the current batch size again after the sweep, and the
prefetch stage times none ahead first and last. On a Ryzen 9 5900HS / RTX
3070 Laptop the same setting came out 5% apart between two timings, so a fixed 3% bar had
proposed changes that were noise. A near tie goes to the cheaper
setting: fewer workers, a smaller batch, less memory. A batch size that
changes the detections is never proposed. `render_workers` is only ever
raised: the render stage measures the file with the most pixels, and
fewer workers being as fast at 4K says nothing about 1080p, where the
same count would hold back a render that runs fine with more. Large
frames are what the memory cap is for. Render memory is logged by side,
Python (decoders, frames) and the ffmpeg encoders, so a high per-worker
figure points at the part to fix. The render stage measures on
the source with the most pixels, the hardest one to render, skips any
worker count the memory it has measured says will not fit, and proposes
the worst per-worker memory it saw plus 25% for the censoring the bench
leaves out. Output in `../output/benchmarks/tune_machine_<time>/`:
`results.json`, `proposal.json` (with the reason for each value) and the
logs.

---

## Where data lives: `BETASUITE_DATA_ROOT`

Each kind of data has its own folder, where the operating system keeps
that kind for each user, with no admin rights needed:

| Kind | Holds | Linux | Windows |
|---|---|---|---|
| settings | `betaconfig_local.py` | `~/.config/betasuite` | `%LOCALAPPDATA%\BetaSuite\config` |
| data | models, stickers, run-key records, the library catalog (`catalog.sqlite`) | `~/.local/share/betasuite/data` | `%LOCALAPPDATA%\BetaSuite\data` |
| cache | detections, shot cuts, transcodes, file hashes, blurred library thumbnails | `~/.cache/betasuite` | `%LOCALAPPDATA%\BetaSuite\cache` |
| state | logs, stats, benchmarks | `~/.local/state/betasuite` | `%LOCALAPPDATA%\BetaSuite\state` |
| inputs, outputs | `uncensored_vids`, `uncensored_pics`, `source`; `censored_vids`, `censored_pics` | `~/.local/share/betasuite/library` | `%LOCALAPPDATA%\BetaSuite\library` |

On Linux, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME` and
`XDG_STATE_HOME` move them when set to absolute paths. macOS uses
`~/Library/Application Support/BetaSuite/<kind>`,
`~/Library/Caches/BetaSuite` for the cache and
`~/Library/Application Support/BetaSuite/library.noindex` for the videos.

The video folders sit in app data on purpose. What goes in them is
mostly explicit, and the usual video folders are indexed and shown off
by the desktop: file search and media apps list `~/Videos`, Windows
Search indexes the profile's libraries. The app data folders are not
indexed by default (KDE's Baloo skips hidden folders, GNOME's Tracker
indexes only the user folders, Windows Search skips AppData, Spotlight
skips a `.noindex` folder). The video folder is still its own kind,
beside the data folder rather than inside it, so clearing the cache or
app data never touches it. `python3 tools/lib/where.py inputs outputs`
prints where they are, and every run logs them.

Three variables move one kind each. Each must be an absolute path:

- `BETASUITE_CACHE_DIR`: the cache, the large one
- `BETASUITE_INPUT_DIR`: the folders runs read from
- `BETASUITE_OUTPUT_DIR`: the folders runs write to

`BETASUITE_DATA_ROOT` uses a 1.x tree instead: a folder holding
`resources/` and `output/` laid out as 1.x had them. The model, media,
cache and log paths resolve within that tree. The local config stays beside
`betaconfig.py` unless overridden. The data root must be an absolute path to an
existing folder, and it cannot be combined with the three variables
above. A relative value, `~`, or a missing folder stops the run with an
error naming the variable.

Paths in this file and in `betaconfig.py` keep their 1.x names
(`../resources/model/...`, `../output/logs/...`), and the app maps them
to the folders above. Only the `../resources` and `../output` prefixes
are mapped; an absolute path, or any other relative path, means what it
always did. Path settings keep their written value in every cache key.
A model path is part of the detection key and a sticker folder part of
the censor key, and they are resolved only where a file is opened, so
every layout computes the same keys and reuses the same caches.

This covers `log_path`, `stats_path`, `model_path`, sticker `dir` and
`images`, betaconst's folders, and the tools' own output folders.

### `storage_delete_permanently`

What clearing in the Storage view does with the files. `False` (the
default) moves them to the system trash: the freedesktop Trash on Linux
(the home trash, or the disk's own `.Trash-<uid>` for a folder on another
disk), the Recycle Bin on Windows, `~/.Trash` on macOS. A cleared kind can
then be put back from the file manager. A move that would need a copy
across disks is refused rather than done, and nothing is then deleted
instead: the Storage view says so, and this setting is the way to remove
it for good. `True` removes the files outright. Moves no cache key.

"Clear history" on the Storage view has its own "Delete permanently"
box, which starts as this setting and applies to that one clearing only.
Its catalog records (run history, the library list) are deleted for good
either way, since a database row cannot go to the trash.

### `cache_dir`

Moves the cache, the large kind, to another folder (an absolute path).
`None` keeps the operating system's cache folder. Set from the app's
Storage view or with `tools/setup/local_config.py`. `BETASUITE_CACHE_DIR`
wins over it, and under `BETASUITE_DATA_ROOT` the 1.x tree's cache is
used whatever it says. The folders are found when a program starts, so
a change takes effect at the next start; the folder the app used before
is then listed in the Storage view as the previous cache folder, to
delete or keep, and is never moved for you. The setup scripts' own
download cache (`setup-downloads`) lives in the cache folder too. Moves
no cache key: detections found in either folder are the same.

---

## Detector backend

```python
detector_backend = {
    'selected': 'nudenet_v3',
    'defaults': { 'nn_batch_size': 2 },
    'nudenet_v3':   { ... },
    'retinanet_v2': { ... },
}
```

Settings resolve through three tiers, most to least specific:

```
detector_backend['nudenet_v3']['nn_batch_size']   ← this backend's own
detector_backend['defaults']['nn_batch_size']     ← shared default
the adapter's / BetaSuite's built-in default      ← last resort
```

`'defaults'` is the tier for a setting that is model-specific in
principle but for which one sensible value covers every backend that has
not said otherwise.

### `selected`

Which model runs. `'nudenet_v3'` or `'retinanet_v2'`.

Override for one run without editing the file:

```bash
python3 betatv.py --backend retinanet_v2
BETASUITE_DETECTOR_BACKEND_OVERRIDE=retinanet_v2 python3 betatv.py
```

The environment variable wins over the flag, which wins over the file.
That ordering exists so an orchestrator can flip backends across
subprocesses without ever writing `betaconfig.py`, a crash mid-run can
then never leave the file flipped.

### `model_variant` (nudenet_v3, per-backend)

Which export of the model to load.

| Variant | File | Size | Native input |
|---|---|---|---|
| `'320n'` | `v3.4-320n.onnx` | 12 MB | 320x320 |
| `'640m'` | `v3.4-640m.onnx` | 103 MB | 640x640 |

**The analogy.** A model is trained to recognise things at a particular
apparent size, the way you learn to read a page at arm's length. Hand it
a page at four times that size and you are looking at individual letter
strokes, each one perfectly sharp, none of them a word.

**What you see.** Running `320n` at a 1280 blob does not fail. It runs
16x the arithmetic, produces 16x the anchors, and reports boxes that are
systematically smaller and tighter than the same model at 320, because
it is finding sub-features rather than whole objects. Every IoU-based
threshold derived from that output inherits the distortion.

**The shipped default is `320n`**, the model setup downloads. Most of
the shipped per-label tuning (suppression rules, `min_prob`, track gaps,
profiles) was measured on 640m caches, so at 320n it is a starting
point, not a measured optimum; `auto_tune` and `derive_suppression_rules`
re-derive it on your own caches.

**How to pick.** Start at `320n` because it is fast. Move to `640m` when
`320n` misses detections you care about, and measure both:

```bash
python3 tools/bench/betabench.py detect --variants 320n 640m
```

`picture_sizes` defaults to the selected variant's native size, so
switching variants moves the detection size with it automatically.

### `nn_batch_size` (per-backend, with a shared default)

Frames handed to the model in one inference call.

Resolution order:

```
detector_backend['nudenet_v3']['nn_batch_size']   ← explicit
detector_backend['defaults']['nn_batch_size']     ← shared default
1                                                 ← last resort
```

> **Changed.** The module-level `betaconfig.nn_batch_size`
> fallback was removed, but the `'defaults'` tier was deliberately
> kept, unlike `picture_sizes` and `class_suppression`, this is a
> VRAM/throughput knob rather than a statement about what the model
> means, so one sensible value can legitimately cover a backend that has
> not expressed a preference. A stale top-level value is now reported by
> `validate_config()` instead of silently winning.

**What you see.** Nothing, in the output. Higher values trade memory for
throughput. `retinanet_v2` carries 146 MB of weights and hits CUDA
out-of-memory at batch sizes that are comfortable for `nudenet_v3`'s
12 MB export, which is why this is per-backend at all.

**How to pick.** Raise it until you see an out-of-memory error, then
back off one step:

```bash
python3 tools/bench/betabench.py detect --batch-sizes 1 2 4 8
```

> Previously the `retinanet_v2` adapter read the **top-level**
> `betaconfig.nn_batch_size` rather than the per-backend value. Setting
> it in the backend block did nothing: the frame buffer collected two
> frames, handed them over, and the adapter split them straight back
> into two single-image calls, while the output filename said
> `-batch2`. Fixed, with a test that asserts both the invariance and
> that the batching actually happens.

### `nms_iou` (nudenet_v3, per-backend)

How much two boxes must overlap before non-maximum suppression drops the
lower-scoring one. 0.45 is NudeNet's own default.

### `nms_mode` (nudenet_v3, per-backend)

**`'per_class'` (default)**: a detection only suppresses others of the
**same** label.

**`'agnostic'`**: the highest-scoring detection suppresses any
overlapping box regardless of label. NudeNet's own upstream behaviour.

**Margin example.** Two witnesses describing the same corner of a room.
Class-agnostic NMS says only one of them may speak. Per-class NMS lets
both speak and leaves it to a later, better-informed judge, which is
what `class_suppression` is, with per-pair thresholds and a confidence
margin.

**What you see.** Under `'agnostic'`, an `exposed_breast` overlapping an
`exposed_belly` loses whichever scored lower, before anything tunable
gets a say. Under `'per_class'`, both survive to `class_suppression`.

**Why the default changed.** Class-agnostic NMS deletes exactly the
high-IoU cross-label pairs that `class_suppression` exists to arbitrate,
using one global threshold and no margin logic. It is also the most
likely mechanical explanation for `nudenet_v3`'s measured cross-label
IoU distributions sitting an order of magnitude below `retinanet_v2`'s
on identical footage, the overlapping pairs were removed before
anything could measure them. See
[Why the shipped values are what they are](#why-the-shipped-values-are-what-they-are).

### `picture_sizes` (per-backend)

Detection sizes. The model runs **once per size listed**, so two sizes
costs roughly twice the detection time.

Resolution order:

```
detector_backend['nudenet_v3']['picture_sizes']   ← explicit
detector_backend['defaults']['picture_sizes']     ← shared default
the variant's native size                         ← convention
```

The native size comes from the variant; a backend block may set
`model_path` and `native_size` to run a model file of its own.

> **Changed.** The module-level `betaconfig.picture_sizes`
> fallback was removed. A detection size is a property of the model and
> its export, so a single shared number could only ever be right for one
> backend at a time: `nudenet_v3/640m` wants 640, `retinanet_v2` wants
> 1280, and whichever one the shared value matched, the other was
> silently running at the wrong size. A backend that declares neither
> its own `picture_sizes` nor a native size now fails validation with a
> specific message instead of inheriting someone else's number. If you
> still have `picture_sizes` at the top of `betaconfig.py`,
> `validate_config()` will tell you to move or delete it rather than
> ignoring it quietly.

**What you see.** Larger sizes find smaller objects and cost more. For
`retinanet_v2` (trained on variable-size input), 1280 is a reasonable
working value. For `nudenet_v3`, leave it at the variant's native size
unless you are deliberately experimenting, see `model_variant` above.

Running multiple sizes makes [cross-size dedup](#cross-size-dedup)
meaningful; with one size it is a no-op by construction.

---

## Detection sampling

### `video_censor_fps`

How many frames per second of video get detection and tracking. **9** by
default.

**The analogy.** Sampling a conversation. At 9 samples a second you
catch every word; you do not need every phoneme. What you miss is
sub-100ms motion.

**What you see.** This is the single biggest lever on detection time, in
direct proportion: 9 → 18 doubles it. Lower it and fast motion gets
blurrier tracking, because there are fewer real positions between
interpolated ones.

```
video at 25fps, video_censor_fps = 9

frame:   0    1    2    3    4    5    6    7    8    9   10   11
sample:  ●         ●         ●         ●         ●         ●
         └─ detected ─┘  the frames between are decoded past, never
                         run through the model
```

Frames between samples are skipped with `grab()`, which still decodes
them (a compressed frame can only be decoded in order) but skips the
colour conversion and the copy into a numpy array. So the decode cost is
the video's own frame rate and resolution, whatever `video_censor_fps`
is, and raising `video_censor_fps` costs inference time, not decode
time.

### `detection_prefetch_frames`

Frames decoded ahead of the model, on a second thread. **0**, decode and
detect in turn, until a machine measures a gain.

Without it, detection decoded a batch, ran the model on it, and decoded
the next: the GPU waited on the decoder and the decoder waited on the
GPU, so each sampled frame cost decode plus inference. OpenCV's decode
and onnxruntime's run both release Python's GIL, so with a decoder
thread keeping frames ready a sampled frame costs the slower of the two.
The frames, their order and the detections are exactly the plain path's;
a test holds them to it. The person-segmentation pass uses it too.

**Measured, and why it is off.** With CPU work standing in for the
model on a 2-core box it saved 16%. On a Ryzen 9 5900HS laptop (16
threads, RTX 3070 Laptop, onnxruntime-gpu 1.26, OpenCV 4.14) it saved nothing:

| source | none ahead | 1 batch | 2 batches | 4 batches |
|---|---|---|---|---|
| 4096x2160, 60 fps | 61.9 ms/sample | 62.4 | 61.7 | 60.8 |
| 1920x1080, 30 fps | 22.0 | 21.9 | 23.5 | 23.3 |

Both inside run-to-run noise: none ahead, timed again at the end of each
stage, came out 1% and 5% slower than the first time. At 4K the loop is
decode-bound (about 40 ms decoding the frames behind a sample, 22 ms of
model), and the likely reason nothing overlapped is that OpenCV's
decoder already keeps every core busy, so a second thread has no idle
CPU to use; that explanation is not proven. At 1080p decode is about 5
ms of the 22, the most it could ever hide. So the default is 0, and
`tune_machine.sh` proposes it only where it measures a gain larger than
that machine's own run-to-run spread.

Each frame held costs its size in memory: 8 at 4096x2160 is about 210
MB. One batch ahead is the least that hides the decode.

### `global_min_prob`

NudeNet 320n and 640m and the RetinaNet backend keep raw scores
**strictly above** this value for every label. The shipped value is
**0.12**. Set `global_min_prob` in `betaconfig_local.py` to a finite
number from zero up to, but excluding, one. Zero keeps all positive
scores. The floor governs extraction and admission, including NudeNet's
score filtering in both NMS modes.

To upgrade an old local file, remove the retired `candidate_floor` entry
inside `detector_backend['nudenet_v3']`. The loader reports the file,
line, key and value, ignores that entry, and keeps the neighboring
overrides. Set a global value separately if you intend it to apply to
every detector and label.

Lowering the floor admits more boxes for later decisions and can increase
processing time. Keep it below the default starting cutoff and the
effective label starting and enabled continuation thresholds. Validation
checks the relevant variants and reverse scopes. Reverse trigger and
person-evidence thresholds must be at least the floor. To adjust one
label, change its `min_prob` in the intended scope.

The detection key includes the exact floor and, for NudeNet, the exact
`nms_iou`. On upgrade both detectors detect and render again once.
Old keys could group different cutoffs together. Previous outputs,
history and cache files remain available.

---

## Detection and label thresholds

```
  raw model output
        │
        ▼
  global_min_prob      ← every detection, every label, inside the adapter
        │
        ▼
  min_prob             ← per label, when a box becomes censorable
        │  └── min_prob_continue: the lower "keep going" gate
        ▼
  censorable box
```

### `default_min_prob` and per-label `min_prob` (per-backend)

The confidence a detection needs before it can start a censor track.
Its score must exceed the threshold. Set the cutoff below `1` because
even a score of `1` cannot exceed it. If a local setting contains `1`,
lower it or reset it to inherit the cutoff. The default, backend and model
variant supply `min_prob` and `min_prob_continue` independently, in that
order. An active reverse window or censored label overrides only the
keys it sets. Validation checks the resulting pair for every model
variant, including labels with no shared look.

The engine applies these confidence thresholds before profile tracking.
The settings editor and generated reference omit both fields from
video-type profiles. An old local profile that still sets either field
gets a validation error at that path. Remove the entry and keep any
supported profile settings, such as `track_max_gap`. To change admission
for a label, use the detector's or model variant's `item_overrides`, or
the applicable reverse window or censor override. That threshold then
applies to the chosen scope across video types.

**What you see.** Raising it removes marginal detections, fewer false
positives, more missed frames. Lowering it does the reverse. This is the
main efficacy dial.

**How to pick.**

```bash
python3 tools/bench/betabench.py hysteresis
```

reports each label's real score distribution from your cached
detections, and proposes a `min_prob` at the 25th percentile. Whether
that is right depends on whether the bottom quarter was noise or was
real, look at output at two or three values before committing.

### `min_prob_continue` (per-label, per-backend): score hysteresis

The **lower** threshold a detection needs to **continue** an
already-established track. `None` disables hysteresis entirely, which is
the default and is exactly the earlier behaviour. `default_min_prob_continue`
is the value for every label that sets none.

**The analogy.** A thermostat. If it started and stopped heating at the
same temperature it would chatter on and off around the set point, so it
starts at one temperature and stops at a slightly lower one. Same
problem, same fix.

**What you see.** Without hysteresis, a detection hovering near
`min_prob` crosses it back and forth frame to frame and the censor
blinks, even though what is being censored never went anywhere:

```
score:   .62  .48  .57  .46  .61  .59  .44  .58        min_prob = 0.50
         ───  ···  ───  ···  ───  ───  ···  ───
one gate  ON  OFF   ON  OFF   ON   ON  OFF   ON        ← flicker

                                    min_prob = 0.50, continue = 0.35
two gates ON   ON   ON   ON   ON   ON   ON   ON        ← steady
```

A detection at or below `min_prob` but above `min_prob_continue` may
extend a track that already exists. It can never **start** one, so a
low-confidence false positive still cannot appear out of nowhere.

**How to pick.** Somewhere between `global_min_prob` and the label's
`min_prob`. Too close to `min_prob` and it does nothing; too close to
`global_min_prob` and a track can coast on noise for a long time.
`betabench hysteresis` proposes the midpoint. Validation rejects a value
above `min_prob` or at or below `global_min_prob`. The continuation
threshold may equal the effective start threshold. Use `None` to
disable continuation, including when a less specific scope enables it.

---

## Geometry sanity filter

Four optional per-label bounds. All default to `None`, which means the
filter is **off** and cannot remove anything.

| Setting | Bounds |
|---|---|
| `min_area_fraction` | box area / frame area, lower bound |
| `max_area_fraction` | box area / frame area, upper bound |
| `min_aspect_ratio` | box width / box height, lower bound |
| `max_aspect_ratio` | box width / box height, upper bound |

Each has a global default (`default_min_area_fraction`,
`default_max_area_fraction`, `default_min_aspect_ratio`,
`default_max_aspect_ratio`) that a label without its own value uses.

**The analogy.** A coin sorter. Confidence asks "does this look like a
coin?" The geometry filter asks "is it coin-sized?", a different
question, a cheap one, and it catches things the first question waves
through.

**What it is for.** A detector occasionally latches onto the wrong thing
at the wrong scale, and does so confidently. Confidence cannot separate
these from real detections. Shape can:

```
1920 x 1080 frame

┌──────────────────────────────────────────┐
│                                          │
│   ┌──┐                                   │   ← 40x40 = 0.0008 of frame
│   └──┘    real detection                 │      plausible
│                                          │
│   ┌────────────────────────────────┐     │
│   │                                │     │   ← 1200x800 = 0.46 of frame
│   │   "exposed_vulva", score 0.81  │     │      the model found a torso
│   │                                │     │
│   └────────────────────────────────┘     │
│                                          │
│   ▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭▭             │   ← 600x20, aspect 30:1
│                                          │      not a body part
└──────────────────────────────────────────┘
```

`max_area_fraction: 0.05` removes the middle one.
`max_aspect_ratio: 3.0` removes the bottom one.

**What you see.** Fewer large spurious censor blobs. The risk is
symmetric: a bound that rejects something you wanted is worse than no
bound at all, because it fails silently.

**How to pick.** There is no defensible universal default, the right
numbers depend on your footage's framing. Derive them:

```bash
python3 tools/bench/betabench.py geometry --frame-width 1920 --frame-height 1080
```

It reports the observed p1/p50/p99 per label from your cached detections
and proposes bounds widened past the tails. Start with
`max_area_fraction` alone: the "model found a torso" case is the one
this reliably catches.

Validation rejects bounds that cannot both be satisfied, since that
would make every detection of the label violate a bound without looking
broken.

### `geometry_action`: what a violation DOES

**This is the setting that makes the filter safe to turn on**, and it
exists because of a specific failure that took geometry out of service.

A `max_area_fraction` bound **cannot distinguish a correct close-up from
a torso misfire.** Both are simply large. When a violation meant "drop
the detection", the close-up got **no censor at all**: a worse outcome
than the misfire it was trying to prevent.

Measured with `exposed_breast`'s own suggested cap (0.123238, betabench's
p99 × 1.25) on a 1080p frame:

| case | area of frame | old behaviour |
|---|---|---|
| normal breast | 1.1% | kept |
| p99 breast | 10.3% | kept |
| **close-up breast** | **32.4%** | **dropped → uncensored** |
| torso misfire | 40.0% | dropped |

And it is the common case, not an edge one: on a real 10-file run the
largest detection of **every** censored label sat 2.0× to 4.1× above its own
suggested cap.

| action | what happens |
|---|---|
| `drop` | remove the detection. Default for **min** bounds, a 6px box carries no coverage worth keeping. |
| `clamp` | **default for max bounds.** Shrink the box to the limit, keeping its centre and aspect ratio, and censor that. |
| `flag` | keep the box unchanged and count it. For measuring a candidate bound before trusting it. |

```python
'exposed_breast': {
    'max_area_fraction': 0.123238,
    # the shipped default; spelled out here for clarity
    'geometry_action': { 'min': 'drop', 'max': 'clamp' },
},
```

A single string applies to every violation; the `{'min':…, 'max':…}`
mapping form exists because the right answer genuinely differs by
direction. `default_geometry_action` in `betaconfig.py` is the value for
every label that does not set its own.

**The analogy.** A smoke alarm that cuts power to the whole house when it
smells smoke. It technically responds, but the failure mode is worse than
the fault it detects. Clamping is the alarm that just makes noise.

Under clamp a misfire becomes a roughly correctly-sized censor near the
right place, and a close-up is censored slightly small. Both beat
nothing. `too_small` and `too_tall` cannot be fixed by shrinking, so
under `clamp` they keep the box unchanged and let the count record it,
`clamp` means "never delete coverage", and deleting anyway would be
dishonest.

Counts are keyed `<label>:<reason>:<action>`, so the stats line says what
was done, not just what was found.

### Measuring a bound before you trust it

```bash
python3 tools/analysis/analyze_geometry_impact.py
```

This is the tool whose absence let a bad bound ship unnoticed. For each
candidate value it reports how many real cached detections violate it and
**where those violations sit relative to the bound**, which is what
separates a discriminating bound from a blunt one:

- violations clustered **far** past the bound (median 2×+) → it is
  catching outliers, which is what a sanity filter is for
- violations starting **just** past it and running continuously upward →
  it is cutting through the middle of your real distribution, and no
  action setting makes that a good bound

On the current 10-file corpus every candidate lands in the second
category (median 1.1× to 1.5× past the bound), which is why **no geometry
bounds are set in the shipped config.** The filter is now safe to enable;
the data does not yet justify a bound.

---

## Class suppression

In the desktop app, open **Settings → Other → Advanced → Label suppression**.
You can also search for Label suppression in All settings. Choose the
detector, then add a rule for the label to suppress. Set **Suppressed by**,
the score condition and minimum overlap. For **Confidence advantage**,
enter a margin. **Both above their cutoffs** shows the effective value for
each label when the detector and variant are active and the draft is valid.
Choose the link for a part, such as **Edit Covered breasts cutoff**, to jump
to the setting supplying that value. A cutoff can affect which detections are
suppressed even when no censor is applied directly to that part.
Expand **Source** to see which overrides are in effect. See
[cutoff precedence](docs/explanations/precedence.md#detector-cutoffs-and-suppression).

Select **Require a unique match** to require exactly one eligible detection
on each side of the pair. Leave all variants unchecked to apply the rule to
every variant. **Remove** removes a rule, including a shipped rule.
**Reset to default** restores the shipped rules for that detector. Review
the draft and choose **Apply** to save it, or discard it to keep the saved
behavior. Existing 640m face rules display their equivalent score condition,
unique matching and variant. Editing those controls saves the expanded rule.

```python
'class_suppression': {
    'exposed_breast': [
        { 'suppressed_by': 'covered_breast', 'min_iou': 0.55, 'margin': 0.10 },
    ],
}
```

Reads as: **`exposed_breast` is suppressed by `covered_breast` when a
`covered_breast` detection at the same instant overlaps it by at least
0.55 IoU AND outscores it by at least 0.10.**

Every rule names a different `suppressed_by` label and sets `min_iou`
between 0 and 1 inclusive. Both detections must occur at the same instant.
Equality at the overlap limit counts. Set one rule per directed pair.

- `condition='margin'` (default) requires `margin` from 0 to 1 inclusive.
  The suppressor's score minus the target's score must reach that value.
  Zero allows ties
- `condition='both_above_threshold'` requires each original score to exceed
  that label's effective `min_prob`. Omit `margin` for this condition
- `require_unique_match=True` requires each box to have exactly one eligible
  partner for this rule. The default is false. All matches use the original
  candidates, including labels you have chosen to leave visible
- `variants` limits a rule to a nonempty list of distinct model variants
  for this backend. Omit the list for all variants or for RetinaNet

BetaSuite checks every model variant before saving. It rejects a loop
when all its rules can match at once and remove every box in the loop.
For example, the shipped NudeNet rule lets a covered breast detection
scoring 0.90 suppress an overlapping exposed breast detection scoring
0.60. A rule in the opposite direction using both cutoffs could then
remove the covered detection too. A unique match still allows this
when there is one box of each kind.

Remove one of the listed rules or apply the opposing rules to different
variants. Two zero margins can both match a tie. Two positive margins
are safe together because each would require a different higher score.
If you edit the local file by hand, repair any reported loop before running.

Through `config.set`, write the entire
`detector_backend.nudenet_v3.class_suppression` setting. Read it first with
`config.get` and keep the other saved target entries and sibling rules.
The example below shows just the entry to add or edit in that mapping.
For a target that already has rules, retain its other rules in the list
and replace any existing rule for the same pair. Use an empty list for a
target to remove all its rules, including inherited ones. Omitting a target
can drop its saved override and restore its shipped rule.

```json
{
  "exposed_breast": [{
    "suppressed_by": "covered_breast",
    "condition": "both_above_threshold",
    "min_iou": 0.5,
    "require_unique_match": true,
    "variants": ["320n"]
  }]
}
```

Set `detector_backend.nudenet_v3.item_overrides.exposed_breast.min_prob`
and `detector_backend.nudenet_v3.item_overrides.covered_breast.min_prob`
to 0.4. After restarting, check the saved rule with `config.get`. At 320n,
one exposed box scoring 0.9 and one covered box scoring 0.6 at IoU 0.5
leave the original covered box and score. Raising its cutoff to 0.6
keeps both candidates at suppression. A second eligible partner on
either side also keeps both. At 640m this rule has no effect.

Variant overrides take precedence over backend cutoffs. Active reverse
window or censor overrides apply last. Structure profiles affect tracking
after admission. The raw detection floor stays independent at 0.12 by
default. Run `python3 tools/analysis/dump_config.py` to check the active
rules and cutoffs.

NudeNet 640m has one additional rule under `face_femme`:

```python
{ 'suppressed_by': 'face_masc', 'condition': '640m_face_thresholds', 'min_iou': 0.975 }
```

This saved shorthand means `both_above_threshold` with
`require_unique_match=True` and `variants=['640m']`. It accepts only
the suppression label and overlap alongside the condition. At the same instant, both
scores must strictly exceed their effective `min_prob` values (Female
face 0.30, Male face 0.14 by default). Each box must have exactly one
eligible counterpart with intersection over union at least `min_iou`.
The pair keeps the original Male face score and box. Selecting only
Female face leaves that pair uncensored. The surviving detection still
has to qualify independently for a reverse trigger or a person window.
Below the overlap cutoff, each detection stays eligible for its own
label. This preserves Female face coverage when the boxes nearly match,
including coverage between video samples. An explicit `min_iou` of
0.95 still applies if configured.

Set a different Male face cutoff in
`detector_backend['nudenet_v3']['variants']['640m']['item_overrides']['face_masc']`.
This changes rendering, including decisions that use an unselected face
as evidence.

**Seeded style compatibility.** Earlier 640m runs in both NMS modes
skipped a random draw for a Male face scoring at or below 0.15. To keep
the same sticker choices and weighted effects for unrelated labels,
the renderer reconstructs those draw positions in a separate sequence.
The archived 0.15 records how those runs consumed random numbers.
It cannot change effective settings, discard detections or remove boxes
from tracking or rendering. For example, a Male face scoring 0.145
clears the shipped raw and label thresholds and keeps its original
score and geometry even when its draw is absent from that sequence.

Rules are **per-backend**, resolved as
`detector_backend[<name>]['class_suppression']` →
`detector_backend['defaults']['class_suppression']` → `{}`.

> **Changed.** The module-level `betaconfig.class_suppression`
> fallback was removed. Label vocabularies differ between models, so a
> shared ruleset can name classes a backend has never heard of, and an
> IoU threshold calibrated against one model's box geometry says nothing
> about another's. A stale top-level ruleset is now reported by
> `validate_config()` rather than silently applying to whichever backend
> happened to leave the key out.

**The analogy.** Two witnesses describing one object. If they are
looking at clearly different places, both can be right. If they are
looking at the same place, the one who is markedly more certain wins,
and *markedly* is what `margin` sets. IoU decides "same place"; margin
decides "clearly more certain".

**What you see.**

```
IoU 0.03, two real adjacent things          IoU 0.85, one thing, two labels
┌────┐                                       ┌──────┐
│    │┌────┐                                 │┌─────┴┐
└────┘│    │                                 └┤      │
      └────┘                                  └──────┘
  suppression should NOT fire                suppression SHOULD fire
```

Real overlap data is usually bimodal: a low-IoU cluster of genuinely
adjacent objects and a high-IoU cluster of same-spot confusion.
`min_iou` goes in the valley between them.

**The asymmetry to keep in mind.** Some suppressor labels
(`exposed_chest`, `exposed_armpits`, `exposed_anus`) are not in
`items_to_censor`. Firing a rule against one of those leaves the spot
**completely uncensored** rather than censored under another label. That
is a deliberate, accepted trade, and it is why several rules are tuned
stricter than the raw data alone would support.

**How to pick.**

```bash
python3 tools/bench/betabench.py suppression
```

retains rules with individual cutoffs, variant limits or unique matching.
For ordinary margin rules it reports the per-pair distributions and proposes
both thresholds: `min_iou` at the valley between the side-by-side and
same-spot clusters, and `margin` as the median lead the suppressor holds
on the same spot. A pair with no same-spot cluster gets no suggestion,
because a rule there would mostly remove real detections. It then runs
every configured rule through the production suppression function, as
configured and as suggested, and prints how many renderable detections
each removes and what share of those removals sat side by side (IoU
under 0.20) with the detection that removed them. Below those, each
same-spot pair that has no rule yet is listed as `not configured`, with
how many renderable detections adding the suggested rule would remove.
Add one pair at a time and look at the output: a suppression rule
removes real detections when it is wrong.

> **In the config: rules dropped or narrowed on the side-by-side share.**
> On a 145-file library (640m @640) the bench put 97 to 100% of the
> removals by four `exposed_vulva` rules side by side and found no
> same-spot cluster for any of them: `<-face_femme` (2,407 renderable
> removals), `<-exposed_belly` (1,953), `<-exposed_breast` (405) and
> `<-covered_breast` (18). They were removing real vulva detections that
> sat next to a face, a belly or a breast. `<-face_femme` was also seen
> by eye: on lesbian oral footage the vulva showed through, or blinked
> uncensored inside a censored track, whenever a face beside it
> outscored it, and the run stats put 46 files behind its removals,
> led by the lesbian and licking titles. All four are dropped, which can
> only add censors. `exposed_breast<-exposed_buttocks` (26% of 11,384
> removals side by side) moves to the bench's suggestion, `min_iou`
> 0.175 and `margin` 0.133, which keeps the same-spot removals and stops
> about 3,600 side-by-side ones.

### Pairs never proposed: built in, and `class_suppression_refused`

The bench suggests a rule wherever a pair's overlaps form a same-spot
cluster, and it cannot tell a mislabel from two body parts that really
do share a spot: it sees overlap and scores, nothing else. So some pairs
are never proposed, by the bench, the suppression A/B or
`derive_suppression_rules.py`.

**Built in, for every backend and every user**
(`betautils_detector.UNSAFE_SUPPRESSION_PAIRS`, each with its reason):

| pair | why a rule here is wrong |
|---|---|
| `exposed_vulva<-exposed_penis` | in penetration the penis sits on the vulva; removing this rule fixed a missed censor |
| `exposed_vulva<-face_femme` | in oral sex a face beside the vulva is two real things, and the rule removed the vulva censor then |
| `exposed_vulva<-exposed_buttocks` | anatomy, not a competing claim about one object: about 90% of vulva detections would sit behind the gate |
| `exposed_vulva<-exposed_feet` | the same shape as buttocks, smaller |

These were once shipped as config, one deleted line away from being
proposed again; the anatomy is the same for everyone, so they are code.
A rule for one of them can still be written by hand in
`class_suppression`, and validation warns on every run that it removes
the censor when both are really there. `retinanet_v2` shipped two of
them (`face_femme` and `exposed_penis` suppressing `exposed_vulva`),
which are removed for that reason.

**Your own**, per backend:

```python
detector_backend = { 'nudenet_v3': { 'class_suppression_refused': [ 'exposed_breast<-exposed_chest' ] } }
```

Pairs, written `'label<-suppressor'`, that you have decided against,
added to the built-in ones. Empty as shipped. A pair listed here is
never proposed as an addition and is marked "refused" in the bench
report. It changes nothing a run renders, so it is not part of the
censor key. `ab_compare.sh decide` prints the `local_config.py set`
command for this list with every addition your verdicts turned down
added to it (the built-in pairs are never repeated there).

**Looking at the output** is what `tools/tuning/ab_compare.sh` is for
(`suppression_ab.sh` is the same tool with the suppression experiment
picked). It puts the config as it is beside one proposed change on your
own footage. What changes is an *experiment*:

| experiment | the proposed side |
|---|---|
| `suppression` | `betabench suppression`'s suggestions: each configured pair retuned where there is a same-spot cluster, dropped where the bench measured none, kept where there were too few overlaps to measure; plus each same-spot pair with no rule yet, added at its suggested values, unless it is in `class_suppression_refused` or its suppressor wins under 20% of those overlaps (`AB_ADDITIONS=0` turns additions off) |
| `min_track_hits` | the values auto_tune flagged "worth judging by eye" in the newest analysis run |
| `confirm_score` | auto_tune's flagged `confirm_score` values, or 0.5 for every censored label when it flagged none |
| `match_distance` | auto_tune's tightening candidate (see `match_distance_multiplier`) |
| `cut_bursts` | the shot-cut burst merge, from `analyze_cut_bursts`' best variant |
| `tracking` | any per-label setting, named in `AB_SET` (`exposed_breast.match_distance_multiplier=0.75`) |

One command runs a whole round: `bash tools/tuning/ab_compare.sh`. It
asks which experiment, replays every cached video both ways, ranks the
videos by box-seconds censored on one side and not the other, and
renders the top two (`AB_VIDEOS`) at the windows where they differ most:

| file | what it shows |
|---|---|
| `*_diff.mp4` | outlines, no censoring: grey where both sides censor, orange where only the config does, magenta where only the change does |
| `*_ab.mp4` | the real censor on each side, the config on the LEFT, the change on the RIGHT |

**Judging it one change at a time.** A clip can show several changes at
once, so the tool works out which one made each difference (for
suppression, the observer reports which rule dropped each detection;
for a per-label setting, the label's own change) and writes it down:

- `clips.md`: for each clip, one row per moment (one label, one
  stretch of time) with what differs, the cause, and what the proposal
  does to it. What differs is one of three things: RIGHT censors and
  LEFT is bare, LEFT censors and RIGHT is bare, or both censor with
  boxes in different places or sizes (`both differ`: pick the side
  whose box covers the body part). A box the other side covers with an
  overlapping but different box counts as `both differ`, never as one
  side bare. In a suppression run the change column describes the rule:
  `dropped` means the proposal deletes that rule from the config. A
  `RIGHT only` row with cause `exposed_breast<-face_femme` and change
  `dropped` is a breast censor the current rule removes near a face,
  which the proposal would draw. A rule marked `added` only ever shows
  as `LEFT only` rows: the censors it would take away, so the question
  each row asks is whether that censor was on the right thing.
  "tracking" means no single change: a knock-on effect nearby
- `feedback.csv`: one row per moment, with a `verdict` column:
  `right` (the RIGHT side looks right there), `left` (the LEFT side
  does), `same`, or blank. Row ids (`v1c3.2`) also work in chat.
  Running `explain` again replaces a `feedback.csv` with no verdicts
  yet, and leaves one with verdicts alone (writing
  `feedback_template.csv` beside it)

Once the clips are rendered the round asks what next: judge the clips
now, render the two chosen videos whole on both sides first (hours), or
stop. Judging comes before the whole-video renders, so a terminal that
closes during those hours costs no verdicts. Judging waits while you
watch the clips and fill in verdicts (and waits again if `feedback.csv`
still has none), then decides: each change takes the side its verdicts
favour (a tie or no verdict keeps the config), `chosen.json` is written,
and the config lines to paste are printed. It then offers to delete the
round's renders (its ranking, `clips.md`, `feedback.csv` and
`chosen.json` stay; `tools/maintenance/cleanup_output.sh` does the same
for older rounds), and then a **confirm
round**: the chosen side against the config on videos you have not
judged yet, like an eye exam narrowing in. Every round's folder is
`../output/benchmarks/ab_<experiment>_<timestamp>/`.

**Picking a round up again.** `bash tools/tuning/ab_compare.sh resume`
(the newest round, or name its folder) reads how far the round got from
its folder and carries on from the first unfinished step: explain,
clips, the judge-or-render choice, deciding, the confirm offer. Every
finished file is kept, a half-rendered whole video resumes from its
finished chunks, and a video whose files are all there is not replayed
at all. Ranking is the one step it cannot resume; a folder without
`ranking.json` needs a new round.

The pieces also run on their own, on the newest run or a named one:
`ab_compare.sh explain`, `decide` and `confirm`. A confirm round keeps
the earlier round's focus unless `AB_FOCUS` names another, and it only
re-tests the changes that won: a rule the verdicts kept as configured
needs a fresh round, not a confirm round, to be seen again. `AB_FOCUS=exposed_vulva`
ranks videos and picks windows by that label's differences only, which
is how a breast-heavy library still gets a vulva round
(`analyze_label_content.py` lists which videos show which label).
`AB_PROPOSED=side.json` tests any other proposal; `AB_FULL=1` also
renders the chosen videos whole. A round never spends two of its videos
on the same footage: a video whose runtime and labelled seconds match
one it already picked (or one an earlier round showed) is skipped with a
log line, since a library can hold one compilation under two names
(`analyze_label_content.py` lists those pairs). Unattended, a round stops after the
clip renders (the whole videos too with `AB_FULL=1`); run `resume` when
you are back. Every sample
rate's caches are ranked, so quick-cut videos detected at 18 fps are
included. Nothing touches `betaconfig.py`.

> **Earlier suggestions were wrong.** Pairs were formed by
> timestamp alone, so every video's boxes at t=12.0s were compared with
> every other video's, and `min_iou` was the 25th percentile of all
> overlaps, which sits inside the side-by-side cluster by construction.
> On one 56-video library that was 6.3M "overlaps" for
> `exposed_breast<-face_femme` against 49k real ones. The `nudenet_v3`
> rules derived from it ("used unmodified", below) came from that
> output. Re-run the bench before trusting any of them; one full run
> removed 16,780 renderable breast detections for overlapping a
> face, 16,812 for overlapping a belly and 22,860 for overlapping a
> covered breast, and `analyze_suppression_pairs.py` puts the bulk of
> the face and belly overlaps at IoU 0.01 to 0.05.

> **Decided: breast rules, by eye.** One suppression round (no focus,
> cut-burst merge on) on the two most-changed videos, both compilations,
> 12 clips, 128 moments judged:
>
> | rule | right | left | same | decision |
> |---|---|---|---|---|
> | `exposed_breast<-face_femme` | 40 | 1 | 13 | **dropped** |
> | `exposed_breast<-exposed_belly` | 2 | 0 | 3 | **dropped** |
> | `exposed_breast<-covered_breast` | 3 | 0 | 0 | **retuned** to `min_iou 0.425`, `margin 0.081` |
> | `exposed_vulva<-exposed_breast` | 0 | 2 | 2 | kept |
> | `exposed_vulva<-exposed_belly` | 0 | 2 | 0 | kept |
> | `exposed_vulva<-exposed_anus` | 0 | 1 | 2 | kept |
> | `exposed_breast<-exposed_chest` (addition) | 0 | 0 | 1 | not added, not refused |
>
> RIGHT was the proposal. The face and belly rules were the two the
> bench measured removing 16,780 and 14,295 renderable breast
> detections, 99% of them with the face or belly beside the breast
> rather than on it; on screen those were real breasts left bare beside
> a face. `exposed_breast<-exposed_buttocks`'s retune, the vulva rules'
> drops and the `exposed_vulva<-covered_vulva` addition had no rows, so
> they stay as configured until a vulva-focused round
> (`AB_EXPERIMENT=suppression AB_FOCUS=exposed_vulva`) puts them on
> screen; the vulva evidence above is 1 to 4 rows a rule. 56 "tracking"
> rows (33 right, 5 left, 18 same) were knock-on effects and decide
> nothing. Applied to `betaconfig.py`. The censor key
> moved, so the next run re-renders.

> **Decided: vulva rules, by eye.** A vulva-focused round
> (`AB_FOCUS=exposed_vulva`) on two compilations, 12 clips, 83 moments
> judged:
>
> | rule | right | left | same | decision |
> |---|---|---|---|---|
> | `exposed_vulva<-covered_vulva` (addition, `min_iou 0.425`, `margin 0.065`) | 12 | 0 | 1 | **added** |
> | `exposed_vulva<-exposed_anus` | 1 | 0 | 24 | **dropped** |
>
> The addition removes a vulva censor where the model reads the same
> spot as covered and is more sure of it. The anus drop rests on one
> moment by eye, 24 alike; the bench agrees (the rule
> removed 1,833 renderable vulva detections, 73% with the anus beside
> the vulva rather than on it), and dropping a rule can only add
> censors. 45 "tracking" rows (10 right, 35 same) decide nothing.
> `exposed_vulva<-face_femme`, `<-exposed_breast`, `<-exposed_belly`
> and `<-covered_breast` had no rows: together they removed about 1,165
> renderable vulva detections library-wide, 98% to 100% of
> them side by side, too rare to land in two videos' clips. They stay as
> configured. `exposed_breast<-exposed_buttocks`'s retune and the
> `exposed_breast<-exposed_chest` addition had no rows either.

`margin` semantics validation enforces:

- `margin < 0`: **error**. It would let the suppressing label be *less*
  confident and still win, which inverts the entire premise.
- `margin == 0.0`: **warning**, not an error. It is sometimes the
  honest data-driven answer (when the suppressing label rarely
  outscores the suppressed one, a positive margin guts the rule rather
  than refining it), so a reviewed 0.0 can ship, but a copied-in one
  gets flagged.

---

## Class promotion

Photos and videos combine all detection sizes for a frame, remove
cross-size duplicates, then apply promotion, geometry limits, relevance
and suppression in that order. An unselected part can supply evidence
without being drawn. A photo must clear the label's starting threshold
because it has no track to continue.

Suppression's inverse. Suppression *drops* a detection when a competing
label says it is something else; promotion *relabels* a detection when
corroborating evidence says it is something more specific.

**The analogy.** A second opinion. A covered_vulva detection on its own
is a diagnosis of "probably clothed". The same detection with an
exposed_penis laid across it is a different diagnosis, and promotion is
the rule that says which second opinions change the answer.

**The motivating case.** NudeNet reports penetration as `covered_vulva`,
because the penis is what is covering it. On the 640m caches
`covered_vulva` outnumbered `exposed_vulva` 1.29:1, and a quarter of
`covered_vulva` detections score below the label's own `min_prob`.
Lowering that `min_prob` catches them and every clothed crotch with
them. Promotion asks for corroboration instead.

```python
'class_promotion': {
    'exposed_vulva': [                       # the label a box BECOMES
        { 'from': 'covered_vulva',           # the label it was
          'min_prob': 0.30,                  # source score floor
          'requires': [                      # corroborating evidence
              { 'label': 'exposed_penis',
                'min_prob': 0.30,            # evidence score floor
                'min_source_overlap': 0.10 },# share of the SOURCE box covered
          ],
          'requires_mode': 'any',            # 'any' (default) or 'all'
          'duplicate_iou': 0.5 },            # see below
    ],
},
```

Per-backend, like `class_suppression`, and for the same reason.

**What happens to a promoted box.** Its label changes; its position,
size and score do not. It is then filtered, suppressed, tracked and
styled entirely as the target label. Promotion runs first, before the
geometry filter and suppression, so the target's own rules all apply.

**A target nothing renders.** Validation stops a run where a rendered
label would be promoted into one that is not rendered (not in
`items_to_censor`, or in reverse mode not a window or censored label):
those boxes would lose their censor. A rule whose source and target are
both unrendered loses nothing and is not an error, so a config that
censors nothing still validates with the shipped `covered_vulva` rule.

**Two overlap measures, and why.** IoU divides by the union, so a size
mismatch drags it down even when one box fully covers the other:

```
small vulva box, long penis box across it

      ┌──┐
      │▓▓│  ← penis (long)
    ┌─┼──┼─┐
    │ │▓▓│ │ ← vulva: 100% covered
    └─┼──┼─┘
      │▓▓│
      └──┘
IoU ≈ 0.15          min_source_overlap = 1.00
```

`min_iou` measures "are these the same size and place"; that is the
right question for suppression and the wrong one here.
`min_source_overlap` asks how much of the *source* box the evidence
lands on. Give either or both; give neither and any overlap at all
counts.

**`'overlap': 'anywhere'`, co-presence in the frame IS the evidence.**

Both spatial measures answer *"are these the same object?"* Sometimes the
question is *"what kind of scene is this?"*, and then any spatial test is
the wrong instrument.

Measured on 9 real caches (488k detections, 9,302 `covered_vulva` above
0.3): only **18.9%** had any of `exposed_penis` / `exposed_vulva` /
`exposed_anus` live at the same instant, and of those, **91% had zero
pixel overlap with it.** An overlap-based rule promoted **1** detection
across the entire corpus. Requiring only co-presence promotes **1,452**.

```python
'requires': [
    { 'label': 'exposed_penis', 'min_prob': 0.30, 'overlap': 'anywhere' },
    { 'label': 'exposed_vulva', 'min_prob': 0.30, 'overlap': 'anywhere' },
    { 'label': 'exposed_anus',  'min_prob': 0.30, 'overlap': 'anywhere' },
],
```

**The analogy.** Asking whether it is raining by checking whether a
raindrop has landed on *your own shoe*. The drop on the shoe proves it;
its absence proves nothing. Looking out the window, is there rain
anywhere in view, is the question you meant.

`'anywhere'` is anywhere in **space**, not in time: evidence is still
same-instant only, and the evidence `min_prob` and `duplicate_iou` still
apply. It cannot be combined with `min_iou` or `min_source_overlap`,
validation rejects that rather than silently ignoring one of two
contradictory settings.

It is not `'always'`. On the same corpus **82.8%** of `covered_vulva`
detections had no qualifying evidence anywhere in frame and were not
promoted, which is the intended outcome: see below.

**`duplicate_iou`.** If the model has already found the object as the
target label (a real `exposed_vulva` overlapping the `covered_vulva` by
at least this IoU), nothing is promoted. Two boxes for one object means
two tracks and two styles.

**Additive by construction.** Promotion never removes a detection and
never moves one. A box is relabelled rather than copied because the
source label may itself be censored, and a copy would draw two censors
over one object.

**The log line is the tuning feedback.** Every run prints, per rule:

```
promotion exposed_vulva<-covered_vulva: 34 promoted, 5 already covered, 120 lacked evidence
```

Only source boxes that cleared the rule's `min_prob` are counted. Lots
of "lacked evidence" with no visible change means the evidence gate is
doing its job or is too tight; loosen `min_source_overlap` first. Lots
of promotions over clothing means the evidence is too loose; raise the
evidence `min_prob`.

Omit `min_prob` on the promotion rule or any evidence entry to accept
every surviving score for that check. An explicit value at or below
`global_min_prob` has the same effect and produces a startup warning.

**Two interactions worth knowing before tuning.**

- **The target's `min_prob` still applies.** A promoted box keeps the
  source's score, so a rule `min_prob` below the target's own `min_prob`
  promotes boxes that are then dropped. The log will report promotions
  and the render will show nothing.
- **Evidence that also suppresses the target defeats itself.** If
  `exposed_vulva` is suppressed by `exposed_anus`, a rule using
  `exposed_anus` as evidence promotes a box that the same overlap then
  deletes. Validation warns about this pairing. It is why the shipped
  rule uses only `exposed_penis`, which was deliberately removed from the
  vulva suppression rules.

**The shipped rule is a starting point, not a measurement.** None of
the six current preview caches contain a `covered_vulva` overlapped by an
`exposed_penis`, so these values have not been checked against real
penetration footage. Run a file that has it and read the log line.

Validation rejects unknown keys in a rule. That is deliberate: a
misspelled `requires` would otherwise mean "no evidence needed" and
promote every `covered_vulva`.

### covered_vulva and penetrative content

The concrete case the whole promotion mechanism was built for, and a
worked example of picking the right lever.

**The problem.** Penetration often reads to the model as
`covered_vulva`, the penis *is* covering it. So censoring
`covered_vulva` catches penetration. It also catches every ordinary
clothed crotch in the corpus, which is over-censoring.

**Why `min_prob` cannot fix it.** On the real 10-file run
`covered_vulva`'s score distribution is broad and ordinary: p5 0.250,
p25 0.439, median 0.599, p95 0.734. There is no threshold anywhere in
that range that separates "clothed crotch, leave it" from "penetration,
censor it", because **the score does not encode the distinction.** The
context does.

> Turning up `min_prob` here is deciding whether to bring an umbrella
> from how confidently you can see the sky. The confidence is not the
> question; whether there are clouds is.

**Its style applies only if you censor it directly.** The shipped
`item_overrides['covered_vulva']` style is used when `covered_vulva` is
in `items_to_censor`. Promoted boxes are `exposed_vulva` by then and take
that label's style.

**Why its style list is blur only.** A sticker reads as a deliberate,
playful cover-up. `covered_vulva` also fires on ordinary clothed crotches,
and a sticker there looks like a mistake rather than a censor; a blur
reads as a censor either way.

**The shipped answer.** `covered_vulva` is **not** in
`items_to_censor`. Instead it is promoted to `exposed_vulva` when a
penetration-context label is present anywhere in frame:

```python
'class_promotion': {
    'exposed_vulva': [
        { 'from': 'covered_vulva', 'min_prob': 0.30,
          'requires': [
              { 'label': 'exposed_penis', 'min_prob': 0.30, 'overlap': 'anywhere' },
          ] },
    ],
},
```

**Why penis only (since 1.3).** The rule first shipped with
`exposed_vulva` and `exposed_anus` as evidence too, as stand-ins for
"this is a sex scene". On a 35-minute full run of a multi-subject file
that made covered_vulva visibly over-censored, and the numbers say why:

| evidence | promotions it drove | where it sat |
|---|---|---|
| `exposed_vulva` present | 6,303 of 6,534 (96%); 4,574 on its own | median 6.9 box-sizes away, 0% within 1.5 |
| `exposed_anus` present | 1,910 | median 7.0 box-sizes away |
| `exposed_penis` present | 69 | median 4.8 box-sizes away |

98.5% of the promoted boxes touched no evidence box at all. An exposed
vulva elsewhere in frame is usually a **different subject**: another
pane of a split-screen, or another person. Across 55 preview slices the
same pattern concentrated in exactly the split-screen files (105, 83,
41 and 22 promotions, falling to 11, 2, 0 and 6 without vulva evidence).
And promotions mostly added a second censor where one already was: on
that file the moments carrying a vulva censor barely moved (15,893 to
15,392 sampled moments) while vulva censor boxes fell 30% (38,454 to
26,837) and their area 37%.

Penetration is what the rule exists for, and the penis is its evidence.
`'anywhere'` can still misfire on split-screen, where the penis can be
in another pane; a proximity requirement would close that, and is not
built.

Measured across 9 real caches, with the original three-label evidence, 9,302 `covered_vulva` above 0.30:

| outcome | count | what the viewer sees |
|---|---|---|
| promoted | **1,452** | censored as `exposed_vulva` |
| already covered | 146 | a real `exposed_vulva` was already there |
| no evidence | **7,704** | clothed crotch, **not censored** |

The previous overlap-based rule promoted **1** of those 9,302. See
`'overlap': 'anywhere'` above for why.

**The tradeoff, stated plainly.** 7,704 detections that used to be
censored no longer are. That is the point: they are the clothed crotches.
But it is also the risk: a penetration moment where no `exposed_penis`
fires anywhere in frame is now uncensored where it previously was
covered. Widen the evidence set, or put `covered_vulva`
back in `items_to_censor`, if that trade goes the wrong way on your
footage.

---

## Cross-size dedup

```python
cross_size_dedup = { 'enabled': True, 'iou_threshold': 0.60 }
```

Collapses one real object detected at two different `picture_sizes`.

**Only ever compares detections from DIFFERENT sizes**, which makes it
provably a no-op when `picture_sizes` has one entry, the common case.

**Why the scoping matters.** Two same-label detections from the *same*
size are what a detector legitimately produces for two real instances
(two breasts, two people). Merging those would destroy real detections.

**What you see.** With multiple sizes and no dedup, the same object
produces one detection per size, both become censorable boxes, tracking
builds two separate tracks for one instance, and each independently
rolls its own randomised style, so you get two overlapping censors in
different styles on one thing.

**How to pick.**

```bash
python3 tools/bench/betabench.py dedup
```

A clean bimodal split means any threshold in the valley works.
Overlapping clusters mean the sizes disagree about geometry and the
threshold matters.

---

## Tracking and smoothing

Detections become *tracks*: per-instance identities followed across
frames. Within each timestamp, detections are matched to tracks
nearest-pair-first, so two simultaneous same-label detections always
land on two different tracks.

> The original implementation sorted every same-label box in the video
> by time and blended each toward whichever came immediately before it,
> with no notion of instance identity. On a frame with two boxes, both
> breasts on one person, one would routinely blend toward the other and
> drift to a point between the two real positions, tracking neither.

### `default_position_smoothing` (per-label: `position_smoothing`)

How much of each new detection's raw position is used. **0.65**. Range
0 to 1.

**The analogy.** Steering. 1.0 is a direct linkage, every twitch of the
detector reaches the wheels. 0.1 is heavy power steering: smooth, and
slow to respond.

**What you see.**

```
raw detections:   ●   ●     ●   ●    ●      ●   ●
                  (the detector jitters a few pixels frame to frame)

alpha = 1.0 (snappy)     ●   ●     ●   ●    ●      ●   ●  ← jitters with it
alpha = 0.65 (default)   ●   ●    ●   ●    ●     ●   ●    ← tracks motion
alpha = 0.1 (very smooth)  ●  ●   ●   ●   ●    ●   ●      ← lags real motion
```

Curved shapes (circle, ellipse) make small jitter far more visible than
a rectangle does, which is what this exists to smooth.

**The direction of this knob is the opposite of what the name suggests.**
"More smoothing" means a *lower* number, not a higher one: the value is
how much of the **new** position is used, so 1.0 is no smoothing at all.
If censor blocks feel like they lag behind the body they are covering,
**raise** this.

Measured on the 640m caches (`analyze_jitter --sweep-alpha`), for
`exposed_breast`: alpha 0.15 gives a smoothed median frame-to-frame jump
of 1.1px, alpha 0.70 gives 2.7px. The jump size is the responsiveness:
a box that moves 1.1px per frame while the subject moves more than that
is being left behind.

> **Changed:** raised from 0.50 to 0.65, for censor blocks that
> keep up with movement. The cost is a little more visible jitter on a
> static subject; if that reads worse than the lag did, 0.55 splits the
> difference.

### Position and size smoothing

`position_smoothing` moves where the box **is**. `size_smoothing` moves
how **big** it is. They are the same kind of number on the same 0 to 1
scale, and for a long time they were the same number, which is what made
censors flicker.

#### `default_size_smoothing` (per-label: `size_smoothing`)

How much of each new detection's raw width and height is used. **Defaults
to `position_smoothing / 3`.** Range 0 to 1.

**The analogy.** A camera with image stabilisation. Panning to follow a
person is what the stabiliser is *supposed* to pass through, that is
position. The lens breathing in and out while you hold still is what it
is supposed to absorb, that is size. A stabiliser that treated both the
same would either fight your panning or let the breathing through, and
the second one is what BetaSuite did.

**What you see.** A motionless subject, with a detector whose width
wobbles a few pixels each frame:

```
raw detection width:   300  340  298  342  301  339  300
                       (the subject has not moved at all)

size_alpha = 0.65      300  326  310  331  313  330  313   ← edge moves every frame
  rendered edge:       |████|  |█████| |████| |█████|      ← reads as FLICKER

size_alpha = 0.22      300  309  306  314  311  317  313   ← edge nearly still
  rendered edge:       |████| |████| |████| |████|         ← reads as solid
```

**Why this is the flicker, and why it looked like a blur bug.** The
censor's edge is a hard boundary between processed and untouched pixels.
Move that boundary two pixels every frame and the eye reads it as
pulsing, whatever fills the box. Blur shows it worst because a blurred
edge against a sharp background is the highest-contrast boundary of the
lot, but stickers and bars flicker identically, which is the observation
that finally located the real cause after three wrong ones.

**Jitter vs flicker.** Worth separating, because the words get used
interchangeably and they are cause and effect. *Jitter* is geometry
moving: the box's position or size changing frame to frame. *Flicker* is
appearance changing: brightness or texture pulsing. Here the jitter
**causes** the flicker. Measured with a flat fill and no blur at all: a
constant-size box scored 0.00 levels of frame-to-frame change, a box
wobbling ±8px scored 15.9, and ±23px scored 62.0.

**Why lower than position is safe.** A censor slightly larger than
strictly necessary still covers the subject completely. One that breathes
reads as broken. The asymmetry is free: there is no coverage cost to
holding size steady, only to holding *position* steady, and position
keeps its own faster alpha.

**Tuning.** Raise it toward `position_smoothing` if censors seem slow to
grow when a subject moves toward the camera. Lower it if edges still
pulse on a static subject.

#### Two different symptoms, two different knobs

Blur and stickers fail differently, and telling them apart points at the
right setting.

| What you see | What is moving | What to change |
|---|---|---|
| Blur **strength** pulsing weak/strong, subject barely moving | the blur kernel | already fixed in code; see the clamp note under `type: 'blur'` |
| A shape's **edge** shimmering, strength constant | the box's position | `position_smoothing` (lower it) |
| The censor **breathing** larger and smaller | the box's size | `size_smoothing` (lower it) |

A sticker or bar has a hard outline, so it shows *position* movement
that a blur hides: a blurred edge is soft and a few pixels of drift
disappears into the gradient, while a sticker's border is a crisp line
against the frame and the eye tracks it precisely. Seeing edge shimmer
on stickers while blur looks stable is therefore not a contradiction, it
is the expected ordering.

Measured on a real 640m cache after tracking and smoothing, per frame
pair on `exposed_breast`:

```
size change (w):  median 1px   p90  3px    ← well damped by size_smoothing
position change:  median 3px   p90 11px    ← this is what stickers show
```

At the shipped values (`position_smoothing` 0.65, `size_smoothing`
0.217) size is held four times tighter than position. That asymmetry is
deliberate, since a censor that lags the subject is a coverage risk
while one that is slightly too large is not. The consequence is that
position jitter is the remaining visible motion on hard-edged styles.

If sticker edges bother you more than lag does, lower
`position_smoothing` toward 0.45 and re-check that censors still keep up
with fast movement. That is a genuine tradeoff, not a free win, and it
is the reason the default is not lower already.

> Splitting these two alphas had one non-obvious consequence. Position
> and size now move at different rates, so they can disagree about where
> the box *ends* even when every raw detection was inside the frame, on
> an edge-pinned box the overshoot measured up to 17px. That surfaced as
> a render crash rather than a visual glitch, because the feather mask is
> built from the box's own w/h while the region is sliced out of the
> frame, and numpy silently truncates a slice at the array edge. Tracking
> now re-clamps to the frame *after* smoothing. Nothing to configure;
> noted because the symptom (a `ValueError` about broadcast shapes, or a
> `bincount` length complaint from the hex style) looks nothing like its
> cause.

### `default_style_min_dwell_seconds` (per-label: `style_min_dwell_seconds`)

How long a censor style must have been on screen before a shot cut is
allowed to re-roll it. **0.0**: no minimum.

**The analogy.** A minimum-stay rule at a hotel. Guests may check out
whenever they like, but not before one night. Without it, a burst of
rapid cuts checks everyone in and out so fast that nobody is ever really
staying anywhere.

**The problem it solves.** Shot cuts re-roll the censor style, which is
what gives a compilation visual variety instead of one style for sixteen
different women. But cut-dense footage can cut several times a second,
and re-rolling that fast is its own flicker, the censor changes from
blur to mosaic to sticker faster than the eye can settle on any of them.

```
cuts:           |    |  |     |  |  |        |    |
dwell = 0.0:    A    B  C     D  E  F        G    H   ← 8 styles, strobing
dwell = 1.5s:   A       A     B        B     C        ← 3 styles, legible
                        ↑ cut ignored, style too young
```

**Interaction worth knowing.** A shot cut usually *ends* a track rather
than continuing it across the cut, so dwell has to be honoured in two
places: when an existing track crosses a cut, and when a brand-new track
resolves its first style. Only fixing the first did nothing measurable
(37 style changes became 36). With both, the same clip went to 11.

**Tuning.** Start at roughly the shortest time you want to actually look
at one style. 1.5s on compilation footage, 3.0s on single-scene footage,
are the shipped profile values. `0.0` restores the previous
re-roll-on-every-cut behaviour.

### `track_max_gap` (per-label, per-backend)

How long a track can go without a detection and still be continued by
the next one.

**Defaults** to whichever is larger of `2 / video_censor_fps` and that
label's `interpolation_max_gap`.

### `interpolation_max_gap` (per-label, per-backend) and `default_interpolation_enabled`

The longest gap that gets filled with synthetic in-between boxes.
`default_interpolation_max_gap` (**0.5** s) applies to every label that
sets none. `default_interpolation_enabled` (per-label:
`interpolation_enabled`) turns the filling on or off.

**These two are not the same thing, and conflating them was a real bug.**

```
                  ┌─ detection ─┐         gap          ┌─ detection ─┐
                  ●                                    ●

gap <= track_max_gap?
   no  → the track HARD RESETS. A brand new, unsmoothed track starts at
         the raw position. interpolation_max_gap never gets consulted.
   yes → the track continues, and THEN:
           gap <= interpolation_max_gap?
              yes → synthetic boxes fill the gap
              no  → the last position is held until the next real hit
```

A `track_max_gap` tighter than the label's `interpolation_max_gap` makes
that interpolation tuning partly moot, which validation flags. Real
footage showed 88% to 97% of track resets were gap-blocked rather than
distance-blocked, which is what motivated the auto-derivation.

**What you see.** Too small: the censor jumps to a new position and
un-smooths on every brief miss. Too large: a track survives across
something it should not have, and the censor slides from one subject to
another.

### `match_distance_multiplier` (per-label, per-backend)

How far, in multiples of the larger box dimension, a detection can be
from a track and still be matched to it. **1.0**.

**What you see.** Raising it lets tracks survive fast motion, and lets
two nearby instances get mis-merged. Early data showed almost no resets
were distance-blocked (8 of 659 for `exposed_vulva`), which is why the
default stays 1.0. `auto_tune` has since raised it per label where the
measured price was low: `nudenet_v3` `exposed_breast` 2.0 and
`exposed_vulva` 3 in the shipped config. The `split_screen` profile
pulls it back to 0.8 / 1.0, because there two subjects at similar
positions in neighbouring panes are different people.

**Tighter is a judgement by eye.** auto_tune's match_distance stage
accepts only values that cut track resets, so a tighter value can never
win there. On a 56-video library, 0.75 for `exposed_breast` cut ambiguous track
decisions (two candidates within 25% of each other's distance) from
13,884 to 4,375 for 6,631 more resets (+9.6%), with no coverage lost.
A reset shows as a box snapping to a new spot; an ambiguous decision
can be a box following the wrong person. Which looks worse is not in
the numbers, so auto_tune now flags such a value as "worth judging by
eye" (at least one fewer ambiguous decision per reset added, no
coverage loss) and `AB_EXPERIMENT=match_distance bash
tools/tuning/ab_compare.sh` puts it on screen.

### `paired_style`, `default_paired_style_max_distance`, `default_paired_style_tiebreak_margin`

When on, a newly-resolving box that has one unambiguously-nearest other
live track of the same label **shares that track's resolved style**
rather than rolling its own.

**What you see.** Without it, on a randomised multi-style label, one
breast gets a span-bar and the other gets a pixel mosaic, and the "span
both" style never gets anything to span.

`paired_style_max_distance` (**2.0**) is in multiples of the larger box
dimension. `paired_style_tiebreak_margin` (**0.25**) is how much closer
the nearest candidate must be than the second-nearest, as a fraction of
the second's distance, before the pairing is trusted. Two similarly
distant candidates are genuinely ambiguous, probably two different
people, and resolve independently.

> Proximity, not frame-exactness, is the test. Requiring both to be
> detected in the *same frame* used to be the gate, and against real
> cached footage it essentially never fired: 99.6% of independent style
> resolves had another live box of the label already present, and 99% of
> those visually mismatched it, because per-frame detection noise means
> two breasts very often do not both get a fresh detection in the same
> frame while both are continuously visible. Observed distances (median
> 0.09x box size, 99% under 1.0x) confirmed these were overwhelmingly
> the same pair.

`default_paired_style_max_age` (**1.0** s, per-label: `paired_style_max_age`)
is how long a track may go undetected and still donate its style to a
new box. It is capped by the label's `track_max_gap`, since a track
older than that has ended.

---

## Track confirmation

### `default_min_track_hits` (per-label: `min_track_hits`)

Real detections a track must accumulate before **any** of its boxes are
rendered. **1**, which renders every track and is the earlier
behaviour.

**The analogy.** Waiting for a second opinion before acting. One
confident-sounding report might be wrong; two in a row rarely are.

**What you see.** A single-frame false positive currently paints a
censor blob for the whole `time_safety` window, at `time_safety: 0.35`
that is a blob appearing on nothing for a third of a second. At
`min_track_hits: 2` it never appears at all.

The cost is latency on every genuinely new appearance:

```
min_track_hits = 3, video_censor_fps = 9

detections:  ●    ●    ●    ●    ●
rendered:    ·    ·    ●    ●    ●
             └─ 2/9s ─┘
             uncensored while the track is being confirmed
```

`time_safety`'s backward window absorbs part of that, because a box's
`start` is `t - time_safety/2`. Validation flags values above 10 with
the real cost in seconds spelled out.

**How to pick.** 2 is a cheap, low-risk improvement on most footage. 3+
only if single-frame noise is a visible problem. Drop the boxes of an
unconfirmed track and its interpolated boxes go with it, a track that
never confirmed contributes nothing at all.

> **Decided: 2, set by hand.** Every label is at 2. An earlier
> auto_tune run raised all three `nudenet_v3` labels and
> `retinanet_v2`'s `exposed_breast` to 3, undoing the hand tuning
> described below; at 3 a full 56-video run withheld 23,311 breast and
> 11,405 vulva boxes that 1 would have drawn (10,569 and 7,140 against
> 2). That stage scored every dropped box as noise removed, and a
> brief real exposure drops exactly like noise.
>
> `auto_tune.py`'s stage now asks a different question: how many
> **confident** detections (score at least `--confident-score`, 0.5)
> each value leaves uncensored. It tries 1 to 4 with no cap and
> recommends the strictest value that leaves no more than
> `--max-confident-loss` (0.1%) of the label's confident detections
> uncensored beyond the fewest any value leaves: as strict as possible,
> as long as what it drops is the low-confidence noise. It can come out
> above or below 2. The share is of confident detections rather than of
> censored area because area hides the loss: the 23,311 boxes were 1.2%
> of rendered boxes and under 0.1% of area. A recommendation is a
> report; nothing is written without `--apply` and a yes.
>
> A value stricter than the current one must also leave no more than
> `--max-confident-growth` (25%) more confident detections uncensored
> than the current one does. On a large library the 0.1% share alone
> passed `exposed_vulva` `confirm_score` 0.5 to 0.7, which nearly
> doubled the confident detections left bare (198 to 384 of 556,205).
> A looser value is never held back by it. A value flagged "worth
> judging by eye" is offered at the `--apply` prompt with the reason,
> and `--yes` does not write it.

> **auto_tune recommends 1, the config stays at 2.** With
> no cap, the stage picked 1 for both labels: 7,022 fewer confident
> breast detections uncensored (of 1.10M) for 12,742 more boxes, and
> 1,568 fewer vulva (of 189k) for 4,265 more. The confident-score
> metric cannot see a misfire scoring above 0.5, which is the case 2
> exists to stop, so the stage marks every change it recommends as
> "worth judging by eye". `AB_EXPERIMENT=min_track_hits bash
> tools/tuning/ab_compare.sh` shows the extra boxes, which are mostly
> one-sample flashes, side by side with the config.

> **Changed.** Both `nudenet_v3` labels moved from 3 back to 2.
> At 3, a track needs a third of a second of continuous detection at
> `video_censor_fps = 9` before rendering anything, which looks exactly
> like a missed detection on brief or partially-occluded content, and is
> easy to misdiagnose as a threshold problem. This is a recall-side
> change: expect slightly more short-lived false positives in exchange.

> **With the cut-burst merge on, the case for 1 shrank.**
> auto_tune still picks 1, but for 2,356 fewer confident breast
> detections uncensored (was 7,022) and 653 vulva (was 1,568). The
> merge already rescued most of the shots that were splitting tracks.
> Every box 1 adds is a one-detection track (tracks and boxes both rise
> by exactly 6,420 for breast, interpolation unchanged), and only 37%
> of them come from a detection scoring 0.5 or more (vulva 26%). The
> rest are single low-score hits, the shape of a false positive.
> `confirm_score` below draws the confident ones and none of the rest.

> **With `confirm_score` 0.5, the stage went blind.**
> `confirm_score` at or below `--confident-score` draws every track
> holding a confident detection, so every `min_track_hits` value left
> the same confident detections uncensored (1,403 breast, 161 vulva)
> and the stage recommended 4 for both, at 0.35% and 1.71% of coverage.
> It now skips itself when `confirm_score` hides it on every file,
> keeps the current value when every value ties, and rejects a value
> costing more than `--max-coverage-loss`. What `min_track_hits` still
> decides with `confirm_score` on, short tracks made only of
> detections under 0.5, takes eyes: `AB_EXPERIMENT=min_track_hits`.

### `default_confirm_score` (per-label: `confirm_score`)

A track short of `min_track_hits` still renders once one of its real
detections scores at least this. **None** (off): the hit count alone
decides.

**The analogy.** The second opinion `min_track_hits` waits for is worth
waiting for when the first witness was unsure. When the first witness is
certain, waiting only means missing the moment.

**What you see.** In quick-cut footage a brief exposure can be a single
sample: one detection, then the shot changes. `min_track_hits: 2` drops
it whatever it scored. With `confirm_score: 0.5`, a one-detection track
scoring 0.5 or more is drawn; one scoring 0.3 is still dropped. It can
only add boxes to what `min_track_hits` keeps, never remove one. A
provisional detection (between `min_prob_continue` and `min_prob`)
never confirms a track. It has no effect where `min_track_hits` is 1.
When `confirm_score` is at or below the label's start threshold, every
new track qualifies immediately, even with a higher hit count.

**How to pick.** auto_tune's `confirm_score` stage tries 0.5, 0.6 and
0.7 against off and recommends the strictest (highest) value that
leaves no more than `--max-confident-loss` (0.1%) of the label's
confident detections uncensored beyond the fewest any value leaves, the
same rule as `min_track_hits`, including the `--max-confident-growth`
limit on a stricter value. A misfire scoring above the value looks
like a real detection to that metric, so every change it recommends is
marked "worth judging by eye":
`AB_EXPERIMENT=confirm_score bash tools/tuning/ab_compare.sh` (0.5 for
every censored label when auto_tune has not flagged a value yet). It is
in the censor key only while set, so adding the setting re-rendered
nothing.

> **Decided: 0.5 for both labels, by eye.** The hub run after both
> suppression rounds were applied (and moves.sh run) had auto_tune
> at breast 0.7 and vulva 0.5. Breast 0.7 sat inside the 0.1% tolerance
> by 4 detections, and 0.5 covers 1,095 more confident breast detections
> for 1,105 more boxes, about one for one, so the round tested 0.5 for
> both, on two videos (the ranking skipped a third that was the same
> footage as one of them):
>
> | label | right | left | same | decision |
> |---|---|---|---|---|
> | `exposed_breast` | 8 | 3 | 40 | **0.5** |
> | `exposed_vulva` | 1 | 0 | 26 | **0.5** |
>
> Against `min_track_hits: 1` it covers more for less: breast 2,985
> fewer confident detections left uncensored for 3,010 more boxes, where
> 1 manages 2,026 for 6,208; vulva 879 for 935, where 1 manages 558 for
> 2,605. The five quick_cut files set `min_track_hits` in their profile,
> so a backend `min_track_hits` change never reaches them, and
> `confirm_score` does. `min_track_hits` stays at 2.
>
> **Then breast 0.5 to 0.7, by eye.** The next hub run, on 149 files,
> had 0.7 drawing 960 fewer short breast tracks for 626 more confident
> detections left bare. Over 14 moments in two compilation and
> quick_cut videos the 0.7 side looked right 8 times, the 0.5 side 2
> times (a real breast left bare for about 0.2s), and 4 the same, so
> `exposed_breast` is 0.7. `exposed_vulva` stays 0.5: auto_tune's 0.6
> for it has not been judged.

---

## Shot-cut detection

### `shot_cut_detection_enabled` and `shot_cut_threshold`

Finds hard cuts so tracking never smooths a box across a scene change.
Enabled by default, with a threshold of **0.40** on the Bhattacharyya
distance scale from 0 to 1. Higher values are less sensitive. Zero is a
valid threshold. Set `shot_cut_detection_enabled` to `False` to skip scanning.

The scan cache identifies the exact threshold, cadence and scanned range.
For example, 0.40 and 0.4004 use separate scans. Older rounded scan files
remain on disk for explicit inspection. The next run that needs a scan
under the new identity scans again. This cache is separate from raw part
detection. If the new scan selects a different profile cadence, the run
needs detections for that cadence. The shot settings are already included
in the censor key.

**What you see.** On quick-cut compilation footage, without this, a
tracked box can glide from one person in one shot to an unrelated person
in the next, because they happened to be close in time and screen
position:

```
      shot A                    cut                shot B
  ●────────────●                 │            ●────────────●
  tracked here                   │            different person,
                                 │            similar position
  without cut detection: ────────┼──────────→ the censor slides across
  with cut detection:    ────────┤ ╳          the track resets
```

A cut blocks both kinds of cross-time matching (continuing a track, and
`paired_style`'s nearby-live-track test) regardless of every distance
and gap setting, because all of those assume continuous single-scene
footage.

**Tuning.** Lower catches subtler transitions at higher false-positive
risk. A slow dissolve or a white flash produces a short burst of
consecutive cut timestamps rather than one (10.0, 10.1, 10.2, 10.3).
Each cut ends every live track, and the slivers between them are too
short for a new track to reach `min_track_hits`, so the censor can
blink off for the length of the burst plus a confirmation.

**Merging cut bursts: `shot_cut_burst_window`, `shot_cut_burst_max_span`,
`shot_cut_burst_keep`.** Off unless `shot_cut_burst_window` is above 0.
Cuts each less than that many seconds after the one before form a
burst; a burst spanning at most `shot_cut_burst_max_span` seconds
(`None`: any length) collapses to one cut, its first (`'first'`, new
tracks start confirming during the transition) or its last (`'last'`,
old tracks carry through it). Only tracking reads the merged cuts; the
structure profile is still chosen from the cuts as scanned.

```python
shot_cut_burst_window = 0.35
shot_cut_burst_max_span = None
shot_cut_burst_keep = 'first'
```

Those are the best variant of one analysis over 56 videos:
5,223 more confident detections (score at least 0.5) censored for 841
more risky track assignments (about one per six), 10,568 fewer track
resets, coverage unchanged, and no profile worse. A max span of 0.6s
recovered about 2,100. Measured under the suppression rules of that
day, so re-run the analysis after changing those.

`tools/analysis/analyze_cut_bursts.py` (a `run_all_analysis.sh` step)
measures every variant against the cuts as scanned, whatever the config
says, and writes the best one to `analyze_cut_bursts.json`.
`AB_EXPERIMENT=cut_bursts bash tools/tuning/ab_compare.sh` shows it on
your footage before you turn it on. The settings join the censor key
only while the merge is on, so adding them left every finished render
valid; turning it on, or changing it, re-renders (detections are reused).

> **Decided: on, at 0.35 s, any span, keep first.** Two
> rounds of `ab_compare.sh` judged by eye, one verdict per moment:
>
> | round | videos | merge better | config better | same |
> |---|---|---|---|---|
> | first | two compilations | 94 | 31 | 18 |
> | confirm | two more, not seen before | 53 | 32 | 19 |
> | both | four files, three distinct footages | 147 (70%) | 63 | 37 |
>
> The first round's two files are near-identical copies of one
> compilation, so it carries the weight of one video; the confirm
> round, on footage not judged before, still favoured the merge,
> with each of its two videos and both labels coming out the merge's
> way. Every moment was the merge drawing a censor the config did not
> (139) or both drawing one in different places (108); none was the
> merge removing one, as expected, since merging only ever takes cuts
> away. The config's 63 wins are moments where the merge's extra or
> moved box was the wrong one. The likely cause is a track carried
> across a real cut onto the wrong spot, the cost
> `shot_cut_burst_max_span` exists to cap. A refinement worth testing
> once the merge is in
> betaconfig: `AB_EXPERIMENT=cut_bursts AB_SET="shot_cut_burst_max_span=0.6"`
> puts a capped merge beside the uncapped one.

Turn it off entirely if your material never has cuts: the scan is then
skipped completely, cache read included.

**Zero cuts is a measurement.** A scan that finds no cuts reports one
shot spanning the whole window: 0 cuts per minute, 0% of runtime in short
shots, and the profile those select. If scanning is off or usable scan
data is unavailable, the cut count is unknown. Until 1.3 both came back as
"nothing", so a scanned
file with no cuts logged `configured default (no shot-cut data)` and fell
through to the default. 13 of 56 files took that path in one preview run.
The outcome only matched because the default was `scene`, the profile zero
cuts measure as.

**When the scan runs.** The scan decodes the whole file, which on a
35-minute file took 4m38s. Detection never reads cuts; tracking does,
after detection. So:

- with a **declared** profile (`--profile`, a path pattern, a source
  folder) the sample rate is known up front, and the scan runs on a
  background thread **alongside** detection. Same function, same cache,
  same cuts: only the timing changes. A finished file with a declared
  profile also skips without scanning at all
- with a **measured** profile the scan must finish first, because the
  profile it selects decides the sample rate detection runs at
- `betabench structure-scan` runs the scans ahead of time, in parallel,
  into the same cache, so the real run finds them done

After a background scan the run log reports what measurement alone would
have chosen. When that profile samples **more densely** than the declared
one (a file in `compilation/` whose cutting measures as `quick_cut`, 18
fps against 9), it is a **warning**: fewer samples means fewer detections
on the shortest shots. Every other disagreement is information, since
`split_screen` and `compilation` exist precisely for footage timing cannot
identify.

**Preview slices at an offset.** The scan counts time from where it
starts, so a slice at 30s reports a cut 3s in as 3.0. Detections are
stamped on the file's own timeline (30 + 3). Before 1.3 tracking received
the scan's times unchanged, every cut of an offset slice landed before the
slice's first detection, and tracking matched across every cut as if there
were none. Offset-0 runs, every full run among them, were unaffected.

---

## Structure profiles

One set of timing values cannot serve every kind of footage, and for a
long time BetaSuite pretended it could.

**The analogy.** Shutter speed. A photographer shooting a still portrait
and one shooting a sprint do not argue about which shutter speed is
"correct", they are photographing different things. Asking for one
`track_max_gap` that suits both a two-hour single-scene video and a
compilation that changes women every four seconds is the same category
error.

**The four footage types, and why they conflict.**

```
QUICK CUT            COMPILATION          SINGLE SCENE         SPLIT SCREEN
cut cut cut cut      cut    cut    cut    |                    ┌─────┬─────┐
 |   |   |   |        |      |      |     one woman, minutes   │  A  │  B  │
 A   B   C   D        A      B      C     she turns away at    ├─────┼─────┤
sub-second shots     shots of seconds     0:38, back at 0:41   │  C  │  D  │
                                                               └─────┴─────┘
                                                               all at once,
                                                               all the way

give up FAST         give up SOON         hold on LONG         stay SEPARATE
a track outliving    the same failure,    a track that gives   a generous match
its cut draws a      slower: censors      up at 0.2s drops     radius merges two
censor on whoever    walk onto the next   the censor every     panes into one
replaced her         clip's subject       time she turns       track and drags
                                                               the censor across
                                                               the divider
```

The three on the left are one axis, how fast a track must give up, and
they differ by roughly an order of magnitude each: 0.20s, 1.5s, 3.0s for
`exposed_breast`. The fourth fails on a different axis entirely, spatial
rather than temporal, which is why it needs its own profile rather than a
point along that line.

A `track_max_gap` short enough for the quick-cut column drops censors in
the single-scene one. One long enough for single-scene paints censors on
the wrong people in quick-cut. Both are censoring failures, in opposite
directions, so no compromise value is safe across them.

**How a profile is chosen.** Two ways, and the first one short-circuits
the second:

1. **The folder it sits in**, via `profile_by_source_dir`. See "The
   source folder convention" below. This is how `compilation` and
   `split_screen` are reached at all, since neither is measurable.
2. **Measurement**, for anything no folder rule claims: the profile with
   the **highest threshold the measurement clears** wins. Thresholds can
   therefore be written in any order, and adding one cannot silently
   reorder the others.

`match_on` picks which measurement decides, and each signal reads its own
per-variant threshold key:

| `match_on` | threshold key | what it measures |
|---|---|---|
| `short_shot_fraction` | `min_short_shot_fraction` | share of RUNTIME in shots under 1s |
| `cuts_per_min` | `min_cuts_per_min` | cuts divided by runtime |

```python
'profiles': {
    'default':  'scene',            # used when there is no shot-cut data
    'match_on': 'short_shot_fraction',
    'variants': {
        'quick_cut': {
            'min_short_shot_fraction': 0.15,
            'video_censor_fps': 18,
            'item_overrides': {
                'exposed_breast': { 'track_max_gap': 0.20,
                                    'time_safety': 0.06,
                                    'min_track_hits': 2,
                                    'style_min_dwell_seconds': 2.5 },
            },
        },
        'compilation': {
            'manual_only': True,     # not measurable, see below
            'item_overrides': { ... },
        },
        'split_screen': {
            'manual_only': True,     # see "Split-screen layouts" below
            'item_overrides': { ... },
        },
        'scene': {                   # the default and the catch-all,
            'item_overrides': { ... }  # so it carries no threshold
        },
    },
},
```

```
short-shot share:  0 ───────────── 0.15 ─────────────→ 1
measured as:       [     scene     ][    quick_cut    ]

compilation and split_screen sit outside this line entirely: both are
manual_only, so they are reached by folder, --profile or a path
pattern, never by measurement.
```

**Why `compilation` is `manual_only`.** `short_shot_fraction` only counts
shots under a second, and a compilation's shots are seconds long, so it
measures identically to a single scene: both report near zero. Separating
them needs a second signal at a longer cutoff, and `match_on` reads one
signal. Rather than invent a threshold that cannot work, `compilation` is
reached by folder. `betabench structure` does apply a longer-cutoff
measure to recommend that folder, and that boundary belongs to the bench,
not to the app, precisely because it is not tuned.

### Why the signal is a duration share and not a median shot length

The obvious measure is "how long is a typical shot", and it ranks real
footage **backwards**. Measured on the tuning set:

| file | median shot | share of runtime in shots < 1s |
|---|---|---|
| a genuinely fast-cutting video | 0.50s | **23.6%** |
| a video with one 2-second transition | 0.100s | 4.7% |
| another with a brief flurry | 0.150s | 2.9% |

The second file's cut detector fired on twenty consecutive samples inside
a single transition. Twenty 0.1s spans against one 41.8s span makes the
*median* 0.1s, because a median counts shots and does not care that
nineteen of them together occupy two seconds of a forty-five second
window. The genuinely fast-cut file has a **longer** median than both
false positives.

A profile buys a denser sample rate to fix shots too short to track
through. How much of the footage is made of such shots is a duration
question, so the signal measures duration. The two separate by 5x that
way: 23.6% against 4.7%.

**The analogy.** Rainfall. "The median minute this month had no rain"
is true of a month with one catastrophic flood, and it tells you nothing
about whether to build a levee. Total inches does.

**Both end spans count.** A shot is the span between two cuts, plus the
opening span from 0 to the first cut and the closing span from the last
cut to the end of the scanned window. Leaving the end spans out was the
same bug in another dress: a forty-minute file with two cuts one second
apart would look entirely composed of one-second shots, because the forty
minutes either side were never counted as shots at all.

**Tuning the threshold.** `min_short_shot_fraction: 0.15` sits between
the measured 4.7% and 23.6%, with margin on both sides. Check where your
own footage lands before moving it: the per-file `short_shot_fraction`
is written to every stats record.

**Tracking overrides.** For tracking settings such as `min_track_hits`
and `confirm_score`, later entries take precedence.

```
global tracking defaults
  └→ detector_backend[<b>]['item_overrides']
       └→ variant overrides
            └→ profile overrides
                 └→ active reverse window or censor overrides
```

A profile changes only the keys it sets. A profile that mentions
`track_max_gap` leaves `time_safety` alone. The engine checks
`min_prob` and `min_prob_continue` before tracking, so validation
rejects those keys in profiles. Set them on the backend, model
variant or reverse label.

**Configured at the model level, not per variant.** Two variants of one
model differ in speed and accuracy, not in how they see footage
structure, so a 320n and a 640m of the same model share one profiles
block.

**Per-profile sample rate: `video_censor_fps`.** A profile may set its
own detection rate, so cut-dense footage is sampled more densely without
paying for it on every file.

```
median shot 0.2s   (measured: a real preview at 172 cuts/min)

at  9 fps:   ●  ·          1.8 samples per shot  → min_track_hits 2
                                                  is rarely reached,
                                                  the shot is never censored
at 18 fps:   ● ● ● ●       3.6 samples per shot  → confirms
```

The shipped `quick_cut` profile uses **18**, and also drops
`min_track_hits` to **2** for its labels. At 18 fps a 0.2s shot yields
about 3.6 samples, so requiring 3 hits leaves no headroom: one missed
detection and that shot renders nothing at all. Two hits keeps a margin.
The cost is that a single-sample false positive can now render, but at
these shot lengths it lasts about 0.1s.

`quick_cut` also cuts `time_safety` to **0.06**, down from 0.17. Temporal
padding that outlives the shot paints the censor onto whoever the cut
replaced, which is a censoring error in its own right, so the padding has
to shrink with the shots.

Detection time scales roughly with the rate, so a quick-cut file takes
about 2x as long to detect as at 9 fps. Every other file is unaffected,
which is the reason the rate is per-profile rather than global.

Three things follow from how this has to work:

- **The shot-cut scan always runs at the global `video_censor_fps`.** The
  profile is chosen *from* the scan, so letting the profile set the scan
  rate would be circular. Cut timestamps are times, so they stay valid at
  whatever rate detection then runs.
- **Frame-count rules scale with the rate.** Tracking reads the rate
  detection actually ran at, so interpolation step counts and the
  two-frame default `track_max_gap` shrink in seconds at a higher rate.
  Values you set in seconds (`track_max_gap`, `interpolation_max_gap`,
  `time_safety`) keep their meaning; at 15 fps an `interpolation_max_gap`
  of 0.14 now spans two samples rather than one.
- **A different rate is a different output.** The rate is in the filename
  and the detection key, so each profile's files get their own caches.
  When any profile sets a rate, a finished file is recognised after the
  (cached) shot-cut scan rather than before it. Repeat runs still skip
  detection entirely.

The analysis tools read caches at the global rate. `betabench` accepts
`--sample-fps 18` to read caches sampled at a profile's rate; the other
analysis tools do not yet, so they will not see those files.

### Split-screen layouts

A split-screen compilation (double, triple, quadrant) needs different
settings from either of the other two, and **cannot be detected
automatically**. This is a hard constraint, not a missing feature.

Profile selection runs **before** detection, because the profile sets
`video_censor_fps` and so decides how detection runs. The only
measurement available at that moment is the shot-cut scan. The signals
that separate split-screen from single-scene footage all need boxes:

```
signal                        separates split?   available pre-detection?
p90 simultaneous detections   yes (5-9 vs 1-2)   no, needs boxes
left-half detection share     yes (~0.5 vs 0.1)  no, needs boxes
cuts per minute               no                 yes
short-shot fraction           no                 yes
```

Measured, the two available signals interleave completely: split files
ran 0.1-3.0 cuts/min against scene files at 0.8-3.3. There is no
threshold to place.

So `split_screen` ships `manual_only: True`, which makes it invisible to
automatic selection while still reachable three other ways. The folder is
the normal one:

```python
profile_by_source_dir = {               # the convention: sort it there
    'split-screen': 'split_screen',
}
```
```bash
betatv.py --profile split_screen        # one run, overrides everything
```
```python
profile_by_path_pattern = {             # by name, for an odd one out
    '*multicam*': 'split_screen',
}
```

**What it tunes, and why.**

| setting | value | reason |
|---|---|---|
| `match_distance_multiplier` | 0.8 | Tighter than the 2.0 default. Subjects in separate panes are distinct people at similar screen positions; a generous match radius merges two panes' subjects into one track and drags a censor between them. |
| `paired_style_max_distance` | 0.9 | Same logic for style pairing: a breast pair belongs to one body in one pane, not across the divider. |
| `style_min_dwell_seconds` | 6.0 | The longest of the three. Several subjects censored at once means several styles on screen at once, and re-rolling them on every cut is visual noise. A long dwell keeps variety without churn. |
| `track_max_gap` | 2.0-4.0 | Between quick-cut and scene. Panes are stable, but a subject can leave one pane while others continue. |

If you want this auto-selected, the only route is running selection again
after detection and re-rendering when the profile changes, which costs a
full detection pass on every file guessed wrong. Not implemented, on the
grounds that wall-clock time takes precedence.

**`default_profile_enabled`.** The master switch. `False` ignores every
profile and uses the un-profiled resolved settings, the behaviour before
profiles existed. Useful for isolating whether a result came from a
profile or from the settings underneath it.

**No shot-cut data is not the same as no cuts.** A video whose shot-cut
scan never ran (detection disabled, or a cached run from before scanning
existed) reports *nothing*, not zero, and takes the configured `default`.
A video that was scanned and genuinely has no cuts reports 0.0 and
selects whichever profile covers 0. Collapsing those two would silently
apply a measured profile to an unmeasured video.

> **One measurement subtlety worth stating, because the first
> implementation got it backwards.** The cut *rate* is cuts divided by
> the length of the window that was **scanned**: not by the spread
> between the first and last cut. Dividing by the spread reads structure
> inside out: two cuts 0.1s apart in an otherwise still 30-second slice
> scored 1237 cuts/min and selected the fast-cut profile, while the same
> two cuts at opposite ends of that slice scored 4 and selected the slow
> one. Identical footage density, opposite answers, and the wrong one
> confidently wrong. A quiet clip with one brief flurry is exactly the
> case that breaks it, and that clip is a scene, not a compilation.

That flurry case is also what rules the cut *rate* out as the shipped
signal, and a median shot length with it: see "Why the signal is a
duration share" above. `cuts_per_min` remains a supported `match_on` for
footage where it fits your material better.

**Tuning.** Run a representative file and read the `structure profile:`
line in the log, which reports whichever signal `match_on` selects on.
Check it against what you would have said by eye. If a file you consider
fast-cut reports a 3% short-shot share, the threshold is wrong for your
material, not the file. Every stats record also carries
`short_shot_fraction`, `median_shot_seconds` and `cuts_per_min`, so you
can compare all three across a corpus before moving a threshold.

### Interpolating vulva dropouts within a scene

A worked example of the tier trap, and of why the symptom pointed at the
right setting in the wrong place.

**The symptom.** In a penetrative scene, censoring holds for most of it
but drops out for **0.5 to 1.5 seconds** at a time, then comes back.
Reads as if a detection fell below a threshold for a moment.

**What it is not.** Not confidence: `exposed_vulva`'s `min_prob` is 0.18,
below its own p5 of 0.247, so nearly nothing is rejected on score. Not
shot cuts: measured across nine 45s slices, **zero** of the 82 vulva
detection gaps had a cut inside them. Not track confirmation:
`min_track_hits` of 3 costs 6 boxes out of 3,160 (0.2%).

**What it is.** The gap between consecutive real detections exceeded
`interpolation_max_gap`, so nothing bridged it. Measured rendered
coverage holes for `exposed_vulva`, by hole length:

| `interpolation_max_gap` | holes | 0.5 to 1.5 s | 1.5 to 3 s | >3s |
|---|---|---|---|---|
| **1.0 (was)** | **15** | **8** | 4 | 3 |
| 2.0 | 7 | 1 | 3 | 3 |
| 4.0 | 2 | 0 | 0 | 2 |
| **8.0 (now)** | **0** | 0 | 0 | 0 |

The 8 holes in the 0.5 to 1.5 s band are exactly the reported symptom.

**The tier trap.** The label-level `item_overrides` said 3.6s, so that
looked like the value to raise. It was not the value in force. The
**scene profile** overrode it to 1.0, and every file in the corpus
selects the scene profile, so 1.0 was the effective number all along.
Raising the label tier would have changed nothing.

> A profile can override detector settings for tracking fields such as
> `interpolation_max_gap`. Use `config.get` with `labels: true` to see
> each label's effective settings, the tiers that set them, and each
> profile's overrides.

**Why a large value is safe here.** `cut_between()` blocks matching
across any recorded shot cut regardless of every gap and distance
setting. So the real ceiling on interpolation is the scene, not the
number: at 8.0s, **0 of 1,674** interpolated vulva boxes cross a cut, and
raising to 12.0 or 15.0 adds no coverage at all because cuts already stop
it. The plateau is the evidence that the constraint binds.

An interpolated box is also not invented coverage. It sits between two
**real** detections of the same object, in the same scene, with no cut
between them. The object was seen before and after.

**Why breast keeps a small value.** `exposed_breast` stays at 1.0 in the
scene profile. Breasts are detected far more densely (209,977 vs 46,666
detections on the same corpus), so its gaps are short and a long bridge
would mostly paper over tracking mistakes rather than real dropouts.

### The source folder convention

`profile_by_source_dir` makes the folder a video sits in decide how it is
censored. Drop a file in `split-screen/` and it is treated as a
split-screen layout, with no measurement involved.

```python
profile_by_source_dir = {
    'scene':        'scene',
    'compilation':  'compilation',
    'quick-cut':    'quick_cut',
    'split-screen': 'split_screen',
}
```

```
resources/uncensored_vids/
├── scene/          -> scene          one subject, long takes
├── compilation/    -> compilation    subject changes every few seconds
├── quick-cut/      -> quick_cut      sub-second shots, 18fps sampling
├── split-screen/   -> split_screen   panes side by side
├── favorites/      -> not mapped, so MEASURED
└── loose_file.mp4  -> in the root, so MEASURED
```

Every variant named here must exist in the selected backend's
`profiles`, or validation stops the run. `retinanet_v2` ships the same
four names with the timing parts only (`quick_cut`'s threshold and 18fps
sampling, the two manual ones, an empty `scene`): its per-label tuning
was never measured per structure, so those variants change the sampling
rate and nothing else.

**Why a folder and not a measurement.** Two reasons. The useful
distinctions are not all measurable: nothing available before detection
runs can see a split-screen layout, because panes coexist rather than
cut, so a split-screen compilation measures like a quiet scene. And
sorting files into folders is something a person does once and can then
see at a glance, which a threshold buried in config is not.

**Keys are folder names, not globs.** Nothing has to be escaped, and a
key can never match part of a filename by accident. They are named
relative to `betaconst.video_path_uncensored`. Matching ignores case, so
a folder on disk called `Compilation` still matches the key
`compilation`: a key that silently failed to match would hand the file
to measurement while looking configured.

**Not mapped means measured.** A file sitting directly in the root, or
in any folder with no key, falls through to automatic selection by
measured shot structure. Only a folder named in the mapping opts out.
That is what makes the convention additive: you are never forced to
classify a file to process it.

**Adding a folder is adding a line.** Make the folder, add the key,
done. There is no code change and no new threshold to tune.

**Nesting, and why it matters.** A key may name a nested folder, and the
**deepest matching key wins**, so a child overrides its parent:

```python
profile_by_source_dir = {
    'compilation':              'compilation',
    'compilation/split-screen': 'split_screen',
}
```

That is how one broad folder holding mixed material gets a corner for the
exception. It is a real case: a `comps/` folder of 35 files held 4
split-screen layouts mixed in with 31 sequential compilations, and no
single mapping is right for both halves. Declaration order does not
matter; only depth does, so adding a key cannot silently reorder the
others.

**Precedence**, most specific first:

```
1. --profile / force_structure_profile    one run, one answer
2. profile_by_path_pattern                a glob, can name one file
3. profile_by_source_dir                  the folder convention
4. measured shot structure                match_on + thresholds
5. the configured default
```

A path pattern outranks a folder because it can target a single file, and
a rule about one file is a more specific statement than a rule about a
folder of them. Both outrank measurement, because both are someone saying
what the footage is rather than a proxy guessing. A folder rule also beats
`default_profile_enabled = False`, for the same reason `--profile` does:
sorting a file into `split-screen/` and silently getting no profile is the
looks-like-it-worked failure.

**The run log names the rule that decided**, not just the profile:

```
structure profile: split_screen via source folder split-screen/ (shot-cut scan running alongside detection), sampling at 9 fps
structure profile: quick_cut via measured short_shot_fraction (23.6% of runtime in short shots, 214 cut(s) over 1830s scanned), sampling at 18 fps
```

Without that, a folder key matching nothing on disk looks configured
while quietly falling through to measurement, and the log gives no way to
tell those two apart.

**Validation is strict about it**, because every mistake here is a quiet
one. A key naming no variant, an empty key, a key that normalises away to
nothing (`'.'` or `'/'`, which would match every file), a `..` that
climbs out of the tree, a pasted absolute path, and two spellings of the
same folder are all hard errors with the specific message.

**It is in the censor key**, so retuning the map does not serve back a
render made under the old one.

**The staging tree uses the same names.** betatv only processes
`resources/uncensored_vids/`, but `betabench structure` also surveys
`resources/source/` (`video_path_source_backup`), and reads the same folder
names there. A file can be sorted into `source/quick-cut/` while it waits,
and keeps its profile when it is moved into `uncensored_vids/quick-cut/`.
Moving it into the root of `uncensored_vids/` instead hands it to
measurement.

### Sorting the files: `betabench structure`

The convention puts the burden on sorting correctly, and the measures
that decide it are not ones anyone eyeballs accurately. One command does
the whole survey:

```bash
./tools/bench/structure_survey.sh
```

It runs three phases, logs everything to
`../output/benchmarks/structure_survey_<timestamp>/`, and moves nothing:

1. **`betabench structure-scan`**: a whole-file shot-cut scan of every
   source file in `uncensored_vids/` and `source/` that lacks one, on the
   CPU, files in parallel (one worker per core, at most 4; 2 workers ran
   1.36x faster than 1 on a 2-core box). `structure_scan_workers` sets
   the count for this machine (in `betaconfig_local.py`; `betabench
   concurrency` and `tune_machine.sh` measure it), since the cap of 4 is
   for spinning disks. The scans land in the cache betatv's full run
   reads, so the real run reuses them
2. **geometry slices**: detection, no render, on 3 slices of 20s spread
   through each file at 25%, 50% and 75%, never at the start. Needs the
   GPU. This is the only thing split-screen is recognised from. It asks
   first; unattended, it runs
3. **`betabench structure --write-move-script`**: the table and the script

The parts on their own:

```bash
python3 tools/bench/betabench.py structure-scan
python3 tools/bench/betabench.py structure-scan --geometry-slices 3
python3 tools/bench/betabench.py structure --write-move-script PATH
```

```
  source         folder        scanned from   cuts/m  <1s  <10s frames  p90 L-half  belongs in
  comp.mp4       scene           1830s whole    19.0   0%  100%    540    1   1.00  compilation
  take.mp4       (root)          2096s whole     0.3   0%    0%    610    1   0.97  scene
  panes.mp4      src:scene         20s slice     0.0   0%    0%    180    6   0.50  split_screen
  new.mp4        (root)            n/a -          n/a  n/a   n/a      0    0    n/a  ?
```

**What each column rests on.** `scanned` is the footage the timing numbers
come from, and `from` says whether that was the whole file or a slice.
The survey that prompted this rewrite ran on 20-second slices from the
start of each file, so it mostly measured intros. Worse, it divided by the
time between the first and last censored DETECTION rather than the footage
scanned: a file whose boxes fell in one sampled frame got a 1-microsecond
window, 600,000,000 cuts a minute, "100% sub-1s", and a recommended move
to quick-cut. The window is now `scanned_window_seconds`, the same
definition betatv selects with. `frames` is how many sampled frames held a
censored box, which is the sample size behind `p90` and `L-half`.

**Every source file gets a row**, enumerated from disk. The old survey
read the caches of one detection configuration at the global sample rate,
so every file a profile had sampled at another rate was invisible: 8 of 56
files, exactly the 8 the app had measured as quick_cut. A file with no
scan shows `?` and is never moved.

**Geometry uses one configuration per file**, the one that saw the most
frames, with every slice of it combined. Two picture sizes or two backends
see the same frame, and mixing them would count one subject twice.

**It can call split-screen, and this is the reason it lives here.** The
spatial signals need boxes, so they only exist after detection has run.
That is a real constraint on *profile selection*, which happens before
detection and therefore cannot use them. It is not a constraint on
*sorting*, which is a one-time offline decision you can afford a run for.

**The boundaries, and which are trustworthy:**

| boundary | value | owned by |
|---|---|---|
| quick-cut | share of runtime in sub-1s shots | **betaconfig**, so it cannot contradict what the app selects |
| compilation | 50% of runtime in sub-10s shots | this bench, because `compilation` is `manual_only` and has no configured threshold |
| split-screen | p90 simultaneous >= 5, left-half share 0.40-0.60, at least 30 frames with boxes | this bench, read off a 9-file sample |

Treat the bottom two as advisory and read the numbers. The 30-frame floor
is a judgment call, a sixth of one 20s slice at 9 fps.

**Order of tests.** Split-screen is checked first. Its failure mode is
spatial: a generous match radius merges two panes' subjects into one track
and drags a censor across the divider, whatever the cut rate.

**What gets scripted, and what is only listed.** A recommendation goes in
the script only if it passes every rule; otherwise it is listed for review
with the rule that held it back:

| rule | why |
|---|---|
| timing evidence must come from a whole-file scan | a slice from the start measures the intro |
| never lower the sample rate | fewer samples means fewer detections on the shortest shots |
| timing alone never overrides a `manual_only` folder, unless the move raises the sample rate | `compilation/` and `split-screen/` hold judgments timing cannot see |
| only the tree root and mapped folders are scripted | an unmapped folder (`completed/`, `favorites/`) is your own organisation |

Split-screen recommendations rest on geometry, not timing, so the
whole-file rule does not apply to them; the frame floor does. A move stays
in the tree its file is in: a file in `source/scene/` is sorted into
`source/quick-cut/`, never pulled into `uncensored_vids/`.

**`--write-move-script`** writes a reviewable shell script rather than
moving anything:

- every move is `mv -n`, which never overwrites
- each move carries the measured reason as a comment above it
- it checks each source still exists, so it is safe to re-run; a second
  run finds the files already moved and does nothing
- paths are shell-quoted, so a filename with an apostrophe or a space
  cannot turn into a command
- paths are relative to the script's own folder, resolved when it runs,
  so it works from any working directory. Leave it where it is written,
  beside the survey's logs under `output/`; it needs no copying into the
  source tree. If it is moved somewhere its paths no longer reach, it
  stops before moving anything (exit status 3) and says so

Read the reasons before running it.

### Forcing a profile: `--profile NAME`

Any structure measurement is a proxy, and a proxy can be wrong about a
specific file. A compilation shot as long takes reads as a scene; a
single scene with fast intercutting reads as a compilation. And some
distinctions no pre-detection signal captures at all, split-screen being
the worked example above. When the measurement is the thing misleading
you, no threshold fixes it, you have to say which profile you meant.

```
betatv.py --profile quick_cut
betatv.py --profile split_screen
```

An explicit `--profile`:

- **beats the measured signal.** Selection returns that profile whatever
  the structure measurement says.
- **beats `default_profile_enabled = False`.** Typing a profile name and
  silently getting no profile because config disabled them is the same
  looks-like-it-worked failure the off switch itself was added to fix.
- **can name a `manual_only` profile** (below), which automatic selection
  never picks.
- **must name a real variant.** An unknown name fails validation with the
  valid names listed, rather than falling back to the auto-selected
  profile. A quiet fallback would render the wrong thing and report
  success.

It is in the censor key, so forcing a profile does not collide with a
cached render made without it.

### `manual_only`

A variant marked `'manual_only': True` is invisible to automatic
selection and reachable only by `--profile` or `profile_by_path_pattern`.
This is for a profile that should exist but that no available measurement
can correctly trigger. The shipped `split_screen` is exactly that case:

```python
'variants': {
    'scene':        { ... },                     # default and catch-all
    'quick_cut':    { 'min_short_shot_fraction': 0.15, ... },
    'split_screen': { 'manual_only': True,       ... },
},
```

`manual_only` removes the variant from **both** automatic roles, the
threshold match and the `default` fallback. Marking the default
`manual_only` means a file that matches no threshold gets no profile at
all, which is deliberate: a profile you have declared unreachable
automatically should not become the silent catch-all.

---

## Censor styles

A `censor_style` is either one style dict, or a **list** of them, from
which one is chosen at random, weighted by each entry's `weight`,
default 1, the first time a track is seen, and then held for that
track's whole life.

```python
'censor_style': [
    { 'type': 'blur',  'method': 'gaussian', 'strength': 40, 'feather': 0.45, 'weight': 0.25 },
    { 'type': 'pixel', 'pattern': 'hex',     'strength': 25, 'feather': 0.29, 'weight': 1 },
]
```

**Why once per track and not once per frame.** A style resolved per
frame flickers between pixel and bar frame to frame. The same applies to
a sticker style's choice of image: `sticker_image` runs once per
*rendered frame*, so without a stable per-track seed a sticker style
flips through the whole folder like a flipbook.

### Common keys

| Key | Meaning |
|---|---|
| `type` | `blur` / `pixel` / `bar` / `sticker` / `debug` |
| `feather` | 0 to 1. Soft-edge width as a fraction of the shape's shorter side |
| `weight` | Relative pick probability within a list. Default 1 |
| `shape` | Overrides the item's shape for this variant only |
| `merge` | Overrides `censor_overlap_strategy` for this variant only |
| `width_area_safety` / `height_area_safety` | Overrides the item's padding for this variant only |

The shape resolves from the style's own `shape`, then
`type_default_shapes` (the shape a style type uses when the style sets
none; it ships `'bar': 'box'`, since a bar only makes sense as a
rectangle), then the label's `censor_shape`, then
`default_censor_shape`.

**Sticker sources**

A style with `'type': 'sticker'` and no `dir` or `images` draws from
PNG and WebP images tagged for the current label in the sticker library.
An empty or unavailable set logs a warning and draws a solid black bar.
The ordered content hashes of the usable images are part of the censor
key. Changing which images can cover a rendered label invalidates its
old renders. Renaming a sticker or tagging it for a label outside the
render keeps the key. Existing `dir` and `images` styles retain their
source selection and keys.

### `feather`

```
feather = 0                    feather = 0.3               feather = 0.6
████████████                   ░▒▓██████▓▒░               ░░▒▒▓▓██▓▓▒▒░░
hard cutout                    soft edge                  very soft
reads as a sticker             reads as intentional       may show detail
```

Feathering blurs the shape mask itself, so edge pixels blend
proportionally instead of jumping. Too much and real detail shows
through the gradient.

The shape's edge is the middle of the ramp. On a `box` a feather does
nothing (a rectangle has no edge to soften), and a `bar` is always a
box. On a `circle` or `ellipse` the outer half of the ramp falls outside
the shape: a `blur` renders that margin past its box, about two sigma of
the feather (51 px for feather 0.55 on a 300 px box, 10 px for 0.1), so
a heavily feathered blur covers slightly more than its box and fades
out. `pixel` styles keep the ramp inside their box, so alpha is about
0.5 where the shape touches the box edge. Before this was fixed the
ramp was mirrored at the box edge, which left the blur nearly opaque
(0.95) right up to all four sides and cut it off there: a rounded
square, worse the heavier the feather.

### `type: 'blur'`

`method`: `'gaussian'` (default) or `'box'`. `strength`: kernel size,
scaled by `censor_scale_strategy`.

`'box'` is a flat average over a square window and tends to look smeary
at the edges; `'gaussian'` weights the window's centre more and reads
smoother at the same radius. `'box'` is an option for the look, not the
speed, see `blur_fast_approximation` for the speed.

**Strength does not increase forever, and this is not a bug.** Two
separate ceilings meet here.

*Perceptual saturation.* A Gaussian kernel already wider than the region
it is blurring has nothing left to mix in. Everything inside the box has
already been averaged with everything else, so raising `strength` past
that point changes nothing visible:

```
region 200px wide

strength → kernel 51    ████▓▓▒▒░░    recognisable shapes, softened
strength → kernel 191   ▒▒▒▒▒▒▒▒▒▒    featureless
strength → kernel 400   ▒▒▒▒▒▒▒▒▒▒    identical to the above
```

*Edge reflection.* Once the kernel is larger than the region, OpenCV's
default `BORDER_DEFAULT` fills the overhang by mirroring the region's
own edge pixels back inward. The result is dominated by reflected edge
content rather than the region's interior, which reads as a flat wash
that can *shift* frame to frame as the box moves, the opposite of what
a stronger blur is supposed to buy.

BetaSuite therefore clamps the kernel to a fraction of the region:
`1.0` of the shorter side for `gaussian`, `0.5` for `box` (box blur
degrades sooner, being a flat average). The clamp is per-region, so a
large censor still gets a large kernel; only kernels that would exceed
their own region are trimmed.

**If blur does not look strong enough,** raising `strength` past the
ceiling will not help. The things that do: `censor_scale_strategy`
(`'feature'` scales the kernel to the detection, `'frame'` to the video,
which is what you want if small detections look under-blurred), a
`pixel` style at a coarse block size, or an opaque `bar`. A blur that
looks weak on a *small* region is usually a scaling question, not a
strength question.

#### `method: 'triple_box'`: a cheaper near-Gaussian

Three passes of a box blur. Repeated box convolution converges to a
Gaussian (central limit theorem), and by the third pass the shape is
within a few percent of one. `cv2.blur` is a running-sum filter whose
cost per pixel does not grow with the window, so three box passes beat
one true Gaussian at the kernel sizes censoring uses.

Measured at matched obscuring power on a 400x400 region of synthetic
detail:

| method | kernel | time | mean abs. difference from exact |
|---|---|---|---|
| `gaussian` (exact) | 101 | 12.53 ms | none |
| `gaussian` (approximated) | 101 | 1.35 ms | 0.65 / 255 |
| `triple_box` | 101 | 1.02 ms | 0.19 / 255 |

So it is both closer to a true Gaussian than the downscale
approximation and slightly faster. Unlike the approximation it never
resamples, which is why it is the fast path that works with
`blur_edge_margin` below.

**"Slightly faster" understated it.** That table times the blur call on
one synthetic region. Measured through `blur_image` instead, the real
path, with the edge margin and the feather mask, at the box sizes and
strengths a tuned config actually uses (breast boxes: median 74x79, p90
177x176, max 187x210), `triple_box` is **5.9x faster overall**, and the
gap widens with strength because the margin work scales with the kernel:

| box | strength | `gaussian` | `triple_box` | speedup |
|---|---|---|---|---|
| 74 | 30 | 0.496 ms | 0.118 ms | 4.2x |
| 74 | 60 | 2.746 ms | 0.236 ms | 11.7x |
| 177 | 40 | 4.509 ms | 1.025 ms | 4.4x |
| 177 | 60 | 8.741 ms | 1.080 ms | 8.1x |
| 210 | 60 | 13.624 ms | 1.349 ms | 10.1x |

And the outputs are indistinguishable at those settings: mean absolute
difference 0.05 to 0.50 levels, 99th percentile 1 to 2, **worst single pixel
anywhere 3 out of 255**. So for blur on large boxes at high strength,
`triple_box` is the default worth reaching for and `gaussian` is the
reference implementation to check it against.

#### Is `triple_box` redundant now?

A fair question once `blur_fast_approximation` is on, since that already
makes `gaussian` cheap. Three findings, measured rather than assumed:

- **Against `gaussian`, visually yes, but it is the faster one.** At
  matched kernels in the real range (k = 11 to 149) the two differ by ≤3/255.
  Removing `triple_box` would not change how output looks; it would just
  make it ~6x more expensive to produce
- **Against `box`, no.** Plain `box` differs from Gaussian by 0.6 to 2.2
  levels mean at the same kernel, a visibly flatter, boxier blur. It is
  the cheapest of the three and the right pick for small regions
  (the vulva labels, boxes around 23 to 40 px), which is what it is used for
- **`triple_box` is the only strictly monotonic one.** Averaged over
  eight fixtures across k = 21 to 401, both `gaussian` and `box` show small
  non-monotonic steps (+2% to +16%) above k≈270, where residual detail is
  already down at 0.02 to 0.05 and the wiggle is invisible. Not the
  `stackBlur` failure mode (that reversed 11 → 72, a 6x rise in *visible*
  detail), so this is a curiosity rather than a reason to prefer one

So all three earn their place: `box` for small regions, `triple_box` as
the working default for large ones, `gaussian` as the reference.

**Rejected alternative: `cv2.stackBlur`.** Fast, and available in
OpenCV 4.7+, but its blur strength is **not monotonic** in kernel size at
these sizes. Residual detail on the same fixture: 11.3 at k=31, 15.0 at
k=101, 72.8 at k=401, past roughly k=31 a *larger* kernel obscures
*less*. A censor style whose strength silently reverses above a
threshold is the wrong shape of risk whatever it costs.
`tests/test_blur_methods_and_margin.py` re-measures that claim so it can
be revisited on a future OpenCV rather than taken on trust.

### `blur_edge_margin`

Whether a blur reads a margin of real neighbouring pixels around the box
before blurring. **True.**

**The analogy.** Asking about a neighbourhood. A blur averages a
pixel with its surroundings, and at the edge of the censor box those
surroundings run out. Without a margin OpenCV invents them by mirroring
the box's own edge back inward, so the answer depends on exactly where
the edge was drawn. With a margin it asks the actual neighbours, who do
not move when the box resizes.

**What it fixes.** The blur flicker that survived stabilising the
kernel. Measured with the box jittering +/-4px and the kernel held
perfectly constant, mean level swing inside a fixed crop:

| kernel / region | no margin | with margin |
|---|---|---|
| 0.30 | 1.31 | **0.00** |
| 0.51 | 2.19 | **0.00** |
| 0.76 | 2.74 | **0.00** |
| 0.99 | 3.04 | **0.00** |

Zero, not merely smaller. The size dependence is removed rather than
reduced.

**It cannot change what is censored.** The margin is read only; what
gets composited back is exactly the box. A test asserts every pixel
outside the box is byte-identical.

**Cost.** The blurred region grows by kernel/2 on each side. For a
200px box at kernel 101 that is 2.3x the pixels: exact Gaussian goes
1.25x slower, `triple_box` 2.4x. `triple_box` with a margin still costs
about 0.7ms against the exact Gaussian's 6.5ms without one.

**Interaction with `blur_fast_approximation`.** The margin wins. The
approximation resamples on a grid derived from the region's size, which
is the size dependence the margin exists to remove, so it is skipped
while the margin is on. `triple_box` is the fast path that is compatible
with a margin; choose it if the exact Gaussian is too slow for your box
sizes.

#### Would a weaker blur flicker less?

It depends which path is running, which is why this needs measuring
rather than a rule of thumb. Mean level swing, box jittering +/-4px:

| strength | kernel | `gaussian` exact | `gaussian` approximated | margin on |
|---|---|---|---|---|
| 20 | 41 | 0.64 | 0.64 | 0.00 |
| 60 | 121 | 2.46 | 1.55 | 0.00 |
| 120 | 199 | 3.04 | **0.35** | 0.00 |
| 200 | 199 | 3.04 | **0.35** | 0.00 |

On a true Gaussian, yes: weaker is steadier, monotonically. On the
**approximated** path the relationship inverts, because a bigger kernel
means a coarser downscale and the coarser resample averages away the
border sensitivity that causes the swing. Lowering strength to chase
flicker there makes it worse.

With `blur_edge_margin` on the question is moot at every strength, so
strength can be chosen purely for how much it obscures.

`tools/tuning/sweep_blur_strength.py` renders one preview slice at
several strengths so the obscuring judgement can be made against real
footage, and reports the predicted swing per strength alongside. Each
output filename carries a readable variant tail
(`-gaussian-s120-p065`) on top of the cache keys, and `--position-smoothing`
sweeps that setting too, because once the margin removes the size-driven
component, box MOVEMENT is what remains.

#### The clamp is measured against the track's reference size

The kernel is clamped against the size the track resolved once, not
against this frame's box. That distinction is the whole reason blur
stopped pulsing, and it is worth stating because the wrong version looks
more correct.

Both the strength scaling and the clamp read the stable reference. Only
the first half of that used to be true: the kernel was computed from the
stable size and then re-clamped against the live box, which jitters. The
clamp handed back exactly the per-frame variation the stable size had
just removed.

```
box jitters a few px
  └→ kernel re-clamped against the LIVE box
       └→ kernel changes frame to frame
            └→ sigma changes
                 └→ downscale = int(sigma // 4) STEPS, 10 → 9
                      └→ the region resamples on a different grid
                           └→ visibly weaker, then stronger, blur
```

The downscale factor is an integer, which is why this reads as a step
between strong and weak rather than a gentle drift.

**It was silent at low strength and bit hard at high strength**, because
the clamp only binds once the kernel approaches the region's size.
Measured on a real 640m cache, `exposed_breast`, 21 tracks:

| strength | median kernel swing | tracks that changed downscale |
|---|---|---|
| 60 | 0px | 0 of 21 |
| 100 | 4px | 8 of 21 |
| 140 | 18px | 16 of 21 |

Raising `strength` is precisely what someone does when they want a
stronger censor, so the defect punished the setting most likely to be
turned up.

**Why the safer-looking fix is not the fix.** `min(reference, live)`
seems more conservative and does not work: the live box is smaller than
its track's reference on 52% of boxes (median 0.89x), so the live term
keeps winning and keeps jittering, leaving 7 of 21 tracks unstable.
Clamping only ever *reduces* a kernel, so declining to clamp against the
live box can only blur more, never less. It cannot under-censor, which
is the direction that matters.

The cost is real but small: a box much smaller than its track's
reference gets a kernel larger than its own region, which reads as a
flat wash rather than as recoverable detail. That is a look tradeoff in
the safe direction.

`tests/test_blur_kernel_stability.py` pins this by observing the kernel
the real `blur_image` uses, rather than recomputing the arithmetic. An
earlier version of that file recomputed it, agreed with itself, and
passed cheerfully with the bug put back.

---

## Reverse mode

Normal mode spot-paints the few patches you want gone. Reverse mode
spray-paints the whole wall: while a **trigger** is live, a **frame
style** obscures the whole frame, with masking tape over the **windows**
(labels left uncensored, such as faces) and the **censored labels**
painted separately in their own styles (a breast keeps its normal-mode
mosaic/hex list instead of turning into the frame blur).

Off by default. Turn it on in the block or for one run:

```bash
python3 betatv.py --reverse on --preview on --preview-seconds 20
```

### Layers, bottom to top

1. **Frame layer**: `frame_style` over the whole frame, faded in and
   out by the trigger
2. **Windows**: the original pixels back through the window's shape and
   feather
3. **Censored labels**: each label's style computed from the original
   pixels, then blended into the frame once through its shape and
   feather. A censored label wins where it overlaps a window
4. Watermark

Normal mode never runs through this compositor, so its output is
unchanged byte for byte.

### Settings

| Setting | Default | What it does |
|---|---|---|
| `reverse['enabled']` | `False` | the switch. `--reverse on/off` overrides it for one run |
| `reverse['frame_style']` | blur `triple_box`, strength 7, `dim` 0.4 | **Whole-picture effect** uses one style dictionary with `blur` (`triple_box` or `box`), `pixel` (`mosaic` or `square`) or `bar`. See the strength units below. **Dim by (%)** shows 0 to 100 and stores the corresponding fraction in `dim` |
| `reverse['empty_frame']` | `'passthrough'` | **Frames with nothing found** controls the whole-picture effect where no trigger qualifies, even if parts were detected. `'passthrough'` leaves the effect off and `'obscure'` keeps it on. Individual censors still apply |
| `reverse['fade_seconds']` | `0.25` | fade between clear and obscured. 0 is a hard switch |
| `reverse['trigger']['labels']` | `None` | labels whose detections can activate the background above the trigger confidence. `None` follows censored labels and an explicit list must contain at least one label |
| `reverse['trigger']['overrides'][label]` | omitted | `True` enables qualifying detections and retained censor or Show boxes. `False` disables both sources for this label. Remove the key to inherit the list and box rules |
| `reverse['trigger']['min_prob']` | `0.30` | a detection triggers when its score is above this. At or above `global_min_prob`, since nothing below the floor is stored |
| `reverse['trigger']['hold_seconds']` | `0.5` | how long the frame stays obscured after each trigger detection or the end of an activating window |
| `reverse['censor']['labels']` | `None` | labels censored even on a clear background, each with its own style. `None` means `items_to_censor` |
| `reverse['censor']['overrides']` | `{}` | `{label: keys}` for reverse mode only: any `item_overrides` key, look keys included, e.g. a different style list while the frame is blurred |
| `reverse['censor']['inactive'][label]` | omitted | a remembered override dictionary for an uncensored label. What to hide restores it on reactivation. Dormant values have no rendering or cache cost |
| `reverse['windows']` | `{}`: none. Which labels show through is taste, so it is yours to set; the [example local config](#example-local-config) shows `face_femme` with area safety 1.0 (twice the detection's width and height), an ellipse and feather 0.3 | `{label: entry}`, never censored. An entry of `{}` inherits every tuning key |
| `reverse['windows'][label]['activates_background']` | `False` when omitted | `True` activates the background whenever this Show window is visible, independently of the trigger list |
| `reverse['person_windows']['enabled']` | `False` | whole male bodies left uncensored, from [person masks](#person-segmentation) |
| `reverse['person_windows']['male_labels']` | `face_masc`, `exposed_chest` | detections that make a person male |
| `reverse['person_windows']['female_labels']` | `face_femme`, `exposed_breast`, `exposed_vulva` | detections that count against it |
| `reverse['person_windows']['evidence_min_prob']` | `0.40` | how sure a detection must be to count as evidence |
| `reverse['person_windows']['track_iou']` | `0.30` | box overlap that links a person to the same person in the next sample |
| `reverse['person_windows']['track_max_gap_seconds']` | `1.0` | how long a person can go undetected and still be the same track |
| `reverse['person_windows']['shrink']` | `0.02` | fraction of the person's shorter side trimmed off the mask edge |

Blur and pixel **Strength** use [Style scaling](#censor_scale_strategy).
With the shipped `feature` strategy, the full frame is the box, so 7 scales
to 7% of the frame's shorter side. With `image`, 7 scales to 7 thousandths
of its longer side. With `none`, the renderer uses 7 unscaled. For a frame
at 1920 × 1080, those inputs to the effect are 75.6, 13.44 and 7 respectively,
before the blur method or pixel pattern applies its own sizing rules.
**Dim by (%)** at 40 stores `dim: 0.4` and removes 40% of the brightness from
the frame layer at full effect. Clear windows retain the original brightness.

**Keep clear during the effect** creates a window. A new window normally
triggers while visible. Turn off **Trigger effect** to keep that window clear
while something else activates the effect. Saved windows and explicit trigger
lists keep their existing behavior until edited. See the [desktop reverse
guide](docs/guides/looks.md#show-selected-parts-through-an-obscured-frame).

As shipped, reverse mode has no windows and censors `items_to_censor`,
which is empty, so turning it on with nothing else set would change no
frame, and `betatv.py` stops before detection saying so. Mirror what you
choose for normal mode: set `items_to_censor`, then the windows.

A label is a window or censored, never both (validation error). A window
entry takes `activates_background`, `censor_shape`, any backend-tunable key (`min_prob`,
`time_safety`, `width_area_safety`, tracking and smoothing keys), and a
`censor_style` that can only be `{'type': 'show'}`, with optional
`feather`, `shape`, `weight` and area safety keys (a weighted list of
show variants works). Any other style in a window is an error: censor the
label through `reverse['censor']` instead.

### Person windows: whole male bodies

The nudity detectors report parts, not people, so a `face_masc` window
leaves the rest of the man under the frame style. Person windows add a
second model ([person segmentation](#person-segmentation)) that outlines
every person in each sampled frame, and leave a person's whole outline
uncensored when the detections inside it say he is a man.

- **Who counts as male.** A detection (at or above `evidence_min_prob`,
  after the same dedup, promotion, geometry and suppression stages
  tracking uses) votes for the one person whose outline holds its
  centre: their outline, not just their box. One inside two overlapping
  outlines votes for neither, since it can't say whose it is. People are
  linked from sample to sample by box overlap, so a man whose face is
  visible in one sample stays a man while he turns away. A track is male
  with at least one male vote and more male votes than female ones.
  `exposed_penis` is not male evidence: in penetration it sits inside the
  partner's outline, so it outvoted her own face and showed her whole
  body. On reverse previews of a 28-file library, 852 of 880 penis votes
  inside a single outline went to otherwise-female tracks
- **Overlap: whoever isn't a man is cut out of the men.** Every outline
  that isn't shown (a woman's, or anyone not attributed) is cut out of
  the shown ones, so where a woman overlaps a man she stays under the
  frame style and he stays clear around her. `shrink` trims shown
  outlines and grows cut-out ones, so the boundary between them goes to
  the frame style. Censored labels still win wherever they overlap
- **Two bodies in one outline.** When the model returns two overlapping
  people as one outline, there is nothing separate to cut out. A female
  detection inside a man's outline that no separate non-male outline
  accounts for means that: he is not shown at that sample
- **Between samples** a window is the overlap of the two samples'
  outlines, so a moving body loses its leading and trailing edges to the
  frame style rather than dragging a clear patch over what it left. Past
  the last sample, or across a gap of more than 1.5 sample intervals,
  nothing is shown
- **Anyone not attributed stays obscured**: no evidence, no window

The pass runs in a thread alongside detection, over the same sampled
frames, and is cached beside the detection caches
(`<hash>-person-<backend>-<fps>-p<key>.npz`), so a re-render or a
retuned attribution setting never re-runs it. It resumes the way
detection does: a checkpoint every `detection_checkpoint_frames` samples
and one on Ctrl-C (or when the file fails), so a re-run picks up where
it stopped. The checkpoint shares the cache's key, so a changed person
model starts over rather than mixing two models' outlines. The person model is part
of the censor key while person windows are on. With person windows on
and the model missing, the run refuses to start and says to run setup.

### What each kind inherits

- **Tuning keys** (confidence, padding, tracking, smoothing, paired
  style, geometry) come from wherever they are set, for both kinds: the
  shared `item_overrides`, the backend tier, the variant tier, then the
  structure profile
- **Look keys** (`censor_style`, `censor_shape`): a **censored label
  keeps them**, which is the point; a **window never inherits them**
  (with no `censor_shape` of its own a window is `default_censor_shape`)
- **Reverse-mode keys apply last**, a window entry or a censored label's
  override, over the profile too, and for reverse mode only. Normal mode
  is untouched by anything in the block

A censored label draws exactly what normal mode draws inside its shape.
What differs is around it: the feather ring and the corners outside the
shape fade into the frame style instead of the original, a sticker is
clipped to the label's shape (normal mode draws the whole sticker), and a
style's negative area safety (the vertical bar variants) leaves the rest
of the detection under the frame style instead of clear.

`time_safety` is inherited, which keeps a window open briefly after the
target leaves. Override it in the window if that shows too much.

**Window size.** A window is the detection's box unless it sets
`width_area_safety` / `height_area_safety`, which grow it about its
centre: 1.0 doubles each side (four times the area), 0.41 doubles the
area. The shipped windows use 1.0. Detector boxes are tight, so at 0 a
busy frame becomes a scatter of face-sized holes in the frame style with
too little around them to tell what is going on. The cost is the
direction reverse mode treats as worse: everything inside the larger box
is shown, including unlabelled skin beside a face. Censored labels still
win where they overlap a window, and person windows are unaffected.

**Window edges.** The shipped windows are ellipses with feather 0.3,
which read as soft spotlights rather than rectangles cut out of the
frame. In a box twice the detection's size, the whole detected box stays
fully clear and about half the window is clear before the fade begins;
the fade runs out to the ellipse's edge, and the window's corners are the
frame style. Feather 0.4 starts dimming the detection's own corners.

**Frame style strength and dim.** The frame style hides detail; how much
of the scene it leaves readable decides whether the windows make sense.
At strength 20 (about a 216 px kernel at 1080p) the background turned to
smears of colour, and windows floating in them were hard to place. 7
still removes detail but leaves bodies and the room recognisable. `dim`
then darkens the frame layer so the windows stand out: 0.4 leaves 60% of
the brightness. It applies to the frame layer only (windows are restored
from the original afterwards, censored labels keep their normal look),
it fades in and out with the frame style, and it costs one pass over the
frame, about 5 ms at 4K on two threads. Darkening alone hides nothing,
so it goes with a blur or a mosaic, not instead of one.

### When the trigger fires

Three sources can activate the background. Their overlapping intervals merge.
A per-label trigger override takes precedence over all three. For example,
set `reverse['trigger']['overrides'] = {'face_femme': False}` to censor
a selected face without activating the background. Another label can still
activate it. A clear window restores original pixels during the effect.
Leaving a part unselected lets the effect cover it.

- **Trigger detections**: detections of a trigger label scoring above
  `trigger['min_prob']`, read **after** cross-size dedup, promotion, the
  geometry filter and suppression, but **before** each label's own
  `min_prob` and before tracking. Each one at time `t` holds the frame
  obscured over `[t - one sample interval, t + hold_seconds]`. The lead
  exists because detection looks only every 1/fps seconds: the target
  can be on screen for up to one interval before the first detection
  that sees it. Consecutive samples always join into one interval
- **Activating windows** use the boxes retained for display. A window
  with `activates_background=True` and `min_prob=0.18` can activate
  at 0.22 even when the separate trigger cutoff is 0.30. Video uses the
  visible span after tracking, including interpolation, then adds
  `hold_seconds`. Rejected tracks contribute nothing through this rule.
  With the flag off or absent, a label listed in `trigger.labels` can
  still activate through its detection score
- **Censored boxes** activate the background for their full retained span
  unless the part's trigger override is off. This covers gaps longer than
  `hold_seconds` and scores below the separate trigger cutoff

The fade **looks ahead**: betatv renders offline, so the fade-in
finishes by the start of the obscured interval and the fade-out starts
after it ends. Fades only ever add obscuring outside an interval, never
remove it inside one.

BetaStare checks the same three sources at a single instant. A
continuation-only detection needs an existing video track. Hold and
fade apply only to video. Whole-person masks use their own evidence
cutoff of 0.40 by default. Figure previews use
authored boxes without person segmentation. Reverse tiles force the
frame effect on to demonstrate the look.

A completed reverse run reports zero qualifying trigger intervals when
none of these sources activated. With `passthrough` the background stayed
clear. With `obscure` it stayed obscured. Skipped files have no new
measurement.

### Error economics

| outcome | effect | direction |
|---|---|---|
| trigger misses (target on screen, no trigger detection, no censored box) | **whole frame clear** | largest reveal |
| trigger fires falsely | frame obscured needlessly | fails closed |
| censored label misses (frame triggered) | target under the frame style | fails closed |
| window false positive (a breast detected as `exposed_chest`) | that patch shown clear | small reveal |
| window padding | more surroundings shown | small reveal |

The trigger wants recall (low `min_prob`, generous hold) and windows want
precision (higher `min_prob`, tight or negative padding). Censored boxes
holding the trigger on cover the gap between a censored label's
`min_prob` and the trigger's. A window that overlaps a censored label
loses the overlap, but the rest of the window (a penis window around a
vulva box) is shown.

### Cost

Measured with `betabench reverse` on a 12-thread laptop (3840x2160,
one core per value, x264 at the time):

| frame style | ms per frame |
|---|---|
| `pixel` `mosaic` s4 | 11 |
| `blur` `box` s20 | 31 |
| `bar` | 45 |
| `blur` `triple_box` s20 | 78 (the earlier default) |
| `pixel` `hex` s4 | 930 (rejected by validation) |
| `blur` `gaussian` s20 | 4,765 (rejected by validation) |

Whole pipeline with every frame triggered: 7.1 to 6.2 fr/s (+14%
render), output 0.48x the size. 63% of the library's runtime would be
triggered, so passthrough saves less than it might. NVENC has since made
encoding cheaper, so the frame style is a larger share of render time
than these numbers suggest; re-run `betabench reverse` (the hub's
`--with-reverse`) for current figures; its frame-layer rows include the
shipped style, the same without `dim`, and strength 20. `box` or
`mosaic` is the lever if `triple_box` costs too much.

### Limitations

- **See-through styles show the original.** A censored label's style is
  drawn over the original before it goes into the frame, so a sticker's
  transparent areas, and a bar thinner than its box (`thickness` < 1),
  show the original pixels there, not the frame style. Validation warns
  per label, so a label you give sticker styles warns on every run with
  reverse on. Give the label a reverse-only
  `censor_style` without them in `reverse['censor']['overrides']` if
  they show too much. A future option could draw them over the frame
  style instead
- **A sticker or bar that reaches past its box** (`scale` or `thickness`
  above 1) is clipped to the box; past it is the frame style
- **Person windows need evidence.** A man with no male detection inside
  his outline anywhere in his track stays obscured, and the two models
  can disagree about where a body ends. Outlines are coarse: the model's
  own mask is 160 cells along the frame's longer side at `picture_size`
  640 (24 px per cell at 4K), smoothed when scaled up.
  `tools/analysis/analyze_person_windows.py` (an analysis hub step)
  measures how often this happens on your footage, from a reverse run's
  person caches: frames with a man shown, every outline by how it was
  attributed (shown, female evidence, no evidence, mixed, merged-outline
  backstop) and where each evidence detection fell (inside one outline,
  two or more, or none). Many outlines with no evidence point at a
  person model that tells men from women itself; much male evidence
  outside every outline points at a larger person model size
- **Overlapping bodies.** A woman is cut out of a man only when the
  model outlines her separately. When it merges them and none of her
  `female_labels` is detected inside the merged outline at that sample,
  her unlabeled skin inside it is shown with him
- **Fades are not merged across short gaps.** Two intervals closer than
  twice `fade_seconds` dip toward clear between them; raise
  `hold_seconds` to bridge gaps instead

## Person segmentation

`person_backend` picks the model behind
[person windows](#person-windows-whole-male-bodies). It is shaped like
`detector_backend`: `'selected'`, one block per backend, a
`model_variant` per backend, and environment overrides for sweeps
(`BETASUITE_PERSON_BACKEND_OVERRIDE`, `BETASUITE_PERSON_VARIANT_OVERRIDE`).
Adapters live in `segmenters/`, beside the detectors in `detectors/`.

| Backend | Variants | Status |
|---|---|---|
| `rf_detr_seg` (default) | `nano` (default), `small`, `medium` | Roboflow RF-DETR-Seg, COCO class 'person'. Apache-2.0, every size |
| `yolo11_seg` | `n`, `s` (default), `m` | Ultralytics YOLO11-seg, COCO class 'person'. AGPL-3.0 |

Every size of both is hosted pre-exported (see SETUP.md, Models). Setup
installs the shipped one, RF-DETR-Seg nano, so person windows work
offline once installed. If the model in use is missing when person
windows run (a size picked later, or a file removed), the run downloads
it before the job's first file, the way the Models page installs a
model. A `model_path` the project does not host must already exist, or
the config check refuses to start.

| Setting (`person_backend['yolo11_seg']`) | Default | What it does |
|---|---|---|
| `model_variant` | `'s'` | which size; `model_path` overrides the file |
| `picture_size` | `640` | the longer side of the model input. The shorter side is padded only to the next multiple of 32, so a 16:9 frame runs at 640x384 |
| `min_prob` | `0.35` | person score floor |
| `nms_iou` | `0.5` | overlap at which two candidates are one person |
| `batch_size` | `4` | frames per model call; `None` picks 4 on a GPU and 1 on the processor |

| Setting (`person_backend['rf_detr_seg']`) | Default | What it does |
|---|---|---|
| `model_variant` | `'nano'` | which size; `model_path` overrides the file. The picture size comes with it: 312, 384 or 432 pixels square for `nano`, `small`, `medium` |
| `min_prob` | `0.35` | person score floor |
| `batch_size` | `None` | frames per model call. `None` picks 4 when the model runs on a GPU and 1 on the processor, the faster choice on each (below) |

Both mask adapters key their caches by the exact segmentation `min_prob`.
YOLO11-seg also keys by exact `nms_iou`. The next relevant run after
upgrading computes the masks again once and redraws results that use
them. Existing files stay on disk. Mask confidence controls which
outlines qualify. Reverse `evidence_min_prob` separately controls which
part detections can vote inside a qualifying outline.

RF-DETR-Seg has no `picture_size` and no `nms_iou`. The picture size is
fixed in the `.onnx` file when it is exported (rfdetr exports no
other way), and the adapter reads it from there; setting
`picture_size` is a validation error rather than a silent no-op. Every
frame is stretched to that square, the way Roboflow trains and runs the
model: on real 16:9 footage a letterbox found fewer people and drew
worse outlines at every size. DETR-style models give each person one
query out of a fixed set, so nothing needs merging. Near the score floor
two queries sometimes nest one box inside the other; they are kept,
because merging could also swallow a second, overlapping person, and an
outline that is not a man's has to stay to be cut out of his.

**Runtime.** The models run through onnxruntime like the detectors, so
the runtime environment has no PyTorch. Maintainers export them once
from the upstream weights in a throwaway environment
(`tools/release/export_models.py`) and host the files. The decoder was checked against Ultralytics' own
predictor on its sample images: the same people, the same scores, box
IoU 1.00 and mask IoU 0.98 to 0.997.

**Cost.** One more model pass per sampled frame, overlapped with
detection. `betabench persons` (or the analysis hub's `--with-persons`)
times every size on your footage and writes preview images with the
outlines drawn, for choosing a size on this machine. Through the whole
pass (letterbox, model, masks) on real source frames, batch 4, on a
Ryzen 9 5900HS with an RTX 3070 Laptop GPU and onnxruntime-gpu 1.26, over
two runs: s 8.9 to 10.3, n 9.2 to 12.1 and m 14.7 to 16.4 ms per frame,
with s finding as many people as m (147 and 146 on 120 frames, n 139).
At 9 fps sampling, an hour of video is about 32,000 frames, so s adds
about 5 minutes per hour of video where detection does not hide it.

**RF-DETR-Seg against YOLO11s.** Same machine, same 96 real frames (12
source videos, mostly 1080p), the whole pass, batch 4 unless noted, median
of three trials:

| | GPU (CUDA) | CPU (onnxruntime 1.26, 16 threads) | people found |
|---|---|---|---|
| `yolo11_seg` `s` | 21.6 ms | 126 ms | 240 |
| `yolo11_seg` `n` | | 67 ms | 231 |
| `rf_detr_seg` `nano` | 12.0 ms | 184 ms (batch 1; 242 at batch 4) | 266 |
| `rf_detr_seg` `small` | 16.5 ms | 271 ms (batch 1; 339 at batch 4) | 260 |
| `rf_detr_seg` `medium` | 23.0 ms | | 269 |

On a GPU, RF-DETR-Seg small is about a quarter faster than YOLO11s and
nano close to half; on a CPU, both are slower than YOLO11s (nano 1.5x,
small 2.1x) and batching makes them slower still. Nearly all of
RF-DETR's time is the model: decoding its masks costs about 0.2 ms per
frame, against 16 to 24 ms for YOLO11's on a CPU.

There is no ground truth for this footage, so accuracy was scored
against the people that both of the biggest models (YOLO11m-seg and
RF-DETR-Seg 2XL) agree on, 167 people over the 96 frames: YOLO11s found
98.2% of them and RF-DETR-Seg small 98.8%, each at its 0.35 floor.
RF-DETR finds 20 to 30 more people beyond those, which may be people
YOLO missed or false finds; outline quality cannot be ranked this way,
since each family's outlines agree best with its own big model. Check
the preview images `betabench persons` writes before switching.

**The default: RF-DETR-Seg nano.** `betabench persons` compares every
model with the one in use on the same frames: which outlines match (mask
IoU 0.5), how each frame's outlines are attributed from the detector's
own boxes, and whether the windows shown agree. Over 416 frames from 52
source videos (720p to 1080p, nudenet_v3 640m as the detector), against
YOLO11-seg s:

| | outlines | only this model (with a body part inside) | frames with a man shown | windows lost / gained | GPU ms a frame |
|---|---|---|---|---|---|
| `yolo11_seg` `s` | 532 | | 26 | | 25.7 (batch 1) |
| `rf_detr_seg` `nano` | 691 | 251 (137) | 28 | 5 / 7 | 12.0 (batch 4) |
| `rf_detr_seg` `small` | 697 | 247 (139) | 26 | 4 / 4 | 17.0 (batch 4) |
| `rf_detr_seg` `medium` | 705 | 250 (136) | 28 | 2 / 4 | 23.9 (batch 4) |

Nano shows a man's window on as many frames as YOLO11s, finds about 30%
more people (over half of the extra outlines hold a detected body part,
so most are people YOLO missed), and is about twice as fast on a GPU. On
the processor it is slower: on an idle machine, two runs, nano 157 to
184 ms a frame at batch 1 against YOLO11s 115 to 117 ms at batch 4. The
person pass overlaps detection, so on the processor the cost is part of
that difference, not all of it.

---

## Render-time motion interpolation

### The flicker that no blur setting could fix

Detection samples at `video_censor_fps`; the render writes **every**
source frame. At 9fps detection on a 120fps source that is 13.3 output
frames per sample. Two consequences, and the second is the one that
mattered:

1. **Held geometry.** Each box's rectangle was whatever its sample said,
   held until the next sample replaced it, so the box teleported. Measured
   on a real cache: 5.1px median jump, 14.1px max, nine times a second.

2. **Overlapping samples.** `time_safety` makes a box live for *longer*
   than the sampling interval (0.17s against 0.111s, 153% coverage), so on
   most output frames **two** consecutive samples of the same object are
   live at once. Measured on real footage: 54.5% of frames. The blur
   overlap strategy unions them, so the rendered rectangle grew and shrank
   as the overlap came and went: `78x86, 78x87, 77x86, 79x91` on
   consecutive frames, oscillating at the sample rate.

(2) is the pulsing, and it explains why strength, method, `blur_edge_margin`
and `position_smoothing` all failed to touch it. Those change what *fills*
the box; this moves the box's *boundary*. `position_smoothing` smooths
between **samples**, not between **output frames**, so it cannot see this
at all.

### `render_motion_interpolation`

`True` (default) slides each box's geometry linearly between its own
adjacent samples, so it moves at output frame rate instead of jumping at
sample rate. Never extrapolated: before a track's first sample or after
its last, the box holds, which is the old behaviour.

### `render_motion_max_span_seconds`

Longest sample-to-sample gap to blend across. `None` (default) means two
sampling intervals. Across a longer hole the object genuinely was not
seen, and sliding through it would draw a censor along a path nobody
detected, so the box holds instead.

### `render_motion_collapse_max_growth`

Default `1.15`. When two samples of one object are live on the same frame,
collapse them to one box if their union is no more than this multiple of
the larger box's area. `1.0` disables the collapse.

The collapse is what actually removes the pulsing, sliding alone does
not, because both boxes stay live and the union still oscillates. But it
is **not free**, and an earlier version of this document claimed it was on
the strength of a single-track measurement. Measured properly with pixel
masks over a real 120fps/9fps cache, collapsing gave up **531,339 pixels**
that the old behaviour censored, **34% of them inside the nearest real
detection** rather than union margin, up to 4,055px on one frame.

The gate exists because the cost is not uniform. When two live samples
nearly coincide their union is a couple of pixels wider than either, and
collapsing loses nothing. When the object is moving fast they straddle the
motion and the union covers the whole swept path, a real safety margin.
So the collapse applies only where it is nearly free, which is also
exactly the near-still case where the eye notices pulsing; during fast
motion the motion itself masks it.

### `render_motion_size_window_seconds`

Default `0.25`. Holds each track's rectangle at the largest size it was
sampled at within this many seconds either side, centred where the
interpolation put it. `0` means the whole track; `None` disables it.

This is what pays back the collapse's coverage cost, because a box sized
to its track's maximum is never smaller than any sample in range. It is a
straight dial, measured over the whole real slice against the old held
behaviour:

| `size_window` | lost detected px | worst frame | area step p99 | censored area |
|---|---|---|---|---|
| `None` (off) | 531,339 | 4,055 px | 151 | −1.7% |
| **`0.25`** | **352,260** | **2,521 px** | **126** | **−0.0%** |
| `0.5` | 298,985 | 2,521 px | 80 | +1.3% |
| `1.0` | 219,475 | 2,488 px | 72 | +4.0% |
| `2.0` | 153,016 | 2,111 px | 68 | +7.4% |
| `0` (whole track) | **48,652** | **2,089 px** | **0** | **+20.2%** |

`0.25` is the default because it recovers a third of the lost coverage for
no measurable extra area. The whole track is the best coverage available
and the only setting that takes the residual size pulse to **zero**, but
20% more blurred area is a judgement about the footage rather than a
number, so it is opt-in rather than the default.

The window matters for a second reason: a subject who genuinely changes
size, one approaching the camera, would have a whole-track maximum hold
the largest size for the entire track.

### Why these are in the censor key

All four change rendered pixels, so all four are in `censor_identity()`.
A censored video cached under one value is not served for another. Every
video rendered before this feature existed will correctly miss the cache
and re-render once.

### `type: 'pixel'`

`pattern`: `'square'` / `'mosaic'` (the same technique, two common
names) or `'hex'`. `strength`: block size in source pixels.

```
mosaic                          hex
┌──┬──┬──┬──┐                   ⬡ ⬡ ⬡ ⬡
├──┼──┼──┼──┤                    ⬡ ⬡ ⬡ ⬡
├──┼──┼──┼──┤                   ⬡ ⬡ ⬡ ⬡
└──┴──┴──┴──┘                    ⬡ ⬡ ⬡ ⬡
```

A **lower** `strength` means **less** obscuring (smaller blocks). Real
testing showed low values letting too much detail through.

> The hex grid was rewritten from a per-cell mask-and-scan
> loop into one analytic labelling pass: 21 to 175 ms per box per frame
> down to about a millisecond. It is also a correct non-overlapping
> tessellation now, where the old generator produced overlapping
> hexagons that partially overwrote each other. The rendered pattern is
> therefore slightly different: regular where it used to be subtly
> irregular.

### `type: 'bar'`

`color` as `(r, g, b)`. `thickness` as a fraction of the box height,
centred within it.

```
thickness = 1.0            thickness = 0.35          thickness = 0.175
┌──────────┐               ┌──────────┐              ┌──────────┐
│██████████│               │          │              │          │
│██████████│               │██████████│              │▬▬▬▬▬▬▬▬▬▬│
│██████████│               │          │              │          │
└──────────┘               └──────────┘              └──────────┘
fills the box              reads as a censor bar     risky (see below)
```

**The bouncing-exposure trap.** A box's rendered position is static for
its whole `time_safety` window. A thin bar covers only a fraction of the
box height, so real motion during that static window can briefly expose
skin above or below the bar. Confirmed against real footage at
`thickness: 0.3`. If bars start exposing skin during tuning, the thin
end of the range is the first thing to check.

`span_extend` (0 to 1) reaches past the tight two-box rectangle toward the
frame edges when `merge: 'span'` is active. 0.0 is detection-to-detection;
1.0 is edge to edge. Horizontal only.

### `type: 'sticker'`

`images` lists explicit files in selection order. `dir` adds matching
`*.png` files in name order. `scale` defaults to 1.0. A look with both
path settings cleared draws from the library stickers tagged for that
label. The detector can reuse its work when the sticker source changes.

Image transparency defines the silhouette. An opaque image is a rectangle.
`shape` controls the fallback bar and clips the effect to the window in
reverse mode. `feather` softens the transparent sticker edge, the fallback
bar edge, and the reverse window edge. If no image is usable, rendering
uses a black bar and logs a warning.

Folder and image-list looks now identify the contents as well as the paths.
Changing a file in place, changing the explicit order or changing the
folder's PNG membership can require a new render. The render uses the same
image snapshot that identified its result and chunks.

OpenMoji and Twemoji both publish plain PNG emoji sets that drop
straight in.

### `censor_overlap_strategy`

What happens when two same-label, same-style boxes overlap. Per style
**type**; a style dict's own `merge` overrides it per variant.

| Strategy | Behaviour |
|---|---|
| `'none'` | Each box censored independently |
| `'single-pass'` | Overlapping boxes merged into one covering rectangle |
| `'span'` | Exactly two boxes bridged into one rectangle, overlapping or not |

```
'none'                'single-pass'            'span'
┌───┐ ┌───┐           ┌─────────┐              ┌───┐    ┌───┐
│ A │ │ B │           │  A + B  │              │ A │────│ B │
└───┘ └───┘           └─────────┘              └───┘    └───┘
                      (only if overlapping)    (as if a line were drawn)
```

`'span'` is restricted to exactly two boxes. Three or more same-label
boxes in one frame is far more likely two people than one person with an
unusual body-part count, and spanning a bar between two people reads as
one region, worse than doing nothing.

All three only apply when the shape is `'box'`.

### `censor_scale_strategy`

How `strength` is interpreted.

| Value | Multiplier | Meaning |
|---|---|---|
| `'feature'` (default) | `min(box_w, box_h) / 100` | scales with the censored thing |
| `'image'` | `max(img_h, img_w) / 1000` | scales with the frame |
| `'none'` | 1 | raw pixel count |

**What you see.** With `'feature'`, the same `strength` reads as
similarly strong whether the subject is close to camera or far away.
With `'none'`, a distant subject gets over-censored relative to its size
and a close one under-censored.

### `blur_fast_approximation` and `blur_approximation_min_kernel`

**True** and **21**. Heavy Gaussian blurs are computed at reduced
resolution: downsample, blur with the proportionally smaller sigma,
upsample.

**What you see.** Nothing, at obscuring strengths, the detail the
approximation loses is exactly the detail the blur exists to destroy.
Measured against the exact kernel:

| Region | Kernel | Exact | Approximate | Speedup |
|---|---|---|---|---|
| 200x200 | 101 | 6.73 ms | 0.11 ms | 61x |
| 300x300 | 121 | 13.52 ms | 0.41 ms | 33x |

Kernels below `blur_approximation_min_kernel` are never approximated:
the exact blur is already cheap there, and approximating a small kernel
is visible.

Turn it off to compare:

```bash
python3 tools/bench/betabench.py render --no-blur-approximation
```

It is part of the censor cache key, so switching it produces a distinct
output filename rather than overwriting.

---

## Area safety and time safety

### `default_area_safety`, `width_area_safety`, `height_area_safety`

Fractional padding around the detection box. Negative shrinks.

```
area_safety = 0          area_safety = 0.5        area_safety = -0.3
┌────────┐               ┌──────────────┐          ┌─────┐
│ detect │               │  ┌────────┐  │          │┌───┐│
│  -ion  │               │  │ detect │  │          ││det││
└────────┘               │  └────────┘  │          │└───┘│
                         └──────────────┘          └─────┘
exact box                25% wider each side       censors less than detected
```

Settable at three levels, most to least specific: the **style** variant,
the **item**, then `default_area_safety`. That lets a randomised style
list tune how generously each variant pads, the same way it tunes
strength and feather.

**What you see.** Positive values cover more, at the cost of censoring
things next to the detection. Negative values are used with elliptical
and bar styles where the box's corners are empty anyway.

### `default_time_safety`, per-label `time_safety`

How long a detection's censor persists, centred on the detection:

```
                    detection at t
                          │
   ├──────────────────────┼──────────────────────┤
   t - time_safety/2      t      t + time_safety/2
   └──────────── the box is rendered ────────────┘
```

**What you see.** Larger values cover motion between samples, at the
cost of the censor lingering after the thing has gone and appearing
before it arrives. **0.30** default.

The backward half is why track confirmation costs less latency than it
looks: by the time a track confirms, its first box's window has already
started.

**How to pick it: the floor is the sampling interval.** A box has to
stay up until the next sample, or consecutive detections leave an
uncensored flicker between them. At `video_censor_fps = 9` that interval
is 111ms, so `time_safety` below ~0.11 opens gaps. Everything above that
floor is buying motion tolerance and paying for it in bleed:

| `time_safety` | bleed past a true edge | overlap between samples |
|---|---|---|
| 0.35 | 175 ms each side | +239 ms |
| 0.30 | 150 ms | +189 ms |
| 0.22 | 110 ms | +109 ms |
| 0.18 |  90 ms |  +69 ms |
| 0.11 |  56 ms |    0 ms, no margin for a dropped frame |

> **Changed:** `exposed_breast` 0.35 → 0.22 and `exposed_vulva`
> 0.27 → 0.20, reported as censoring that appears before an exposure and
> persists after it. Both keep a full sampling interval of overlap, so
> neither opens a gap; what they give up is tolerance for a subject that
> moves a long way between two samples. If censors start flickering
> mid-scene rather than bleeding past the edges, that is this change
> going too far and the values want to come back up, not down.

The window is symmetric, so it cannot be tuned for "appears too early"
and "persists too late" independently, one number moves both edges. If
only one side is wrong, the cause is more likely a track coasting past a
shot cut (see `shot_cut_detection_enabled`) than this setting.

---

## Rendering and encoding

### `render_workers`

How many render chunks encode at once. **0** means auto: CPU count / 2,
capped at 8, never more than the number of chunks.

**Why CPU/2.** Each worker runs both a Python compositing loop and an
x264 encoder. Oversubscribing makes every chunk slower without
finishing any sooner. Encoder threads are divided between workers
automatically.

**What you see.** On an 8-core box with `render_chunk_seconds: 180`, a
one-hour video splits into 20 chunks and finishes in roughly the
wall-clock of three, rather than of twenty.

The histogram `summarize_run.py` prints is how you check this is really
happening. "1 worker x5 file(s), 2 worker(s) x2 file(s)" means the
parallel renderer is idle, and no `render_workers` value fixes that,
the chunk size is what decides how many chunks exist to hand out.

**Memory caps it too (Linux).** Every worker holds its own decoder,
frames in flight and ffmpeg encoder, and all of them grow with the
frame's pixel count. A 16-thread laptop with 15 GiB of RAM (Ryzen 9
5900HS, RTX 3070 Laptop, h264_nvenc) got 8 workers for a 4096x2160 file and the kernel's out-of-memory
killer killed betatv twice, about 25 frames per worker into the render;
the 1080p file before it rendered fine with the same 8. So the CPU
count is now lowered to what fits in `MemAvailable` at the start of
each render:

    workers <= ( MemAvailable - render_memory_reserve_mb )
               / ( render_worker_mb_per_megapixel x frame megapixels )

never below 1, and logged with the numbers it used. It applies to an
explicit `render_workers` as well, with a warning, because the
alternative is a SIGKILL that leaves nothing in the log. Swap is not
counted. Chunk sizes are still planned from the CPU count, so changing
these never invalidates chunks a killed run already finished. Off on
platforms without `/proc/meminfo`, where the count is CPU-only as
before.

### `render_worker_mb_per_megapixel`

Memory one render worker is assumed to need per megapixel of frame.
**200**. `None` turns the memory cap off.

**Where 200 comes from.** It was first read off those two kills (8
workers at 8.85 MP exhausted roughly 14 GiB, so at least ~1.75 GiB
each), then measured by `tune_machine.sh` on the same Ryzen 9 5900HS /
RTX 3070 Laptop with h264_nvenc p5: 184 to 204 MB per megapixel per
worker at 4096x2160, decode plus encode. At 200, 10 GiB available
holds 4 workers at 4096x2160 and 19 at 1080p. If a render is still
killed, raise it. Each stats row records `render_memory_available_mb`
and `render_memory_worker_cap`, so runs that did and did not run out
can be compared.

`tools/bench/tune_machine.sh` measures it: the render's decode and
encode at several worker counts with the process tree's memory sampled,
the worst per-worker figure plus 25% for the censoring the bench leaves
out. It depends on `render_decode_threads`, so the two are measured
together.

### `render_memory_reserve_mb`

Memory left out of the cap's arithmetic for everything else on the
machine (desktop, browser, the detector's own session). **2048**.

### `render_decode_threads`

Decoder threads per render worker. **None** keeps OpenCV's own choice,
one per core for every worker; **0** shares the cores out (cores /
workers); a number sets it.

OpenCV's FFmpeg backend gives each capture one decoder thread per core,
and frame threading keeps a decoded frame in flight per thread. For one
capture that is the fastest choice. A render opens one capture per
worker, so 8 workers on a 16-core machine ran 128 decoder threads and
held up to 128 frames in flight, competing for the same 16 cores: memory
grows with the worker count while throughput does not. Sharing the
cores out bounds both, which can let the memory cap allow more workers
at 4K. None stays the default until measurements across machines say
otherwise; `tune_machine.sh` measures both on yours and proposes 0 only
when it is clearly faster, or as fast and clearly lighter. An OpenCV
older than 4.6 cannot set it and decodes as before. Output frames are
identical either way.

### `render_chunk_seconds`

Seconds of video per render chunk. **180**. `0` disables chunking.

**Why 180 and not 600.** A file is split into
`ceil(duration / render_chunk_seconds)` chunks, and one worker renders
one chunk, so a file shorter than `2 x render_chunk_seconds` can never
use more than two workers, whatever `render_workers` says. At 600, a
library averaging six and a half minutes per file produced nine chunks
across seven files: five files ran on one worker, two on two, and the
rest of the cores sat idle through 84% of that run's wall clock.

180 gives a typical file three or four chunks, which is enough to keep
several workers busy without paying concat overhead on dozens of
fragments. The genuinely optimal value depends on your core count and
your typical file length, and it is a measurement rather than a
constant: `summarize_run.py` prints the worker histogram a run actually
achieved, which is the number to tune against.

**Why chunks exist.** A single continuous ffmpeg pipe cannot be resumed
if it is killed, you cannot append more encoded frames onto a truncated
file and get something valid. Each chunk is rendered to its own file and
only promoted to its trusted name once ffmpeg exits 0, the container is
readable, **and** the frame count matches. A restart picks up from the
first missing chunk.

Smaller chunks mean finer-grained resume and more parallelism, at the
cost of more concat work. Preview runs always use one chunk.

### `render_verify_frame_counts`

**True**. Compare frames actually written against frames planned.

> Previously a chunk whose decode died mid-file was a perfectly valid
> video file that was simply too short. It passed the container check,
> got promoted, and a later resume skipped it, silently truncating the
> output. The container check cannot see this; only the count can.

The final chunk is allowed to come up short, because container metadata
over-reports the frame count on some files. OpenCV derives an MKV's
frame count from its duration, and the duration includes the stream's
start offset, so an MKV starting at 0.067s plans two frames that do not
exist. Reproduced on a synthetic file: estimate 1201, real 1199, every
seek frame-exact. On one real run, all four MKVs came up 2 or 3
frames short and both MP4s matched exactly.

A shortfall of up to one second of frames is routine and goes to the
log file at debug. A bigger one is a warning, because a decoder that
died near the end of the file looks the same from inside the render.
Either way the chunk is accepted and the verdict is recorded beside it,
so a resume reuses the chunk instead of re-rendering it to reach the
same verdict, which every resume did before.

### `encode_video_codec`, `encode_crf`, `encode_preset`, `render_chunk_container`

`'libx264'`, **17**, `'fast'`, `'mkv'`. These work on any machine; a
machine with a faster encoder sets its own in `betaconfig_local.py` (see
"Local config"), which is where `betabench encode` and
`tune_machine.sh` put a recommendation.

CRF is quality: lower is better and larger, 17 is visually lossless for
most material, 0 is truly lossless, 51 is worst. Preset is the
speed/size trade: `ultrafast` through `veryslow`, same quality target,
bigger files at faster presets.

> One change removed an entire encode. The pipeline used to write
> `mpeg4 -qscale 1` chunks, concatenate them, and then re-encode the
> whole video to H.264, a full extra encode of every output and two
> generations of lossy compression. Chunks are now encoded directly as
> H.264 at these settings, concatenated by stream copy, and the audio is
> muxed by stream copy. One encode, one generation of loss.

If the source's audio codec cannot live in an MP4 (Vorbis or Opus in a
Matroska source), the copy fails and the mux retries with AAC. That is
logged, because re-encoding audio is a real quality decision.

**NVENC.** `encode_video_codec = 'h264_nvenc'` (or `hevc_nvenc`)
encodes on the GPU's dedicated encoder instead of the CPU. NVENC has no
CRF, and handed `-crf` it ignores it without an error and encodes at
its default bitrate, which is what this setting used to do. It now
passes `encode_crf` to NVENC as constant quality (`-cq`, with
`-b:v 0`), and translates x264 preset names to NVENC's `p1` (fastest)
to `p7` (best), so `preview_encode_preset = 'ultrafast'` becomes `p1`
rather than an error. `p1` to `p7` can also be set directly whenever
the codec is an NVENC one. Validation once knew only x264's
names and rejected the `p5` that `betabench encode` recommends, so a
config switched to NVENC failed `validate_config`; it now checks the
preset against the codec, and `p5` with `libx264` is still an error.

The cq and crf scales do not match number for number, so do not carry
17 across and assume the same quality. `betabench encode` times the
current encoder, two faster x264 presets and NVENC at cq 17, 19, 21 and
23 through the real chunk command with the real worker count, scores
each against the source (SSIM and PSNR on luma), and recommends one
within 0.25 dB of the current quality on both that renders more than 3%
faster, or one as fast whose files are more than 10% smaller; otherwise
it keeps the current one, with the settings to paste. On an RTX 3070
Laptop (driver 595, ffmpeg 8.0.1) it once recommended `p1` over `p5` for
39.1 against 39.1 fr/s at 4K, while
`p1` wrote 25% bigger files, which is why a difference has to clear the
noise first. Consumer drivers cap how many NVENC encodes run at once; the
bench opens as many as the render would and says if `render_workers`
has to come down.

Measured on real renders on a 12-thread laptop, render speed tracks pixel count
(38 to 75 million pixels a second), so 1080p renders at about 18 frames
a second and spends two thirds of its time rendering. That is the case
an encoder change is for.

### `detection_checkpoint_frames`

Samples between detection checkpoints. **500**. `0` disables.

A detection pass over a long video can take hours. Without
checkpointing it wrote its cache once, at the very end, so a kill at 99%
lost everything. Checkpoints go to a separate `.checkpoint` file, never
the trusted cache path.

### `ffmpeg_max_retries`, `ffmpeg_retry_backoff_seconds`

**2** and **5**. Additional attempts after the first, and the pause
between. A deliberate interrupt is never retried.

### `move_completed_sources`

Move each finished source out of the queue. **False**.

When a file's output is rendered and its stats row written, or a run
skips it because a valid output is already there, its source moves from
`../resources/uncensored_vids/<folder>/` to
`../resources/source/completed/<folder>/` (`betaconst.video_path_completed`).
A file that failed, a preview, and anything outside the uncensored tree
stay put, so the next run retries what did not finish. A file already at
the target is never replaced: the source stays and a warning says why.
Nothing else changes: outputs, caches and keys are the same either way,
and the analysis tools find a moved source by its content hash.

Why this and nothing more. Moving finished files by hand once carried two
unfinished ones along: their failures were never recorded because the
disk was full, so nothing showed they had not finished, and the full run
only reads the uncensored tree. The run is the one place that knows a
file finished, so it does the move, at the moment it knows. Anything
richer (moving outputs, renaming, per-profile destinations) is left to
you. The profile folder is kept under `completed/` and the folder rule
reads it there (`source_dir_parts` tries `video_path_completed` before
`video_path_source_backup`), so `completed/scene/` still means scene.
Off by default because it moves files you put somewhere yourself.

---

## Library catalog

### `catalog_scan_interval_seconds`

How often the app's library re-reads its watched folders, in seconds.
**300**. `0` reads them only when the app starts and when asked ("Scan
now", `catalog.rescan`).

A pass lists each folder and reads each file's size, modification time
and inode, never its contents, so it stays cheap on a local disk; on a
network share each file is a round trip. A pass never starts sooner than
ten times the last pass's own length after it ended, so a slow share is
not read back to back. New files are hashed once they hold still for a
few seconds, and never while a run is on (an app job or a command-line
run). Files added through the app are indexed at once whatever this
says. The catalog itself is described in `protocol/README.md`
("Catalog"). Moves no cache key.

The catalog is `catalog.sqlite` in the data folder. It holds two kinds
of thing. What it reads from the disk (the videos in the watched
folders, where each is, which outputs exist) can be built again with
`tools/setup/catalog_rebuild.sh` (`.ps1` on Windows). What exists only
there (the watched folders, type pins, run history and feedback marks)
is carried by a
rebuild while the old file can be read; keep a backup of the file for
those. `tools/setup/catalog_backup.sh` (`.ps1` on Windows) writes one,
safely while the app runs (default folder: `backups` in the data folder;
keep a copy off the machine), and puts one back with the app closed,
keeping the replaced file as `catalog.sqlite.pre-restore.bak`. On a new
machine, add the watched folders again: items are known by content, so
pins, history and feedback come back with each file a scan finds. Before a newer version changes the file's layout it
copies it to `catalog.sqlite.v<N>.bak` (the last three are kept), and a
file from a newer version is never opened.

A video's type pin, set in the app, outranks every rule here:
`force_structure_profile`, `profile_by_path_pattern`,
`profile_by_source_dir` and measurement, for the app's jobs and for
`betatv.py` alike. A type the library chose (a pin, or the folder rule
of a watched folder outside the 1.x tree) is in the file's censor key,
so choosing one renders the file again once and never reuses an output
made under another type.

---

## Preview mode

```python
preview_mode_enabled = False
preview_max_seconds = 20
preview_encode_preset = 'ultrafast'
preview_start_seconds = None
preview_random_slice = False
```

Preview mode uses a window of the video with its own output and cache
identities. The exact resolved start and length distinguish result files,
detections, person masks, shot scans and partial renders. For example,
`-preview@30.04s+8.0s` and `-preview@30.0s+8.04s` identify different windows.
The source frame rate still determines which frames are in each window.

When the window reaches the end, the suffix uses `+all` and retains any
nonzero start. Requests with the same resolved start that both reach the
end can reuse that window. A preview of a 15-second video from its
beginning uses `-preview+all` for either a 20- or a 60-second request.
Repeating a fixed window with matching settings can skip a completed,
decodable result. A random preview requests a fresh render.

Existing previews and caches stay on disk. New processing uses the exact
resolved window. Older names can still be inspected by tools that support
them. A name rounded by an earlier version supplies only its recorded
precision, and a name such as `-preview@600.0s` supplies no recorded length.

**`preview_start_seconds`** pins the requested start. Use a finite number
at or above zero. **`preview_max_seconds`** takes a positive finite length
in seconds. Both accept fractional values. Keep both settings fixed for
repeat comparisons.

Two edge cases, both handled per file because one setting is applied
across a directory of differently-sized videos:

- Start at or past the end of *this* video → that one file is processed **in
  full**, rather than clamped to a slice you never asked for.
- Start too late to fit the full window → backed up to the latest start
  that fits, with a warning.

**`preview_random_slice`** picks a random offset per file when
`preview_start_seconds` is unset and more than one start fits. The log
gives the exact value to pin for a repeat. Without a fixed or uniquely
determined start, the estimate leaves preview cache reuse unconfirmed.

The shot-cut scan is bounded by the preview window. Previously a
20-second preview of a two-hour file still paid for a two-hour
histogram scan.

---

## Logging and stats

```python
logging_enabled = True
log_path = '../output/logs/betasuite.log'
log_level = 'info'       # the log FILE
console_level = 'info'   # the TERMINAL
console_color = 'auto'   # color on the TERMINAL view
console_palette = 'standard'   # which colors
stats_enabled = True
stats_path = '../output/stats/betasuite_stats.jsonl'
```

Levels: `trace` < `debug` < `info` < `warn` < `error`.

Two independent levels so the file keeps the detail while the terminal
stays readable. `trace` is for per-frame and per-box detail that would
drown a debug log.

> Previously the detection and render loops each printed once per
> frame with a carriage return. On a terminal that is a redraw; piped to
> a log file it is one more copy of the whole line, which is how a
> 90-second video produced a 16 KB single-line log. Progress is now
> rate-limited: an in-place line on a tty, and a bounded number of real
> log records either way.

**`console_color`** (`'auto'`) is a highlighter pen for the terminal view
only. A file's start line (`processing 3/53: name`) is bold cyan, and its
finish line (`done 3/53: name  detect=...`) is bold green with the numbers
in plain green, so you can find where each file begins and ends in a long
scroll. `skipping` is dim, `failed` is bold red, other warnings are yellow,
errors red, and debug and trace dim. The log file never gets a color code:
the file's handler formats the same record on its own.

- `'auto'`: color only when the output is a terminal. Piped into `tee` or a
  file it stays plain. `NO_COLOR` set to anything turns it off, and
  `FORCE_COLOR` turns it on even when piped (useful for `| tee run.log` when
  you still want color on screen)
- `'always'` and `'never'` ignore the terminal check and both variables

The tools' own loggers follow the same rule. On Windows, `'auto'` asks the
console to understand the codes and stays plain if it will not.

Lines that belong to a phase of the run are colored by phase, and the
in-place progress line follows the same colors: detection (`size N: ...`,
`detect N`), structure (shot cuts, shot structure, structure profile,
promotion, tracking), reverse (`reverse:`, `person pass:`, `persons`),
render (`render ...`) and prep (transcode and preview slice). A line that
fits no phase keeps the terminal's own color.

**`console_palette`** (`'standard'`) picks the colors:

- `'standard'`: conventional hues. Green for done and red for failed, which
  are the pair red-green colorblindness cannot tell apart, so it is the
  wrong choice if that is you
- `'deuteranopia'` and `'protanopia'` (the same palette): blue, purple,
  bluish green and vermillion, never red against green. The phases were
  checked against a deuteranopia and protanopia simulation so no two read as
  one color, and failed and error lines are also reverse video, so they do
  not depend on hue at all
- `'monochrome'`: weight only (bold, dim, underline, reverse), for any
  terminal or any eyes

Set both to `trace` when something is going wrong and you want
everything:

```bash
python3 betatv.py --log-level trace --console-level warn
```

### Stats

One JSON-Lines row per processed file, carrying the run's identity as
well as its timing: backend, variant, picture sizes, batch size,
**execution providers**, all three cache keys, and per-stage counts.

`execution_providers` is there for a specific reason: if CUDA fails to
initialise, onnxruntime falls back to CPU with a warning buried in
stderr and the run simply becomes far slower with nothing to say why.
The provider list in the stats row makes that answerable after the fact.

A file that fails writes no stats row. It writes one line to
`betasuite_stats.failures.jsonl` beside `stats_path` instead (the file,
the error as the warning logged it, the backend and variant, the
video's size and rate), under the same `stats_enabled` switch.
`summarize_run.py` lists those failures after its numbers, each marked
with whether a later run rendered the file. They are kept out of the
stats file because five tools read every stats row as a finished
render, and a failure among them would skew all of them without a
sign. Before this a failed file left nothing outside `betasuite.log`,
and two render failures once read as files missing from the run.

A run that is SIGKILLed (the kernel's out-of-memory killer,
systemd-oomd), crashes inside a native library, or loses power cannot
log anything at all. While betatv runs, `betasuite_stats.running.json`
beside `stats_path` names the run (pid, boot id) and the file it is on;
every ending the run can still act on removes it. One found at the next
start means the last run died silently: betatv warns, naming the file
and pointing at `journalctl -k | grep -i oom`, and records that file in
the failures file, so `summarize_run.py` lists it. A marker from before
a reboot is always treated as dead; on Linux a live pid whose command
line is not betatv is treated as reused. On platforms that cannot check
a pid, the warning says so.

### ffmpeg's own output

Every ffmpeg the render starts (chunk encode, chunk concat, final mux)
has its stderr captured into the log file at debug, and a failure's
reason carries how ffmpeg ended and the line that names the encoder.
A signal is named rather than printed as a negative exit code:
`crashed (SIGSEGV)`, `was killed (SIGKILL)`. In the 4K out-of-memory render above, a chunk
encoder segfaulted when the GPU driver ran out of host memory, and
ffmpeg prints nothing when it segfaults, so the signal is the only
reason there is.
Before this, ffmpeg wrote to the terminal only, and an encoder that
quit mid-chunk was reported as `BrokenPipeError` with no reason: two
4K files in one run lost a chunk each that way. A successful
ffmpeg that still printed something at `-loglevel error` is a warning.
Only the first 10 and last 30 lines of each ffmpeg are kept.

### `debug_mode`

`0` turns debug mode off. `1` draws labeled diagnostic boxes in place of
censor effects, and `3` also saves debug output. The overlay considers
every detector class, including labels outside `items_to_censor`, using
its effective thresholds, geometry, padding and applicable tracking
settings. The labels and colors are diagnostic styles. Changing an
effective setting for a label shown only in debug mode can change the
diagnostic render key.

Older diagnostic renders are drawn again once. Matching raw detections
are reusable for an overlay-only change.

With bit 1 set, render ffmpeg also runs at its normal log level
instead of `-loglevel error`. That output goes to the log file at
debug when each ffmpeg exits, no longer live to the terminal; pass
`--console-level debug` to see it there.

---

## Hardware

Settings that describe the computer. Setup and `tune_machine.sh` write
them to the hardware section of `betaconfig_local.py`.

| Setting | Meaning |
|---|---|
| `gpu_enabled` | `1` runs detection on the GPU, `0` on the CPU. Setup sets it to match the install |
| `cuda_device_id` | Which GPU, counting from `0`, when there is more than one |
| `detection_prefetch_frames` | See [Detection sampling](#detection_prefetch_frames) |
| `structure_scan_workers` | Parallel workers for `betabench structure`; `0` is one per core, at most 4 |

None of them is in a cache key. They change how fast a run goes; GPU
and CPU inference can differ in the last digits of a score, and
detections cached on one are reused on the other.

---

## The resource governor

`governor` slows a run when the computer needs it and speeds it back up
when it does not. It changes when and how fast work happens, never what
is detected or rendered, so none of its settings is in a cache key.

| Setting | Default | Meaning |
|---|---|---|
| `governor.enabled` | `True` | `False` runs at full speed always, except the memory guard: under severe memory pressure one render worker still runs (see the override below) |
| `governor.memory_pressure_pct` | `10` | Linux's memory stall share (`/proc/pressure/memory`, `some avg10`) at which render workers are cut, one at a time. Free memory under `render_memory_reserve_mb` counts too, on every system |
| `governor.memory_severe_pct` | `40` | The stall share at which only one render worker runs (the memory guard). Free memory under half the reserve counts too |
| `governor.busy_cpu_pct` | `67` | Other programs' processor use, in percent of all cores, at which the run lowers its priority and paces detection. This engine and its ffmpeg children are never counted, nor, when the desktop app runs the engine, the app itself (its window and web view). High on purpose: a desktop at rest can show a fifth of the processor in use, and pacing costs time |
| `governor.user_idle_seconds` | `60` | Windows: key or mouse input more recent than this means someone is using the computer. Linux cannot see input under Wayland and uses `busy_cpu_pct` instead |
| `governor.battery_low_pct` | `20` | On battery: half the render workers; under this charge, one |
| `governor.detection_pace_max` | `0.10` | The most a file's detection may be slowed by yielding, as a share of its detection time |

What each signal does, cheapest first:

- **Other programs busy, or someone using the computer:** work started
  from then on runs at a lower priority, which only costs time when
  another program wants the processor, and detection yields briefly
  after each batch. Workers are not cut.
- **Memory pressure:** render workers drop by one every few seconds,
  down to one, and climb back the same way once it has passed.
- **Severe memory pressure:** one render worker (the memory guard).
- **On battery:** half the workers, a lower priority, and a longer
  detection yield. Under `battery_low_pct`, one worker.

A condition must last a moment before it acts (memory 2 s, a busy
computer 5 s) and be gone longer before it lets go, so the run does not
flap. Detection's yields are short: each is at most 50 ms, and all of
them together are capped at `detection_pace_max` of the file's detection
time. They are counted in the file's stats row.

Each stats row says what the governor did to that file:
`governor_throttled_seconds` (time under any throttle),
`governor_paced_seconds` (detection's yields), `governor_reasons` (the
codes that acted) and `governor_fewest_workers` (the lowest render
worker cap, or null when none applied). Speed evidence can leave
throttled runs out or account for them.

How it acts on a run: each render chunk starts on a fresh thread, and
the governor decides as it starts how many may run at once and at what
priority; a chunk already running is never stopped or slowed, and chunk
boundaries and encoder threads are the render's own, so the output is
the same whatever it decides. Linux lets a program lower a thread's
priority but never raise it back, so only these short-lived chunk
threads and the ffmpeg each starts are ever lowered. Detection runs on
the job's own thread, so there a lower priority becomes the short yields
above.

"Run at full speed anyway" (`governor.override`) undoes every throttle
except the memory guard, for this run or until the app closes. Running
out of memory gets a run stopped by the operating system, which costs
more than any slowdown, so the guard stays unless the override also says
`memory_guard: false` (in the app, "Also ignore low memory", with a
warning).

The defaults are starting points: the thresholds for memory were checked
on the hardware named in the milestone evidence, by a run under induced
memory pressure.

---

## Miscellaneous

`enable_betasuite_watermark` adds a small BetaSuite mark to rendered
output. It is in the censor key, since it changes every frame.

### `art_style`

How the desktop app draws the figures and part tiles on its what-to-hide
screen: `'flat'` (a flat 90s cartoon), `'angular'` (heavy, angular, hard
shadow planes), `'ink'` (an ink and wash comic) or `'cel'` (hand-painted
cel shading). The choices are the folders under `assets/art/`, so a style
added there is a choice with no code change. It is in no cache key: it
changes how previews look, never what a run writes. The command-line tools
ignore it.

### `app_icon`

The desktop app's icon on its window, taskbar entry and tray:
`'censored_play'` (a play mark with a censor bar, the default),
`'bars_shield'` (a shield crossed by two bars), `'focus_blur'` (a sharp dot
in a soft halo), `'pixel_play'` (a play mark made of mosaic cells) or
`'pixel_b'` (a B made of mosaic cells). The choices are the folders under
`assets/icons/`, so an icon added there is a choice with no code change;
`tools/art/make_icons.sh` redraws them. The app changes its icon as soon as
the setting is applied, with no restart. On a Wayland desktop the window
and taskbar icon come from the app's desktop entry instead, so there only
the tray icon follows the setting. It is in no cache key: it changes the
app's own icon, never what a run writes. The command-line tools ignore it.

### `tray_icon_shown`

`True` (the default) keeps an icon in the system tray while the desktop
app is open; clicking it brings the window back. `False` shows the tray
icon only while a job runs in the background with the window hidden. A
desktop with no tray (a Linux desktop without the AppIndicator library)
shows none either way. It is in no cache key. The command-line tools
ignore it.

### `check_updates_on_launch`

`False` (the default) leaves release checks to **Check for updates** in
About. `True` permits one public release-metadata request on a normal
launch of the installed app. Installer, runtime and model downloads
require separate actions. This setting is in no cache key.

---

## The settings registry

`betautils_settings.py` lists every setting above, one entry per key
path. A path segment in angle brackets stands for any key of that map:
`detector_backend.<backend>.item_overrides.<label>.min_prob` covers
every backend's per-label `min_prob`. Each entry records:

- **kind and limits**: the type, its range or choices, and whether
  `None` is allowed and what it means. Validation reads these, so a
  limit is stated once
- **scope**: where it may be set (everywhere, per backend, per label,
  per model variant, per structure profile, per person backend)
- **level**: `simple` settings are on the app's main screens, the rest
  behind "More options"
- **screen**: which screen shows it: `run`, `what_to_hide`, `models`,
  `library`, `reverse` or `resources`, or `other`, a tab of its own for
  detection and tracking tuning, logging and capture.
  `SCREEN_RULES` assigns screens by path pattern, first match winning,
  and every setting is on All Settings whatever its screen
- **requires**: the settings it needs before it has any effect, each with
  a test (`on`, `off`, `above_zero`): `preview_max_seconds` needs
  `preview_mode_enabled` on, and everything under `reverse` needs
  `reverse.enabled`. The app nests such a setting under its parent and
  greys it out while the parent is not as required. `REQUIRES_RULES`
  lists them, each citing the code that reads the setting
- **moves**: the cache keys it moves (detection, censor, encode), and
  the conditions under which it does, such as "only while reverse mode
  is on"
- **tip and help**: a message key in `i18n/en-US/settings.json` and an
  anchor in this file

The engine sends the registry to the app (`config.schema` in
`protocol/`), and the app's settings pages are built from it.

**Adding a setting.** Add it to `betaconfig.py`, its entry to
`betautils_settings.py`, its label and tip to
`i18n/en-US/settings.json`, and its text here. The tests then require:

- every setting `betaconfig.py` has matches exactly one entry
- every tip and anchor exists
- the cache keys it declares are exactly the ones it moves, checked by
  changing it
- a setting that moves no censor key leaves a test render unchanged

---

## Why the shipped values are what they are

This section is the evidence trail. Where the evidence no longer
describes the current configuration, it says so.

### `retinanet_v2`: `class_suppression['exposed_breast']`

- **`covered_breast` (`min_iou: 0.55`, `margin: 0.10`)**: median IoU
  0.62 among overlapping pairs, 47% clear 0.70.
- **`face_femme` / `face_masc` (`min_iou: 0.30` / `0.75`)**: ears, eyes
  and mouths getting detected as `exposed_breast`. 256 measured
  overlapping instances for `face_femme` (46% clear IoU 0.20, 37% clear
  0.30); `face_masc` has almost no data (3 instances). Tuned stricter
  than the raw data alone suggests: protecting real detections takes
  priority over catching every face false positive.
- **`exposed_belly` (`min_iou: 0.12`)**: 465 same-instant overlapping
  pairs, median IoU only 0.028. Co-occurrence is usually a small edge
  overlap, not two boxes on one spot. Breast is typically the *more*
  confident label when they overlap (score delta median −0.079), so this
  fires rarely by design. It can only catch a breast misfire when belly
  is also detected in the same instant, if belly never fires, this rule
  cannot help, and that is a `min_prob` problem, not a suppression one.
- **`exposed_buttocks` (`min_iou: 0.30`)**: 116 overlapping pairs,
  median IoU 0.175. Tighter than the belly case, consistent with "same
  spot, model confused between two round body-part shapes". Scores are
  roughly equal when they overlap (+0.022), so IoU is the primary gate.
- **`exposed_chest` (`min_iou: 0.85`)**: the male-breast-equivalent
  label, detected alongside `exposed_breast` on androgynous bodies. 137
  overlapping pairs, cleanly bimodal (28 near-zero vs 60 in the 0.9 to 1.0
  bin); `min_iou` sits at the start of the high cluster. `exposed_chest`
  is not censored, so firing this leaves the spot fully uncensored, an
  accepted trade
- **`covered_belly` has no rule**: only 2 to 4 same-instant pairs exist,
  median IoU ~0.022. Not enough signal
- **No `exposed_anus` entry**: it is not in `items_to_censor` and exists
  purely as a suppression signal for the vulva rules, so a rule here
  would be a no-op.

### `retinanet_v2`: `class_suppression['exposed_vulva']`

- **`exposed_anus` (`min_iou: 0.125`)**: median IoU only 0.06; a
  stricter threshold would catch too few real overlaps to matter.
- **`covered_vulva` (`min_iou: 0.35`)**: `covered_vulva` was getting
  censored too often (misread as exposed, not suppressed). Loosened
  deliberately past what the raw overlap data alone suggests.
- **`face_femme` / `face_masc` (`min_iou: 0.30`)**: the more common of
  the two face false positives: 909 same-instant pairs and a higher
  overlap rate than breast's. Tightened so a real vulva detection near a
  real face is very unlikely to be suppressed, at the cost of missing
  more of the actual face false positives.
- **`exposed_penis` (`min_iou: 0.70`)**: the "genuinely adjacent real
  objects" case, not same-spot misclassification. Measured IoU across
  400+ overlapping instances is not a single blob: a large low cluster
  (0.0 to 0.2, ~46%, two real adjacent things) and a smaller high cluster
  (0.8 to 1.0, ~20%, same spot, model confused), with a flatter middle.
  0.70 sits at the start of the high cluster, deliberately sacrificing
  the ambiguous middle in exchange for very rarely suppressing real
  penetrative content
- **`exposed_armpits` (`min_iou: 0.60`)**: n=15,533 same-instant
  overlapping pairs, median IoU 0.769, 71% clearing 0.20. A strong
  same-spot signal. Not censored, so firing leaves the spot uncensored,
  same accepted trade as `exposed_chest`. 0.60 sits solidly past the
  median, so it only fires on the closer-to-total-overlap half.

### `retinanet_v2`: `item_overrides`

**`exposed_vulva`: `track_max_gap: 3.6`, `interpolation_max_gap: 1.2`.**
3x the auto-derived baseline. `analyze_track_breaks.py` against real
cached footage showed this cuts track resets ~22% (659 → 513), with
contention barely moving (21% → 23%, already high on this label by
nature, vulva has no paired instance to confuse with, but the model
flickers between exposed and covered nearby).
`match_distance_multiplier` deliberately left at 1.0: only 8 of 659
resets were distance-blocked.

**`exposed_breast`: `track_max_gap: 4.5`, `interpolation_max_gap: 0.5`.**
Same 3x pattern off its own baseline, same gap-blocked-dominant
reset profile, `match_distance_multiplier` left at 1.0 for the same
reason.

`interpolation_max_gap` was raised in step with `track_max_gap` for both
labels, so the wider track-survival window actually gets synthetic
coverage instead of surviving as a longer blank gap.

**`min_prob: 0.21` for `exposed_vulva`** sits just above
`global_min_prob`, as permissive as it can usefully be set. Confirmed
working well for `retinanet_v2` specifically.

### Style weights and how often a style actually appears

**The shipped styles carry no stickers.** No sticker images ship, and
there is no licence to ship any, so a sticker entry would render as a
solid bar on a fresh install. Dropping them rescaled what was left in
proportion: `exposed_vulva` is blur only (the four blur entries, same
ratios), `exposed_breast` is blur 24.4, mosaic 30.5, hex 30.5, bar 14.6
(was 20, 25, 25, 12, sticker 18). The history below describes the mix
when stickers were in it. To use stickers, add your images and put the
whole `censor_style` list, sticker entries included, in
`betaconfig_local.py`: a list replaces the shipped one whole.

A style's share of resolves is its `weight` divided by the sum of every
weight in that label's `censor_style` list, so weights are relative
within a label, and adding entries to one group dilutes every other
group. `analyze_style_flicker.py` prints the resulting expected share
per label, which is the number to check a change against rather than
counting entries by eye.

**Stickers were halved.** They had drifted to 50% of
`exposed_vulva` resolves (three sticker entries at weight 1 against
three blur entries at weight 1) and 24% of `exposed_breast` resolves
(3.2 of 13.4 total). They are now 25% and 14%. The variety is
deliberately kept; the prevalence is not.

There is a performance argument in the same direction, which is why this
was a change worth making rather than purely a taste one. From
`betabench.py render` on real hardware, per box per rendered frame at
400px: bar 1.7-3.7ms, mosaic 2.6-3.4ms, gaussian blur 5.9-8.1ms, hex
6.9-15.1ms, **sticker 17.3-31.2ms**. Sticker is an order of magnitude
above the cheapest styles, so its weight is the single largest
style-side lever on render time, and render was 84% of that run's wall
clock.

> Read those render numbers with the spread in mind. Previously the
> bench took a single timed burst per style and reported 0.27ms and
> 1.12ms for two identical configurations in the same run. It now takes
> several trials, reports their median, and prints the spread; treat any
> difference smaller than the printed spread as noise.

**`exposed_breast` gained eight tight-crop variants.** Each of
the four non-bar, non-sticker groups, gaussian blur, box blur, mosaic
pixel, hex pixel, got two extra entries replicating that group's two
median-strength configurations (strength 30 and 40) at
`width_area_safety: -0.50`, `height_area_safety: -0.25`.

The weights were then rescaled so that **each group's share of total
resolves is unchanged**, because adding entries to one group otherwise
dilutes every other group:

| group | share before | share after |
|---|---|---|
| blur / gaussian | 7.20% | 7.20% |
| blur / box | 7.20% | 7.20% |
| pixel / mosaic | 29.66% | 29.66% |
| pixel / hex | 29.66% | 29.66% |
| bar | 12.71% | 12.71% |
| sticker | 13.56% | 13.56% |

The arithmetic: a group's existing weights are multiplied by
`old_sum / expanded_sum`, so gaussian's four entries at 0.10/0.25/0.25/
0.25 (sum 0.85) become six entries summing to the same 0.85. Every
group keeps its slice; the slice is just cut into more pieces.

**What this costs.** These variants deliberately cover less: half the
box width and a quarter of its height is removed. Within each group the
tight-crop pair now takes a third of that group's probability mass, so
the *average* censored area for `exposed_breast` drops even though the
group shares held constant. That is the intended trade, more variety
in how tightly the censor hugs the detection, but it is a coverage
reduction, and worth re-checking visually rather than assuming the
unchanged share table means nothing changed.

### `retinanet_v2`: styles

**`exposed_vulva`** uses blur and sticker at equal weight, with light
feathering: a wider feather ring would let real detail show at the edge,
and this content should err toward covering rather than softening.

**`exposed_breast`** uses a randomised mix across all four types, each
weighted so blur / pixel / bar / sticker land with roughly equal
probability. Blur and pixel variants are elliptical; bars stay
rectangular with `merge: 'none'`, so each breast gets its own bar while
`paired_style` still shares which style got picked. Every style group
carries at least three strength and three feather values, paired
low/mid/high rather than a full cross product. More feathering than
vulva, because the opaque and blocky styles need a soft edge to read as
intentional censoring rather than a hard cutout.

### Per-variant overrides

`item_overrides` now resolves through **three** tiers, most general to
most specific:

```python
betaconfig.item_overrides[label]                     # how censoring LOOKS
detector_backend[<backend>]['item_overrides'][label] # what this model wants
detector_backend[<backend>]['variants'][<variant>]['item_overrides'][label]
```

Each merges per key over the one above, so a variant names only what it
genuinely differs on and inherits the rest.

**Why the third tier exists.** Two variants of one backend are two sets
of weights that detect differently, so their tracking wants different
settings. The first real `auto_tune` run showed it directly: at
`match_distance_multiplier` 2.0, nudenet_v3's 640m avoided 39 track
resets *and* had 51 fewer risky assignments, better on both axes,
while 320n rejected every candidate. With only a backend tier that value
could not be written at all; the two had to share a compromise that
suited neither.

The tuner writes here automatically when the configurations disagree,
and to the backend tier when they agree. It will not split a setting
just because one variant found a winner and the other found nothing:
that is silence, not disagreement.

The variant is now part of the **censor key**, so two variants with
different tracking settings no longer share rendered output.

### A note on the first live tuning run

The first `auto_tune.py --apply` run produced values that should not be
trusted, and both causes are fixed. They are recorded here because the
symptoms are worth recognising if they ever recur.

**Coverage was measured through a lottery.** `censor_style` is a
weighted list drawn from at random per tracked instance, and each style
carries its own `width_area_safety` / `height_area_safety`, for
`exposed_breast` those span -0.60 to +0.50. `smooth_boxes` recomputes
box geometry from whichever style was drawn, and coverage is an area
measure, so the draw dominated the signal. Seeding the RNG made each
replay reproducible but did NOT make two replays comparable: the knobs
under test change how many draws happen and in what order, so one extra
draw early shifts every style after it. Coverage swung 5-20% in both
directions on changes that moved the rendered box count by a fraction of
a percent, and those were false REJECTIONS, real candidates thrown out
for the style lottery. The replay now holds style selection fixed, which
is ordinary experimental control: style is orthogonal to every knob the
tuner touches. With it held, a `track_max_gap` sweep that drops resets
5 → 2 shows 0.0000% coverage change, which is what a working measurement
looks like.

**The replay was not deterministic.** A label's `censor_style` is a
weighted list, drawn from at random per box, and each style carries its
own `width_area_safety` / `height_area_safety`, for `exposed_breast`
those span -0.60 to +0.50. `smooth_boxes` recomputes each box's geometry
from the style it drew, so replaying the same detections twice produced
boxes of substantially different areas. Coverage is an area measure, so
two replays of the *identical* configuration disagreed by 35-45% while
their rendered box counts differed by 0.2%, and the same baseline came
back as 285, 265 and 268 track resets in three consecutive stages. The
tell: a coverage column that moves violently in both directions while
the rendered count barely moves. Replays are now seeded
(`--replay-seed`), so style contributes identically to every candidate
and cancels out of the comparison.

**Two variants compounded each other's writes.** Every variant of a
backend reads the same `item_overrides` block, so `track_max_gap` is one
setting, not two. The 320n stage raised `exposed_vulva` from 21.6 to
64.8; the 640m stage then read 64.8 as *its* baseline and doubled it
again to 129.6, a value no measurement ever proposed. A shared key now
gets one decision, measured against every configuration it governs, and
a candidate has to be eligible under all of them. "Good for 320n,
harmful for 640m" is not a value you want written to a setting both
read.

`exposed_vulva`'s `track_max_gap` was reverted to 21.6 as a result.

### `nudenet_v3`: `track_max_gap`, doubled

**`exposed_vulva`: 10.8 → 21.6. `exposed_breast`: 13.5 → 27.0.**

`analyze_track_breaks.py` against the first full two-backend run swept
both labels over 2x / 3x / 5x of their existing baselines. The deciding
number is risky contention added per track reset avoided, and for
`exposed_breast` the marginal price gets worse with every step past 2x:

| multiplier | resets avoided | risky added | price |
|---|---|---|---|
| 2x | 91 | 192 | 2.1 each |
| 3x | 135 | 536 | 4.0 each |
| 5x | 152 | 819 | 5.4 each |

2x is the best-priced point and the rest is diminishing returns, so 2x
is what was applied. The same sweep on `match_distance_multiplier` cost
68 risky assignments per reset avoided at 3x, which is why that knob was
left at 1.0, the headline "fewer resets" was identical and the price
was seventeen times higher.

> Two caveats worth carrying. These baselines were themselves derived at
> picture size 1280 under the previous configuration, so doubling them
> compounds a number that has not been re-derived at 320. And for
> `exposed_vulva` the sweep showed essentially no contention at all (14
> events across 4919 decisions), which means the safety signal for that
> label has very little statistical power, "no measured downside" there
> is closer to "not enough events to measure" than to "safe". Both are
> reasons to re-run `auto_tune.py` once more footage exists rather than
> treating these as settled.

### `nudenet_v3`: fully data-derived at 640m

Every `margin` and `min_iou` in the shipped `nudenet_v3`
`class_suppression` block is now the value
`tools/bench/betabench.py suppression` proposed from the `640m` caches
(7 videos, 182,616 detections), used unmodified. Before this pass the
rules were **hand-set numbers that had never been derived from data**,
including the second pass described below, which changed two rules
from the suggestions and left five at their first-pass hand-picked
values. That is worth stating plainly, because the file's comment said
"re-derived" and only part of it was.

**`min_iou` was 5-30x tighter than the data supports.** This was the
systematic error. 640m's boxes are tight, so cross-label IoU medians sit
at 0.02-0.08, but the shipped gates were 0.05 and 0.30. A rule with
`min_iou: 0.30` against a median IoU of 0.018
(`exposed_breast<-exposed_buttocks`) essentially never fired. Several
"rules" in the config were decorative.

**The second pass's `covered_breast` change was wrong and is corrected
here.** It was set to `min_iou: 0.30` on the reasoning that "median IoU
0.815 means they are the same object". That 0.815 was the p75-weighted
figure; the p25 is 0.029 and the tool's suggestion is 0.029. Anchoring
on the wrong percentile made the rule fire far less than claimed, which
is consistent with covered breasts still being censored as exposed after
that change. It is now `margin: 0.113, min_iou: 0.029`.

**Pairs the tool flags "the suppressor rarely outscores this label" are
now absent rather than present with a hand-set margin.** A rule whose
suppressor wins 8-20% of the time needs a margin near zero to fire at
all, and a margin near zero is the loosest possible gate, the rule
either does nothing or fires indiscriminately. Removed on that basis:
`exposed_breast<-exposed_penis` (18%), `<-exposed_vulva` (20%),
`<-covered_belly` (8%), and `exposed_vulva<-exposed_anus` (17%).

**`exposed_vulva` gained three rules and deliberately refused three
more.** The label had two rules where the data supports eleven. Added:
`exposed_breast` (n=2388, suppressor wins 80%), `exposed_belly`
(n=1689, 72%), `covered_breast` (n=776, 65%), all cases where the
suppressing label is usually the more confident one.

Not added, and the reasoning matters more than the list:

- **`exposed_penis`**: the penetrative case. Removing this rule is what
  fixed penetrative content being missed; adding it back under a
  different margin would undo that.
- **`exposed_buttocks`**: n=7721 against 8541 total `exposed_vulva`
  detections. Nearly every vulva detection co-occurs with a buttocks box
  at the same instant, which is anatomy, not a competing claim about the
  same object. A rule on that pair puts ~90% of the label's detections
  behind a suppression gate, and the tool's suggestion cannot see the
  difference between "these two labels describe one object" and "these
  two things are adjacent in every frame".
- **`exposed_feet`**: same shape at smaller scale: same-frame, not
  same-object.

That distinction is the standing limit on this tool. It measures
same-instant overlap and score margin; it cannot tell a misclassification
from two body parts that are genuinely both present. Pairs whose overlap
is anatomical are excluded: the unsafe ones are built in
(`betautils_detector.UNSAFE_SUPPRESSION_PAIRS`) and a person's own go in
`class_suppression_refused`, so neither is silently re-added by the next
pass.

**`time_safety` was lowered** to 0.22 (`exposed_breast`, from 0.35) and
0.20 (`exposed_vulva`, from 0.27), for censoring that appears before or
persists after the exposure. See `default_time_safety` below for the
arithmetic, the short version is that at `video_censor_fps = 9` the
sampling interval is 111ms, and 0.22 still leaves a full interval of
overlap between consecutive boxes while halving the bleed past a true
edge.

**`track_max_gap` for `exposed_vulva` went 21.6 → 43.2**, which is
`auto_tune`'s accepted decision from its run on the 640m caches: 20 track resets
avoided across both nudenet configurations at ~0 risky assignments each.

`auto_tune` also proposed `min_track_hits: 3` for both labels again.
**Not applied.** It was lowered to 2 in the previous pass specifically to
fix missed detections on brief content, and the tool re-proposes 3 every
run because it scores only "boxes dropped from unconfirmed tracks
against coverage lost", it has no way to see that those dropped boxes
were the reported symptom. This is a case where the operator's
observation outranks the metric.

---

### `nudenet_v3`: the second pass (superseded above)

The shipped `nudenet_v3` values were re-derived in a second pass from the
`640m` caches: 7 videos, 182,616 detections, at the variant's native
640 with per-class NMS. They supersede the first pass described
further down, which was fitted at 1280 with class-agnostic NMS and is
kept here because its reasoning about the confounds still applies.

**`exposed_vulva <- exposed_penis` was removed entirely.** This was the
largest single efficacy bug in the shipped ruleset. The pair has 2,062
overlapping same-instant detections; 25% clear the old `margin: 0.10`
and 40% clear the old `min_iou: 0.10`, so the rule was suppressing
roughly 500 vulva detections. A penis box overlapping a vulva box **is**
the penetrative case, not a misdetection of one as the other, so the
rule was deleting exactly the content it should have been keeping. The
IoU histogram is unimodal and decaying (1242 pairs in [0.0-0.1), 488 in
[0.1-0.2), 245 in [0.2-0.3)), with no bimodal "same spot" cluster to
separate a genuine confusion case from the real one, which is why the
rule was removed rather than retuned.

**`exposed_breast <- covered_breast` was tightened to
`margin: 0.05, min_iou: 0.30`** (from `0.10 / 0.05`). This targets
covered breasts being reported as exposed. At 640m the pair has 3,278
overlapping detections with median IoU 0.815, the two labels really are
describing the same object, so the geometry gate can afford to be much
stricter than 0.05 without losing the cases that matter. Dropping the
margin from 0.10 to 0.05 takes the rule from firing on 21% of
overlapping pairs to 30%.

**`exposed_breast <- face_masc` was considered and deliberately not
added,** for male chests being reported as `exposed_breast`. The data
does not support it: only 30 overlapping pairs exist at 640m, and the
median score delta is **−0.070**: `face_masc` scores *below* the
`exposed_breast` box it overlaps, so a margin-based rule loses by
default and only 3 of 30 pairs clear a 0.20 margin. A face box near a
chest box is also a weak signal on its own, and actively wrong in a
two-person scene. NudeNet has no male-chest class that competes properly
(`exposed_chest` exists but is rare and weak: n=515, median score 0.427),
so this is a model limitation rather than a tuning one. Left alone by
explicit decision rather than oversight.

**`min_track_hits` was lowered from 3 to 2** for both labels. At
`video_censor_fps = 9`, requiring three real detections means roughly a
third of a second of continuous detection before anything renders at
all, a plausible cause of "obvious content gets nothing", independent
of any threshold. See `default_min_track_hits` above for the trade.

**`min_prob` was lowered** to 0.28 (`exposed_breast`) and 0.26
(`exposed_vulva`), alongside `global_min_prob` 0.20 → 0.12. Note which
of these was actually binding: at 640m, `exposed_breast`'s score
distribution has p1 = 0.228 and p25 = 0.690, so the old `min_prob` of
0.37 sat near the 1st percentile and was rejecting almost nothing. The
floor was the real gate. `betabench hysteresis` independently suggested
*raising* these to 0.69 and 0.393 (the p25 values); that recommendation
is about precision, and was not followed because the reported symptom
was missed detections, not false ones. If false positives become the
complaint, that suggestion is where to start.

---

The original first-pass findings, and why they were not simply trusted:

- Cross-label IoU distributions sat far below `retinanet_v2`'s for the
  same label pairs on the same footage, `exposed_breast<-covered_breast`
  median IoU 0.036 versus 0.475.
- `nudenet_v3`'s boxes ran structurally smaller and tighter across
  nearly every label (median `exposed_breast` box area 5994 versus 7052
  on the same footage).
- Track resets were far less frequent at the same thresholds
  (`exposed_vulva` baseline contention: 54 events versus 4403 on the
  same footage).

**All three are also what the two upstream confounds would produce
independently:**

1. A 320-trained export fed a 1280x1280 blob has a receptive field four
   times too small relative to object scale. It finds sub-features
   rather than whole objects, which produces exactly "smaller, tighter
   boxes" and therefore exactly "lower cross-label IoU".
2. Class-agnostic NMS at 0.45 deletes the high-IoU cross-label pairs
   *before* anything can measure them, which biases the measured
   distribution toward its low tail.

That does not mean the original conclusions were wrong. It means they
are not yet separable from the confounds, and the thresholds fitted to
them may be describing a misconfiguration rather than the model.

The cheap discriminating experiment:

```bash
# one preview pass at the native size, then look at the distributions
python3 betatv.py --backend nudenet_v3 --variant 320n --preview on
python3 tools/bench/betabench.py suppression --backend nudenet_v3
```

That experiment has since been run: the values at the top of this
section are its result. The confound analysis above is why they were
re-derived from scratch at the native size rather than adjusted from the
1280 numbers.

The `margin` policy from that pass still stands on its own, because it
is a judgment about how suppression should behave rather than a fitted
number: five `exposed_breast` rules whose data-derived margin was 0.00
were raised by hand to 0.10, on the grounds that a suppressing label
should have to be *measurably* more confident, not merely tie, before
overriding a real detection. `exposed_vulva<-exposed_anus` stays at its
derived 0.05 as a reviewed exception.

---

### Run-level speedups measured and dropped

Two ways to shorten a run's wall clock were built, measured on a
16-thread laptop (Ryzen 9 5900HS, 15 GiB, RTX 3070 Laptop) and removed.
Recorded so they are not tried again without a reason this does not
cover. Each bench ran `betatv.py` from scratch in sandboxes on the same
four 1080p files (17.7 minutes of source), with outputs compared box for
box.

**Detecting the next file while this one renders.** A worker thread
hashed, scanned, detected and tracked file N+1 while file N rendered.
The idea: detection is about half the run and leans on the GPU, render
the other half on the CPU and the hardware encoder, so the two should
fill each other's idle time, up to about 47% saved. Measured: 4.0% to
5.4% faster over three samples, the same boxes every time. Run side by
side, detection took 76% longer per file and render 28% longer: both
stages are short of CPU on this machine, not of GPU. Detection decodes
every frame in software, runs the shot-cut scan on four more decoders
and the person pass; render runs 8 workers with 2 decoder and 2 encoder
threads each, on 16 hardware threads. Fewer render workers did not
help (6: 4.7% faster; 4: 3.0% slower). Under overlap the memory cap
also dropped render from 8 workers to 7 at 1080p, and at 4K, where 8
workers have already run out of memory on 15 GiB, it would add the
detection pass's memory on top. A 4 to 5% gain did not pay for a split
of the per-file pipeline, a second thread and that memory risk.

**Decoding the model's frames on the GPU (NVDEC).** ffmpeg decoded every
frame with `-hwaccel cuda`, copied it down as NV12 and converted only
the sampled ones to BGR, to take the software decode off the CPU.
Measured: 40% slower than the first baseline, and still slower than a
baseline run at the end of the bench, after the machine itself had
slowed by 30% (12m07s against 11m16s; detection 6m54s against 6m10s).
Copying every frame down from the GPU and through a pipe costs more than
the CPU decoder's own skipping of unsampled frames (`grab()` without
the colour conversion). It also converted colour with another routine,
moving rendered boxes by 0.5%. A version that scales on the GPU before
the copy would move far fewer bytes, but would change every pixel the
model sees and every detection key with it.

What the benches showed beyond the two options: on this class of
machine the CPU is the limit in both stages, and the laptop drifted by
30% over an hour of back-to-back runs (the same configuration, first
and last), mostly in detection. A comparison of run-level options needs
its variants interleaved and repeated, not run once each in sequence.

## Re-deriving values from your own footage

`tools/bench/betabench.py` is the one harness. Every subcommand reports
numbers from your hardware and your footage, and proposes the setting it
implies.

```bash
python3 tools/bench/betabench.py all          # everything, in order
python3 tools/bench/betabench.py --help       # what each one answers
```

| Command | Answers | Informs |
|---|---|---|
| `decode` | is sequential decoding really faster here? | confirms the sampling design on your box |
| `detect` | what does one sampled frame cost, per stage? | `picture_sizes`, `model_variant`, `nn_batch_size` |
| `render` | what does one censored box cost per frame? | `censor_style` weights, `blur_fast_approximation` |
| `geometry` | what box shapes does each label produce? | the geometry sanity filter |
| `suppression` | what do cross-label overlaps look like? | `class_suppression` |
| `dedup` | how much do sizes overlap? | `cross_size_dedup['iou_threshold']` |
| `hysteresis` | what does each label's score distribution look like? | `min_prob`, `min_prob_continue` |
| `structure` | per video: how fast does it cut, how many subjects, where in frame? | whether footage needs per-profile settings |

`structure`, `geometry`, `suppression`, `dedup` and `hysteresis` read
the detection caches a real run already produced, fast, and they
describe exactly what that run saw. Run `betatv.py` first if the cache
is empty; a `--preview` pass is enough to start.

### Reading `structure`, and what profiles would need

Every other subcommand pools all footage into one distribution. That is
right for "what does this model do" and wrong for "does this file need
different settings from that one": a quick-cut compilation and a long
single-scene clip average into a description of neither.

`structure` reports per video instead, and what it reports is
deliberately **structural rather than content-based**:

| Column | What it separates |
|---|---|
| `cuts/min`, `med shot` | compilation vs. single scene |
| `simul`, `p90` | one subject vs. several on screen at once |
| `L-half` | where the action sits; 0.50 with high `simul` is split-screen |

On synthetic footage those three shapes separate cleanly, a compilation
at 213 cuts/min with 0.28s shots, a single-scene file at 5.4 cuts/min
with 10s shots and `L-half` 1.00, a split-screen at `simul` 2.0 and
`L-half` exactly 0.50.

**Why structural and not "solo / couple / breast-focused".** Those are
content categories, and nothing in a detection cache can recover them. A
box does not say whose body it is on. What a cache *can* say is how
often the scene cuts, how many boxes are live at once, and where they
sit, and those are exactly the properties that want different settings:

- fast cuts want a **smaller `time_safety`** (less bleed across a cut)
  and a **smaller `track_max_gap`** (a track should not survive a scene
  change), and possibly a **higher `video_censor_fps`**
- several simultaneous subjects want a **tighter `match_distance`**, because
  that is precisely when a loose one merges two people into one track
- split-screen wants both, plus it makes `paired_style` sharing across
  the screen divide actively wrong

So content names can exist as *aliases* over structural profiles, but
the classifier has to run on structure.

**What this does not yet do.** `structure` is a read-only report. There
is no profile mechanism in the config, nothing selects a profile, and
nothing applies one. Building that means three separate pieces, and they
are worth keeping separate because each can be wrong on its own:

1. **Profile definitions**: named override blocks in `betaconfig.py`,
   resolved as a tier between a backend's `item_overrides` and the
   per-label values.
2. **A classifier**: the thresholds that turn `structure`'s numbers
   into a profile name. These have to be derived from footage that
   actually spans the range; on a set that all cuts at similar rates,
   any threshold is arbitrary.
3. **Selection**: how a run picks one. Two options with different
   risks: chosen per file at run time from a cheap pre-scan (shot-cut
   detection already runs, so the cut rate is nearly free), or set by
   hand per run. Automatic selection is the more useful and the more
   dangerous: a misclassified file gets settings tuned for footage it is
   not, silently, and the failure looks like a tuning regression rather
   than a misrouted profile.

The honest prerequisite for any of it is footage that spans the range.
`structure` prints the cut-rate spread across the files it found and
says so directly: below about 3x, one set of timing values suits
everything present, and a profile split would be answering a question
the footage is not asking.

Everything goes to `../output/benchmarks/<timestamp>/`, with a log at
`--log-level` (default `debug`) and a terminal view at
`--console-level` (default `info`), plus machine-readable
`results.json`.

**The order that works.** Detect first, look at the distributions, change
one thing, re-run the same preview slice, compare. Changing several
settings between comparisons means you learn nothing from the
difference.
