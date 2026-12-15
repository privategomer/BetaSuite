[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Preview a video before censoring the full file

1. Apply your settings, then check one source video in **Library**. Choose
   **Preview 20 s** and follow its **Preview** job in **Queue**. If you check
   several files, the preview estimate and job include only available
   videos. Photos and other unsubmitted items stay selected
2. Turn on **Previews** in **Library**, choose **View previews**, and select a
   preview to play. The most recent preview appears first. You can also use
   **Play preview** in the finished jobs list. In **Player**, pause and move
   the position slider through the moment you want to check. It starts at
   zero for the preview. A moment at 48 s in the source is about 3 s into
   a slice that starts at 45 s
3. Check that the look stays over the intended part during movement, on
   both sides of cuts, and at the edges of the mask. Use the same preview
   start when comparing settings. After the slice looks right, select the
   source again and choose **Censor**. In its Library details, open the
   completed copy under **Result locations** and check the rest of the video
   too. Use **Back to Library** to return to the drawer or Queue opener

Select a feedback mark to jump to that moment. The preview lists marks for
the same source and matching processing settings within its playable slice.
Marks outside the slice stay saved.

With the same settings and detections, a preview and full run use the same
per-frame processing rules. The slice limits which frames and timeline
context the preview can use. It can show a missed detection, a broken track,
or shifting coverage. The figure in **What to hide** uses drawn boxes to
show the look.

The estimate uses the sampling rate and compatible saved work for a known
video type. If the type still needs to be measured, the estimate budgets
for the highest possible sampling rate and waits to confirm detection reuse.

## Preview a specific moment

In **All settings**, search for [Preview start](../settings/preview_start_seconds.md)
(`preview_start_seconds`) and enter the starting time in seconds. For a
miss at 48 s in a two-minute video, try 45 s to see what led up to it.
Apply the change before submitting the preview. Fractional starts such as
30.04 s stay distinct from 30.0 s when both windows fit. The frames in the
result still follow the source frame rate.

- With no explicit start, previews begin at 0 unless
  [Random preview slice](../settings/preview_random_slice.md)
  (`preview_random_slice`) is on. Reset **Preview start** to use random slices
- A short video can fit entirely in the preview. On a longer video, a start
  near the end moves earlier to fit the slice. A start at or beyond the end
  makes that job process the whole video in preview mode
- **Preview 20 s** sets preview mode and the 20-second length for that job.
  **Censor** sets full mode. The saved [Preview only](../settings/preview_mode_enabled.md)
  and [Preview length](../settings/preview_max_seconds.md) values apply to
  runs that use the saved settings, such as a source-install CLI run without
  overrides for those values

## What regenerates

BetaSuite matches the exact resolved start and length when looking for saved
preview work. A different start or length can require new detections,
person masks, shot scans and rendering. Two requests with the same start
that both cover the remaining video can share that window. A look or
tracking change can redraw a preview using compatible detections.

A previous preview remains available for playback while its file is present.
Older filenames can contain rounded starts and lengths. The filename alone
can only report the values it stored. [Preview encode speed](../settings/preview_encode_preset.md)
changes the encoder preset for previews. A full run uses its own result
and may need detections beyond the preview. See
[what BetaSuite regenerates](../explanations/regeneration.md).
