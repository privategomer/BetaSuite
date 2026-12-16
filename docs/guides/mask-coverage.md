[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Adjust mask coverage and strength

1. Pause a [video preview](video-preview.md) at a moment with poor coverage.
   Check whether the mask misses the edge or whether detail is still visible
   within an otherwise well-placed mask
2. In **All settings**, find the per-part **Shape** or **Look** row and
   choose the part under **For**. Try changing one of **Shape**,
   **Strength**, or the padding values below, then choose **Apply**.
   You can also open **Customize** on the tile in **What to hide** and
   compare the saved and proposed look on the clothed figure. Check the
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

![Four renders of the same portrait at Gaussian blur strength 25. Left is a box and right is an ellipse. Increasing feather from 0 in the top row to 0.25 below softens the ellipse edge. The box stays the same.](../images/advanced/shape.png)

All four panels use the same 88 × 118 px detection box and fixed Gaussian
blur at strength 25. Start with **Feather** at 0 for a hard edge. In the
lower row, changing feather to 0.25 can leave a solid box mask unchanged
because its alpha is already full throughout the box. Try an ellipse or
circle to see the transition, and check that important detail stays hidden
near the softened edge.

If the mask is well centered but too tight, search **All settings** for
[Box padding](../settings/default_area_safety.md) (`default_area_safety`).
This default applies where a more specific value is unset. Use the
[width](../settings/detector_backend.by-backend.item_overrides.by-label.width_area_safety.md)
or [height](../settings/detector_backend.by-backend.item_overrides.by-label.height_area_safety.md)
row for the active detector and part to adjust just one dimension.
In a look, open **Advanced**. **Horizontal padding** overrides the width
and **Vertical padding** overrides the height. Leave either blank to inherit
that axis. Try 0.2 on the axis that needs more room. This adds 20 percent
to that dimension, split across both edges before clipping at the frame.
Negative values trim the box.

![Three renders of the same portrait. The first has no padding, the second has a wider box from horizontal padding, and the last has a taller box from vertical padding.](../images/advanced/padding.png)

This example uses 0.50 to make each change easy to see. From the same
88 × 118 px box, horizontal padding grows it to 132 × 118 px and vertical
padding grows it to 88 × 177 px. The padding can also change blur or
pixel strength under [Feature scaling](scaling-overlap.md#compare-style-scaling).

## Change how much detail shows through

For a blur, increase **Strength** in the [per-part look](../settings/item_overrides.by-label.censor_style.md)
if too much detail is visible inside the mask. This comparison uses Gaussian
blur with **Style scaling** set to `none`. The same box uses strength 8 on
the left and 35 on the right. Video can scale strength from box geometry
when [Style scaling](../settings/censor_scale_strategy.md) is enabled.

![Two clothed portraits with the same rectangular face mask. At blur strength 8 the eyes and mouth are distinct. At 35 the details blend together within the same outline.](../images/video/blur-strength.png)

In **Reverse mode**, use [Whole-picture effect](../settings/reverse.frame_style.md)
to set the frame's look. Blur and pixel **Strength** follow **Style scaling**.
For the box blur shown here, changing **Dim by (%)** from 0 to 50 halves the
brightness of the blurred frame layer. A clear window shows the original
picture while the obscured frame is active. Check both the windows and
the moment the frame effect switches on in the video preview.

![Two full-length clothed figures with the same reverse-mode box blur. Dim by at 50% darkens the blurred figure and background on the right. The face window stays clear in both.](../images/video/frame-dimming.png)

Shape, padding, strength, and frame look changes re-render affected media
using compatible saved detections. If a mask is absent altogether, start
with [short gaps](short-gaps.md) or [check the detector](looks.md#change-models).
