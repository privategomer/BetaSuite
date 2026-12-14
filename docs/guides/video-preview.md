[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Preview a video before censoring the full file

1. Apply your settings, then check one source video in **Library**. Choose
   **Preview 20 s** and follow its **Preview** job in **Queue**
2. Turn on **Previews** in **Library**, choose **View previews**, and select a
   preview to play. The most recent preview appears first. You can also use
   **Play preview** in the finished jobs list. In **Player**, pause and move the position slider through
   the moment you want to check. The slider starts at the beginning of the
   preview. A moment at 48 s in the source is about 3 s into a slice that
   starts at 45 s
3. Check that the look stays over the intended part during movement, on
   both sides of cuts, and at the edges of the mask. Use the same preview
   start when comparing settings. After the slice looks right, select the
   source again and choose **Censor**. In its Library details, open the
   completed copy under **Results** and check the rest of the video too

The clip uses the detector on actual frames. The figure in **What to hide**
uses drawn boxes to show the look. A clip can show a missed detection,
a broken track, or coverage that shifts as the subject moves.

## Preview a specific moment

In **All settings**, search for [Preview start](../settings/preview_start_seconds.md)
(`preview_start_seconds`) and enter the starting time in seconds. For a
miss at 48 s in a two-minute video, try 45 s to see what led up to it.
Apply the change before submitting the preview.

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

A new start can require fresh detections and rendering for the new slice.
With the start fixed, a look or tracking change can reuse compatible
detections and redraw the preview. [Preview encode speed](../settings/preview_encode_preset.md)
controls the preview encoder preset. Changing it can require a new encode.
The full run uses its own output and may need detections beyond the preview.
See [what BetaSuite regenerates](../explanations/regeneration.md).
