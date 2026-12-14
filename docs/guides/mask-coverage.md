[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Adjust mask coverage and strength

1. Pause a [video preview](video-preview.md) at a moment with poor coverage.
   Check whether the mask misses the edge or whether detail is still visible
   within an otherwise well-placed mask
2. In **All settings**, find the per-part **Shape** or **Look** row and
   choose the part under **For**. Try changing one of **Shape**,
   **Strength**, or the padding values below, then choose **Apply**.
   The **Look** editor shows an example on the figure art. In **What to hide**,
   you can review the applied look on the clothed figure. Check the
   [effective value](../explanations/precedence.md#where-to-see-the-effective-setting)
3. Preview the same clip again. Check the corners, nearby areas you want
   to keep visible, and the frames where the subject turns or moves.
   Choose **Censor** after the preview passes and review the full result

## Change the outline or add room at the edges

Choose **Shape** for the part, or **Style shape** for a specific effect in
its look. A style-specific shape can override the part shape. The
[per-part Shape](../settings/item_overrides.by-label.censor_shape.md) key is
`item_overrides.<label>.censor_shape`. The ellipse rounds away the corners
of the same rectangular detection region. If the corners need coverage,
try a box.

![Two clothed portraits with equal blur strength and padding. On the left the blur reaches the corners of a rectangular face mask. On the right an ellipse curves inward and leaves those corners visible.](../images/video/mask-shape.png)

If the mask is well centered but too tight, search **All settings** for
[Box padding](../settings/default_area_safety.md) (`default_area_safety`).
This default applies where a more specific value is unset. Use the
[width](../settings/detector_backend.by-backend.item_overrides.by-label.width_area_safety.md)
or [height](../settings/detector_backend.by-backend.item_overrides.by-label.height_area_safety.md)
row for the active detector and part to adjust just one dimension.
In a look, open **Advanced**. **Horizontal padding** overrides the width
and **Vertical padding** overrides the height. Leave either blank to inherit
that axis. A value of 0.4 adds 40 percent to that dimension, split across both
edges before clipping at the frame boundary. Negative values trim the box.

![Two clothed portraits with the same blur in a rectangular mask. With zero padding on the left, the mask just covers the face. With 0.4 padding on the right, the same blur extends farther around the face on all sides.](../images/video/box-padding.png)

## Change how much detail shows through

For a blur, increase **Strength** in the [per-part look](../settings/item_overrides.by-label.censor_style.md)
if too much detail is visible inside the mask. This comparison uses Gaussian
blur with **Style scaling** set to `none`. The same box uses strength 8 on
the left and 35 on the right. Video can scale strength from box geometry
when [Style scaling](../settings/censor_scale_strategy.md) is enabled.

![Two clothed portraits with the same rectangular face mask. At blur strength 8 the eyes and mouth are distinct. At 35 the details blend together within the same outline.](../images/video/blur-strength.png)

In **Reverse mode**, open **How the picture is obscured** to edit the
[Frame look](../settings/reverse.frame_style.md) (`reverse.frame_style`).
For the box blur shown here, changing **Dim** from 0 to 0.5 halves the
brightness of the blurred frame layer. A clear window shows the original
picture while the obscured frame is active. Check both the windows and
the moment the frame effect switches on in the video preview.

![Two full-length clothed figures with the same reverse-mode box blur. Dim at 0.5 darkens the blurred figure and background on the right. The face window stays clear in both.](../images/video/frame-dimming.png)

Shape, padding, strength, and frame look changes re-render affected media
using compatible saved detections. If a mask is absent altogether, start
with [short gaps](short-gaps.md) or [check the detector](looks.md#change-models).
