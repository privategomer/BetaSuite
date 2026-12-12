[Desktop docs](../README.md) › [Explanations](../README.md#explanations)

# What does BetaSuite regenerate?

When you process a file, BetaSuite looks for a usable result that matches
its source and effective settings. A match can be reused. Otherwise, the
app reuses compatible intermediate work before making a new result.
[Applying settings](../guides/change-result.md#apply-settings-during-a-job)
saves your choices. Processing the source is what makes a new copy.

![Decision flow. A usable matching result is reused. If a new result is needed, BetaSuite finds parts again when matching detections are missing, redraws the looks if the censor rules changed, or uses the same rules to draw and encode new video chunks if only encoding changed.](../images/regeneration.svg)

## When BetaSuite detects again

Changing the [model](../guides/looks.md#change-models) or its input size, changing
the [sampling rate](../settings/video_censor_fps.md) for a video, or clearing the
[detection cache](../glossary.md#cache) can require new detections. BetaSuite
reruns the model for the detection data it needs and then makes the new result.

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
