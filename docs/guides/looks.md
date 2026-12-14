[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Change what to hide and preview the look

## Choose parts and a look

1. Open **What to hide** and select **Hide the parts**. Select a part on the
   figure or use its tile under **Body parts**. With the keyboard, arrow keys
   move between tiles, Space changes a part, and Tab reaches its look.
   **Go to larger tile controls** below the figure controls moves focus to
   the current tile
2. Choose a **Look**, such as **Blur**, **Pixelate**, **Bars**, or **Mixed**.
   **Custom** appears when the current look differs from the presets.
   Tab again to **Customize**. Adjust [strength or shape](mask-coverage.md)
   or choose **Add a look** to [mix effects by weight](matching-pairs.md)
3. Choose **Expand and compare** on a figure to see the saved and proposed
   selections on the same artwork. For example, switch on **Covered breasts**
   and choose **Bars**. Look at the clothed front figure. A tile always
   samples its look, even with the switch off. If a tile says the selected
   [detector](../glossary.md#detector) cannot find that part, go to
   [Models](#change-models) to try a detector that supports it
4. Read the cost next to the pending changes and choose **Apply** to save them,
   or **Discard** to return to the saved choices

See the [annotated What to hide screen](../quick-start.md#check-what-will-be-hidden).

## Customize a part

Choose **Part** to edit another part without changing its switch. Expand the
scope beside the selection status for the exact source. Editing an inherited
look gives that part its own look. **Back to tile** returns to its switch.

Use **Advanced** inside a look for blur method, overlap and padding. For
multiple looks, choose one under **Edit look** and adjust its **Weight**.
The sample repeats a fixed draw. It can stay the same when you edit a look
that the renderer did not pick.

The page's **Advanced** section holds shared settings. The renderer checks
shape on the individual look, then its style type, then the part, then the
global default. For example, a bar can keep its box even when the part uses
an ellipse. [Box padding](mask-coverage.md) resolves separately for each axis.
See [how scaling and overlap change a render](scaling-overlap.md) and [how
smoothing changes mask motion](smoothing.md).

## Compare pixelation strength

With square pixelation, increasing **Strength** makes the blocks larger
at the same scale. Here the face region, crop, and pose stay fixed. Both
examples use a box, square pixels, and **Style scaling** set to
**none** for a fixed pixel scale.

**Before (left):** strength 8. **After (right):** strength 26.

![The same clothed figure twice. Fine squares on the left leave the eyes and mouth recognizable. A few larger blocks cover the same face region on the right.](../images/pixelation/flat.png)

For the exact setting and its cost, see [Per-part censor style](../settings/item_overrides.by-label.censor_style.md).

**Art style** switches the drawings in **What to hide**. See the four
[art styles side by side](../settings/art_style.md).

## Try the saved look on a clip

In **Library**, check one video and choose **Preview 20 s**. Open **Play preview**
in the finished job or use **View previews** in Library to review the
censored slice. Select
**Censor** when you want the full result. A [video preview](../glossary.md#preview)
uses your actual video and detector. The figures use drawn boxes to show how the
effect looks. If a job holds the queue, choose **Retry** once it clears.

## Show selected parts through an obscured frame

In **What to hide**, switch to **Reverse mode**. Set a part to **Show** for a clear
[window](../glossary.md#window), **Hide inside** to trigger the obscured frame
and apply a look to that part, or **Ignore** to leave the part under the frame
effect. **Customize** edits the window or the reverse-only look for that part.
Adjust **How the picture is obscured** to set the frame effect. Frame and tile
comparisons force the frame on for both samples. The full figures follow each
side's mode, switches and frame triggers.

When you change a part away from **Show**, any unsaved window customization
for that part becomes inactive. It stays in the draft but contributes no
active change or regeneration cost. Applying other reviewed settings
drops the inactive window edits. Choose **Show** again before **Apply**
to recover the window customization for review. **Discard** clears it. If you try to leave with only inactive
window edits, choose **Stay** to recover them or **Discard** to leave.

**Show men's whole bodies** uses a separate person outline model. The figure
previews show the frame and label windows. Use a video preview to check
whole-person windows on actual footage. See [Reverse mode](../settings/reverse.enabled.md).

## Change models

In **Models**, look for the detector marked in use and the recommendation for
your computer. Choose **Install** to download a model, or **I already have the file**
to import a copy that matches a known model. Choose **Use** to switch to an
installed detector. Downloads are verified and can resume. Person outline models
are listed separately for reverse mode.

Changing the detector can require [fresh detections](../explanations/regeneration.md#when-betasuite-detects-again).

## Use a sticker as a look

In **Stickers**, choose **Import stickers**, select PNG or WebP files, and choose
**Copy to library** to keep your originals. Assign body-part labels to make
stickers available to looks that use those labels. In **What to hide**, choose
the **Stickers** preset for a tagged part to use its library stickers. A custom
sticker look can also use specific files or a folder. When moving from an older
setup, **Check for legacy stickers** previews which files and looks can be imported.
