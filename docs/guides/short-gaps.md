[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Fill short gaps in video coverage

Use **Fill short gaps** when a mask disappears briefly and returns over the
same part in the same shot. Start with a [video preview](video-preview.md#preview-a-specific-moment)
that includes the last good mask, the gap, and the first good mask after it.

1. In **All settings**, search for **Fill short gaps**. Use the row's **For**
   selector to choose the part and [identify the active detector choice](#identify-the-active-detector-choice).
   Check the [setting source and precedence](../explanations/precedence.md#where-to-see-the-effective-setting)
   if a model variant or video type supplies its own override. The normal
   detector row is [`detector_backend.<backend>.item_overrides.<label>.interpolation_enabled`](../settings/detector_backend.by-backend.item_overrides.by-label.interpolation_enabled.md)
2. Turn it on and apply it. Preview the same slice. Look for the mask to
   move between the two good positions and check that it follows the part
   through the gap
3. If a short gap remains, check [Longest gap filled](../settings/detector_backend.by-backend.item_overrides.by-label.interpolation_max_gap.md)
   (`interpolation_max_gap`). It measures seconds between the detections
   on either side. Review [Track memory](../settings/detector_backend.by-backend.item_overrides.by-label.track_max_gap.md)
   (`track_max_gap`) and [Match distance](../settings/detector_backend.by-backend.item_overrides.by-label.match_distance_multiplier.md)
   if they are starting a new track. Adjust only one control at a time and
   check for masks joining unrelated parts
4. Review the same section and any nearby shot cuts. Once the preview is
   correct, choose **Censor** and check the full result

## Identify the active detector choice

The **For** menu can list the same part more than once because each
detector has its own entry. Select a matching name and read the status
below the menu. If it says **Not used: this is for a detector that is not
selected.**, try the other entry with that name. **In effect for …**
identifies the value in use. If the row says **Not set here** or points to
another override, compare the displayed source with the detector in use.
Check the active video type as well when a per-type rule applies.

## What counts as a gap

A fill needs two accepted detections that join the same track. The time
between them must exceed one and a half sample intervals and fit within
**Longest gap filled**. A detected shot cut ends the track. Missing coverage
before the first detection or after the last one has only one endpoint.
If there are no usable detections around the miss, check the selected
part, [model](looks.md#change-models), or [sampling rate](../settings/video_censor_fps.md).

![Three timelines with detections at 1.0 and 1.3 seconds. With gap filling off the middle is empty. With it on, two hollow markers show inserted boxes. With it on and a cut at 1.15 seconds, the middle stays empty.](../images/video/short-gaps.svg)

This example samples at 10 times per second. The two detections are 0.3 s
apart and the fill limit is 0.5 s. Turning on **Fill short gaps** adds boxes
at 1.1 s and 1.2 s within the track. Adding a cut at 1.15 s with the setting
still on leaves two tracks and zero added boxes. Solid markers are real
samples and hollow markers are calculated samples.

**Time padding** extends the coverage window around each sample in seconds.
**Smooth motion** draws movement between usable samples on output frames.
Use the gap control for missed detection samples in a continuing track.
Changing gap filling re-renders affected video using compatible saved detections.
