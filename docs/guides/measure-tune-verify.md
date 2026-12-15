[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Measure, tune, and verify in the desktop app

Use **Performance** to find where video processing takes time, try settings
measured on your computer, and check the result. Complete the
[desktop quick start](../quick-start.md) first.

## Measure a baseline

1. Pick a short video typical of the work you want to speed up. Check its
   [video type](video-types.md) in **Library** and keep the choices in
   **Models** and **What to hide** the same across both runs. In **All settings**,
   check that [Move finished sources](../settings/move_completed_sources.md)
   is off so you can run the same source twice. For a fresh-processing
   comparison, set up an empty cache and start without a saved result or
   unfinished chunks, as described under [Verify](#verify-on-a-second-run)
2. When **Queue** is idle, select just that video and choose **Censor**.
   Time from **Censor** to **Done** and note the settings and conditions,
   including whether the computer is on battery. Under **Result locations**,
   play the output and use **Save a copy** to keep it for comparison
3. While the job runs, check **Performance** for **Speed now**, the worker
   count, and any slowdown reason. **What past runs measured** summarizes
   comparable runs by video size. **Detection** and **Whole run** show speed
   relative to playback, and **Rendering** shows frames per second. The
   summary leaves out previews and substantially slowed runs and may show
   **not known** when a speed could not be measured. Use your timed run for
   the before-and-after comparison

## Tune and review the proposal

1. Let the queue finish and close other heavy programs. In **Performance**,
   find **Optimize for this computer** and choose **Optimize**. The app
   chooses a source video with the most pixels per frame from its configured
   input folders. If it cannot find a test video, put a copy in `uncensored_vids`
   under the [input folder](../explanations/regeneration.md#what-betasuite-keeps).
   If it reports that the computer is busy, wait for it to
   settle. **Measure anyway** proceeds under that load
2. Read the plan and its reasons. Steady past runs can narrow the detection,
   read-ahead, or render tests to values near the current ones. Repeated memory
   limits can widen the render test. An encoder measured before with the same
   settings can be skipped. **Measure everything (slower)** retests all stages
   used by normal processing. **Scan** is for the benchmark tool and stays skipped
3. At the end, compare **Now** and **Faster** for each **Setting**. The
   proposal reflects tests on sample frames or clips from this computer.
   For example, the detection batch test compares counts for each detected
   label on the same frames before offering a new batch size. The encoder test
   checks quality against the current encoder. A faster stage can still leave
   whole-run time about the same
4. Read **Applying this** for the next run's cost, such as detecting again,
   redrawing, encoding again, or reusing existing work. Choose **Apply** to
   save the whole validated proposal in `betaconfig_local.py`, the same local
   settings file BetaSuite reads on later runs. Check individual setting names
   under **All settings** if you want to change just one. See
   [which setting wins](../explanations/precedence.md) and
   [what regenerates](../explanations/regeneration.md)

**Stop** ends an active measurement without offering or saving a proposal.
You can also leave a finished proposal unapplied. A completed test can offer
no change when gains are within normal variation or no candidate passes its
checks. A skipped stage supplies no new evidence. If a stage errors, other
stages can still complete. Check the files below if the app reports an error,
shows an empty proposal, or leaves out a setting you expected.

## Verify on a second run

In **All settings**, find each changed setting and read its saved value,
source, and whether it is in effect. For a key specific to a detector, search
by the field name, such as `nn_batch_size`, and use **For** to select the
detector. Use the same source, model, video type, look, and run options.
Keep power and background load comparable. In
**Library**, select the source and choose **Censor** again. Time it the same
way, then open the new copy under **Result locations** and compare the same
moments with the baseline, including coverage, visible quality, and audio
if present.

If the second run uses a saved result, detections, or unfinished render chunks
that the first run had to make, record the reuse and compare elapsed times only
for runs that did equivalent work. To compare fresh processing, give each run
an empty cache folder through **Storage** › **Cache folder** › **Use this folder**,
then quit and reopen BetaSuite after each switch. Use a test source with no
saved result or unfinished chunks at the start of each run. If needed, keep
the baseline copy and move its generated result out of the output folder with
your file manager before repeating. Restore your previous cache folder when
finished, or choose **Back to the system's folder** if you started with the
default. If the proposal is slower or the result suffers, restore the previous
values in **All settings**. **Reset** removes a saved override and uses the
shipped value.

## Find logs, results, and settings

In the file manager, open the BetaSuite state folder. By default it is
`%LOCALAPPDATA%\BetaSuite\state` on Windows and `~/.local/state/betasuite` on
Linux. Open `benchmarks` and then the latest `optimize-` folder. It holds
`tune_machine.log`, `results.json` (stage timings and any stage `error`), and,
on completion, `proposal.json` (values and reasons) and `proposal.args`
(the same values as assignments). A stopped run can leave a log and partial
results there. Regular runs have logs under `logs` and timing records under
`stats` in the state folder. [Storage](../troubleshooting.md#the-disk-is-full-or-i-want-to-remove-local-traces)
and [Results](../explanations/regeneration.md#what-betasuite-keeps) describe the
cache and finished media locations.

Optimization reads the source and writes benchmark evidence and temporary
work. A finished optimization also records evidence for future plans in
`stats/perf.sqlite`. The source and existing results are left in place. **Apply**
writes the local settings file in `%LOCALAPPDATA%\BetaSuite\config` on Windows
or `~/.config/betasuite` on Linux and records that the proposal was applied.
The next **Censor** job uses the saved settings where they are in effect.
