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
   Use **Customize appearance** on the tile to adjust [strength or shape](mask-coverage.md)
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

Apply the look you want to test, then check a video in **Library** and choose
**Preview 20 s**. Use **Play preview** in the finished job or **View previews**
in Library. A [video preview](../glossary.md#preview) uses your actual video and
detector. The figures use drawn boxes to show the effect. For a photo, choose
**Censor** and open the result. If an artwork preview is busy, choose
**Retry** after the active job finishes.

## Show selected parts through an obscured frame

In **What to hide**, select **Reverse mode**. Choose a **Whole-picture
effect**. For Blur or Pixelate, check the [strength units](../settings/reverse.frame_style.md)
for your **Style scaling** choice. **Dim by (%)** takes a percentage, so
40 dims the effect by 40% and stores 0.4. Read the explanation beside the
figures as you change each part.

| Trigger effect | Censor this part | Result |
| --- | --- | --- |
| Off | Off | The part follows the picture unless you keep it clear |
| On | Off | The part activates the effect and can stay clear |
| Off | On | The part gets its own look even on an otherwise clear picture |
| On | On | The part activates the effect and gets its own look |

Click a figure or check **Censor this part** to censor a part. New censors
trigger by default unless you already chose a trigger setting. Choose
**Look** or open **Customize appearance**. For example, choose **Pixelate** for
**Female face** and turn off **Trigger effect**. Faces stay pixelated
even if nothing activates the whole-picture effect. Turn censoring off
and choose **Apply** to remember the look for later. Turning censoring
back on restores the look even after a restart. **Discard** restores your
last saved choices.

For an uncensored part, choose **Keep clear during the effect** to reveal
the original through a [window](../glossary.md#window). For example, if
a face activates a blur, bare feet stay blurred unless you keep them
clear. A new clear window normally triggers while visible. Turn off
**Trigger effect** to keep the window clear without activating the effect.

Existing settings keep their meaning. In advanced settings, **Reset to
default** on **Trigger effect** restores the inherited rules for that part.

- **Trigger parts** selects detections above **Trigger confidence** (0.30
  by default). **Every censored part** follows your reverse censor selection
- Tracked censors can keep the effect on throughout their appearance.
  A clear window can trigger below **Trigger confidence**. For example,
  enable **Trigger effect when Male face is visible** in **Customize**
  for a Male face window. An explicit **Trigger effect** choice takes
  precedence over the trigger list and visibility rules
- **Trigger hold** extends activation after a qualifying detection or
  activating window ends. **Fade** controls the transition. **Frames with
  nothing found** keeps the whole-picture effect off with `passthrough` or
  on with `obscure` when no trigger qualifies, even if the detector finds parts

The figures illustrate activation with drawn boxes. Tiles and effect
comparisons force the effect on. Preview an original video or process
a photo to check actual detections.

Unsaved edits to a clear window stay in the draft while the window is off.
They add no regeneration cost. Select **Keep clear during the effect**
again before **Apply** to recover them. Applying other edits drops inactive
window edits. When leaving with only inactive window edits, choose **Stay**
to recover them or **Discard** to leave.

**Show men's whole bodies** uses a separate person outline model in photos
and videos. A whole-person window requires its own evidence at or above
0.40 with shipped settings. Changing window activation or **Trigger confidence**
does not replace that evidence. The artwork omits person outlines.

In **Queue**, **0 qualifying trigger intervals** means the run measured no
activation intervals. The message says whether the whole-picture effect stayed
off or the **Frames with nothing found** setting kept it on. A run without
a reported count has no measurement to show. See [Reverse mode](../settings/reverse.enabled.md).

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
the **Stickers** preset for a part with usable tagged stickers. The tile shows
up to three samples and the full usable count. **Manage stickers** opens the
library from a selected part, including before its first tag. Use **Back to**
followed by the part name to return with your pending
look and reverse controls intact. Missing or changed copies stay visible in
Stickers. Import the original again to repair a copy, or remove the old entry.
If the chooser could not load the list, choose **Retry**.
If the usable set is empty, the look draws a black bar.

Existing file and folder looks keep their sources when you edit the
appearance. In **Customize appearance**, **Use tagged stickers** converts the
selected style, including an individual style in a mixed look. **Cancel**
reverts that pending look edit before you apply it.

Adjust **Scale** under **Advanced** to size the image. The image's
transparency defines its outline. **Shape** sets the fallback
bar's outline and clips the effect to the window in reverse mode. **Feather**
softens those edges and the edge of a transparent sticker. A different image,
changed contents at the same path, or a changed selection of images can
produce a new render when you run the source again.

To stop using a tagged copy for a part, remove that label in **Stickers**.
Use **Remove sticker** to remove the library copy. When moving from an older
setup, **Check for legacy stickers** previews which files and looks can be imported.
