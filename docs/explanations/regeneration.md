[Desktop docs](../README.md) › [Explanations](../README.md#explanations)

# What does BetaSuite regenerate?

If you change a blur to pixelation and run the same video again, BetaSuite
can use the saved detections to make a separate result with the new look.
If you run it again with the same effective settings and a usable result
already exists, BetaSuite can reuse that result.

## From detections to a result

![Pipeline from top to bottom. The model detects parts on sampled frames. BetaSuite prepares and suppresses boxes, tracks the surviving regions over time for videos, then draws the looks and writes the result.](../images/pipeline.svg)

The model returns labeled boxes with confidence scores on sampled video frames.
When relevant rules are active, BetaSuite merges duplicates across input sizes,
can relabel a box using related evidence, checks its geometry, and applies
[suppression](../glossary.md#suppression) before tracking. It then matches boxes
across time, smooths their movement, and can fill short gaps. The renderer draws
the looks on the output frames and encodes video, with audio carried into the
result when present. A photo goes through still-image filtering and rendering
without a track or timeline.

## What BetaSuite keeps

| What | Where to find it | How it is used |
| --- | --- | --- |
| Source media | The original location under **Where it is** in the item's Library details | Adding a file or watching a folder records its location. Processing reads the original and leaves it in place by default. [Move finished sources](../settings/move_completed_sources.md) can move a video into `source/completed` under the input folder after a successful full run |
| Cached detections and preparation | **Storage** lists detections, shot cuts, and other cache categories. The cache folder holds video detections in `vid_hashes`, photo detections in `pic_hashes`, and shot scans in `shot_cuts` | Saved boxes and shot scans let BetaSuite skip compatible work on later runs. Thumbnails and playback transcodes are also cached and can be made again when needed |
| Unfinished renders | **Unfinished renders** in **Storage**. The chunks are stored beside the intended video in `censored_vids` | A resumed or repeated job can pick up with compatible completed chunks. Clearing unfinished renders makes the job redraw and encode the removed chunks when it needs them |
| Completed results | **Results** in the item's Library details. Finished videos are in `censored_vids` and photos in `censored_pics` under the output folder | Open a copy in **Player** or choose **Save as...** to copy it elsewhere. Different settings can produce separate results for the same source |

With default paths, the input and output folder is
`%LOCALAPPDATA%\BetaSuite\library` on Windows and `~/.local/share/betasuite/library`
on Linux. The default cache is `%LOCALAPPDATA%\BetaSuite\cache` on Windows and
`~/.cache/betasuite` on Linux. See [Storage](../troubleshooting.md#the-disk-is-full-or-i-want-to-remove-local-traces)
for cleanup and cache folder changes, or use the [command-line path lookup](../command-line.md)
in a source install to see the effective folders.

## When a run reuses work

[Applying settings](../guides/change-result.md#apply-settings-during-a-job)
saves your choices. To make or reuse a result with those choices, select the
source in **Library** and choose **Censor**. If you delete a result, you can
make it again while the source is available. Compatible cached detections
and unfinished work can still be reused. Clearing the cache leaves completed
results available for playback and reuse.

![Decision flow. A usable matching result is reused. If a new result is needed, BetaSuite finds parts again when matching detections are missing, redraws the looks if the censor rules changed, or uses the same rules to draw and encode new video chunks if only encoding changed.](../images/regeneration.svg)

## When BetaSuite detects again

Changing the [model](../guides/looks.md#change-models), its input size, or the
video [sampling rate](../settings/video_censor_fps.md) changes which detections
are needed. Editing the source changes its content identity. When a new result
needs detections that are missing, including after you clear detections in
**Storage**, BetaSuite runs the model for the missing work.

## When BetaSuite redraws or re-encodes

Changing a [per-part look](../settings/item_overrides.by-label.censor_style.md)
such as pixelation strength, a per-part confidence cutoff, or a tracking rule
can reuse matching raw detections and redraw the affected output. Changing a
video's [encoding preset](../settings/encode_preset.md) keeps the same censor
rules and can reuse detections. BetaSuite draws and encodes new chunks when it
needs them because the chunks carry the encode settings. Photos have a
detection and censor key and skip the video encode stage.

Changing the [art style](../settings/art_style.md) only changes the drawings in
the app. A video type can affect both the censor rules and the sampling rate.
The app shows the expected cost before applying each change.
