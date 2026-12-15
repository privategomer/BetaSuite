[Desktop docs](../README.md) › [Explanations](../README.md#explanations)

# What does BetaSuite regenerate?

If you change a blur to pixelation and run the same video again, BetaSuite
can use the saved detections to make a separate result with the new look.
If you run it again with the same effective settings and a usable result
already exists, BetaSuite can reuse that result.

## From detections to a result

![Pipeline from top to bottom. The model detects parts on sampled frames. BetaSuite prepares and suppresses boxes, tracks the surviving regions over time for videos, then draws the looks and writes the result.](../images/pipeline.svg)

The model returns labeled boxes with confidence scores. Both detector
backends keep raw scores strictly above the same
[detection floor](../settings/global_min_prob.md), shipped at 0.12. Per-label
thresholds govern later decisions. With equivalent detections and settings,
photos and videos share deduplication across input sizes, promotion, geometry
checks, [suppression](../glossary.md#suppression), and reverse-mode decisions.
Videos match boxes across time, smooth their movement, and can fill short
gaps before drawing the looks and encoding the result with its audio.

## What BetaSuite keeps

| What | Where to find it | How it is used |
| --- | --- | --- |
| Source media | **Original locations** in the item's Library details | Adding a file or watching a folder records its location. Processing reads the original and leaves it in place by default. [Move finished sources](../settings/move_completed_sources.md) can move a video into `source/completed` under the input folder after a successful full run |
| Cached detections and preparation | **Storage** lists detections, shot cuts, and other cache categories. The cache folder holds video detections in `vid_hashes`, photo detections in `pic_hashes`, and shot scans in `shot_cuts` | Saved boxes and shot scans let BetaSuite skip compatible work on later runs. Thumbnails and playback transcodes are also cached and can be made again when needed |
| Unfinished renders | **Unfinished renders** in **Storage**. The chunks are stored beside the intended video in `censored_vids` | A resumed or repeated job can pick up with compatible completed chunks. Clearing unfinished renders makes the job redraw and encode the removed chunks when it needs them |
| Completed results | **Result locations** in the item's Library details. Finished videos are in `censored_vids` and photos in `censored_pics` under the output folder | Choose **Play** or **View censored** to open the selected result. Use **Show result in folder** to find the file or **Save a copy** to copy it elsewhere |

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
**Storage**, BetaSuite runs the model for the missing work. Changing the
global floor or NudeNet's detection overlap threshold also needs matching
raw detections.

## When BetaSuite redraws or re-encodes

Changing a [per-part look](../settings/item_overrides.by-label.censor_style.md)
such as pixelation strength, a per-part confidence cutoff, or a tracking rule
can reuse matching raw detections and redraw the affected output. A sticker
look can need a new render when the images in use, their contents or their
order change. Changing a
video's [encoding preset](../settings/encode_preset.md) keeps the same censor
rules and can reuse detections. BetaSuite draws and encodes new chunks when it
needs them because the chunks carry the encode settings. Photos have a
detection and censor key and skip the video encode stage.

Changing the [art style](../settings/art_style.md) only changes the drawings in
the app. A video type can affect both the censor rules and the sampling rate.
The app shows the expected cost before applying each change.

## What the updated caches rebuild

Existing files and Library history stay available. The next run that needs
work under the current settings can rebuild these caches and outputs.

| Work | What refreshes |
| --- | --- |
| Raw part detection | NudeNet 320n and 640m and the RetinaNet backend each need fresh detections and new renders once. The detection key uses the exact floor and, for NudeNet, exact NMS overlap |
| Person outlines | When reverse mode uses person windows, affected runs compute masks again once and redraw the result. Both person segmenters identify their exact mask confidence, and YOLO11-seg also uses its exact overlap setting |
| Shot cuts | The next time a scan is needed, earlier rounded cache files are left on disk and BetaSuite scans again. Shot scans use the exact scan settings and range. Raw detections have their own cache and can be reused when the effective detection inputs still match |
| Diagnostic overlays | Older diagnostic renders are redrawn with effective per-label settings. An overlay change alone can reuse matching raw detections |
