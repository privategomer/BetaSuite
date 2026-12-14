[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Give matching parts the same look

If two instances of the same part sometimes get different effects, use
**Matching pairs** with a weighted look. With a single fixed effect there
may be no visible difference when the tracks share a choice.

1. In **All settings**, open the [per-part Look](../settings/item_overrides.by-label.censor_style.md)
   and choose the part under **For**. Use **Add a look** to give it two
   different effects. Select each under **Edit look**, open **Advanced**,
   set its **Weight** and choose **Apply** after both edits.
   Run a [preview with a fixed start](video-preview.md#preview-a-specific-moment)
   that includes both parts and their entrances
2. In **All settings**, search for **Matching pairs**. Use the row's **For**
   selector to choose the part and [identify the active detector choice](short-gaps.md#identify-the-active-detector-choice).
   The normal detector row is
   [`detector_backend.<backend>.item_overrides.<label>.paired_style`](../settings/detector_backend.by-backend.item_overrides.by-label.paired_style.md).
   Use the applicable [higher-priority row](../explanations/precedence.md#which-setting-wins)
   if one supplies the value for this run
3. Turn it on, choose **Apply**, then preview the same slice. Check that
   the nearby pair shares a look. Watch when a second part enters and when
   other same-label parts pass nearby. If coverage and look are right,
   select **Censor** for the full result

## When tracks share a look

An eligible neighbor is a separate, nearby track of the same label in the
same shot. [Pair distance](../settings/detector_backend.by-backend.item_overrides.by-label.paired_style_max_distance.md)
scales the center-to-center distance limit by the largest side of either
box. [Pair memory](../settings/detector_backend.by-backend.item_overrides.by-label.paired_style_max_age.md)
limits how recently the other track must have been active, within
**Track memory**. [Pair tiebreak](../settings/detector_backend.by-backend.item_overrides.by-label.paired_style_tiebreak_margin.md)
requires the nearest option to be clearly closer when several tracks qualify.
When the choice is ambiguous, each resolves its own look.

![Matching pairs off shows Blur on track A and Pixelation on track B. With it on, both tracks show Blur.](../images/video/matching-pairs.svg)

In this controlled run, two same-label tracks have 50 px boxes with centers
65 px apart. At **Pair distance** 1.5, they are within the 75 px limit. With
the same two equally weighted looks and random seed, turning **Matching pairs**
on changes the second track from pixelation to the first track's blur.
Both tracks still have their own boxes. In a different shot, two independent
choices may already match by chance, and the first track may pick a different look.

Changing pairing rules re-renders affected video using compatible saved
detections. A video preview is the place to check which tracks actually
qualified and whether the look stayed consistent over time.
