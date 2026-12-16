[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Steady a jumping or pulsing mask

1. Make a [video preview](video-preview.md#preview-a-specific-moment) that
   shows the problem and a quick movement. Pause it and move through the
   area to see whether the mask moves sideways or changes size
2. In **All settings**, find **Position smoothing** or **Size smoothing**.
   Use the row's **For** selector to choose the part and
   [identify the active detector choice](short-gaps.md#identify-the-active-detector-choice).
   Check the [setting source](../explanations/precedence.md#where-to-see-the-effective-setting)
   and the active video type for overrides before editing. The defaults
   are [Position smoothing](../settings/default_position_smoothing.md)
   (`default_position_smoothing`) and [Size smoothing](../settings/default_size_smoothing.md)
   (`default_size_smoothing`)
3. Change one value, choose **Apply**, and preview the same slice. Repeat
   with the other control only if you still see a separate problem. Check
   the fastest movement and the biggest changes in size before choosing
   **Censor** for the full result

| What you see | What to try | What to look for in the new preview |
| --- | --- | --- |
| The mask jumps around a part | Lower [Position smoothing](../settings/detector_backend.by-backend.item_overrides.by-label.position_smoothing.md) | Less sideways or vertical jitter. Raise it again if the mask trails and exposes an edge during fast movement |
| The mask follows the part but its edges pulse | Lower [Size smoothing](../settings/detector_backend.by-backend.item_overrides.by-label.size_smoothing.md) | Less change in width and height between samples. Raise it again if the mask grows too slowly as the part approaches the camera |

Both settings accept values above 0 through 1. At 1 the corresponding value
follows each new sample directly. Smaller values keep more of the previous
track value. When the effective size setting is unset, it follows one third
of **Position smoothing**. Set size explicitly to hold it fixed while
comparing position values.

## Compare position jitter and size pulsing

Start with the effective values for the clip. For a controlled comparison
use 1 on both axes, then lower only the axis you want to steady. Both rows
in each example show the same five inputs, sampled 100 ms apart.

![Two rows of five renders. With position smoothing at 0.35, the dark mask moves less horizontally than at 1.0. Its width stays constant.](../images/advanced/jitter.png)

Try **Position smoothing** at 0.35 with size held at 1.0. The mask moves
18 px in total instead of 63 px and stays 60 px wide. On the last jump its
center reaches 73 px instead of 90 px. Raise the value again if the lag
exposes an edge during fast movement.

![Two rows of five renders. At size smoothing 0.30 the mask grows and shrinks less than at 1.0. The left edge stays fixed.](../images/advanced/pulsing.png)

Try **Size smoothing** at 0.30 with position held at 1.0. In the example
the width ranges from 46 to 54 px, compared with 46 to 66 px at 1.0.
A lower value can take longer to cover a part moving toward the camera.
Size smoothing steadies the mask's extent. On tracked video,
[Feature scaling](scaling-overlap.md#compare-style-scaling) uses a stable
track reference size for pixel or blur strength.

## Compare smooth motion between samples

[Smooth motion](../settings/render_motion_interpolation.md) is on by
default. At eligible points it moves the mask on the frames between
detection samples. It works on the sample positions after tracking and
smoothing.

![Six frames with Smooth motion off above and on below. Both rows start and end at the same positions, but the bottom mask advances on each of the four frames between samples.](../images/advanced/smoothing.png)

This comparison uses samples 100 ms apart. With Smooth motion off the
mask holds its initial position across the four shown intermediate frames.
With it on, those frames show four different positions. The endpoints
stay the same.

With Smooth motion enabled, [Size hold](../settings/render_motion_size_window_seconds.md)
can keep the larger nearby size when samples overlap. Start at the shipped
0.25 s and compare fast movement before increasing it. For a disappearing
mask, see [short gaps](short-gaps.md). These changes re-render affected
video using compatible saved detections.
