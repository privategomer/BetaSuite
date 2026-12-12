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

![Two line charts over five samples. Position smoothing at 0.35 reduces the jumps in horizontal position and ends at 119 pixels while the unsmoothed line reaches 141. Size smoothing at 0.3 keeps width between 42 and 46 pixels while the unsmoothed width ranges from 40 to 56.](../images/video/smoothing.svg)

The position example holds width at 50 px. With **Position smoothing** at
0.35, the mask moves less between samples and lags on the final jump. The
size example keeps the input center fixed and changes only **Size smoothing**.
Its width range shrinks from 16 px to 4 px. Both smoothing settings apply
within a track. For a disappearing mask, see [short gaps](short-gaps.md).

Smoothing changes re-render affected video using compatible saved
detections. The separate [Smooth motion](../settings/render_motion_interpolation.md)
control draws movement between eligible samples on output frames.
