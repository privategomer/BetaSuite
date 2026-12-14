[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Compare scaling and overlapping masks

## Compare style scaling

Open **What to hide**, then **Customize** a part and expand the page's
**Advanced** section. Under **Global defaults and rendering**, find
[Style scaling](../settings/censor_scale_strategy.md). It controls how the
strength of blur and pixelation responds to the size of the box or frame.

| Choice | When to try it |
| --- | --- |
| **feature** | Start with the shipped choice. Strength scales with the shorter side of the reference box |
| **image** | Use the same strength for large and small parts in one frame, scaled to its longer side |
| **none** | Keep the configured strength in pixels across box and frame sizes |

![Two rows show a smaller and a larger frame under feature, image and fixed scaling. Only image scaling changes when the frame grows. Feature scaling uses bigger squares in the larger mask.](../images/advanced/scaling.png)

Every panel uses square pixelation at strength 18 on the same 54 × 58 px
and 140 × 114 px boxes. The frame grows from 400 × 224 px in the top row
to 700 × 336 px below. Feature scaling changes with box size. Image
scaling uses larger squares in the larger frame. The **none** choice keeps
the same pixel size. These still renders have no tracks, so Feature
scaling reads the current box. On tracked video it uses a stable reference
size from the track, even while the live mask changes position or size.
[Padding](mask-coverage.md#change-the-outline-or-add-room-at-the-edges)
can affect both coverage and the box size used to establish the scale.

## Compare overlap strategies

In a look, open **Advanced** and use **Overlap handling**. A look can use its own
choice or inherit the [default overlap strategy](../settings/censor_overlap_strategy.by-style_type.md)
for its style type. These merge options apply to compatible rectangular
masks of the same label and look. Curved shapes keep their separate outlines.

![The top row shows overlapping boxes and the bottom row shows separated boxes. Single-pass joins the overlapping pair. Span joins either pair and covers the gap between the separated boxes.](../images/advanced/overlap.png)

The example uses the same Gaussian blur at strength 25 on both boxes.
Start with **none** when each box should be drawn separately. Try
**single-pass** if overlapping masks double-blur the intersection. It
merges the intersecting boxes into a bounding rectangle, which can cover
extra area around the overlap. Use **span** when the gap between parts
should be hidden too. Check the resulting coverage before applying it to
other clips. These changes re-render affected media using saved detections.
