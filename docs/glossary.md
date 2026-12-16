[Desktop docs](README.md) › [Reference](README.md#reference)

# Glossary

## Cache

Reusable local work, such as raw detections, thumbnails, and unfinished render
chunks. Clearing a cache can [add work to the next run](explanations/regeneration.md).

## Cache key

A short identifier for the inputs and settings that decide one stage's work.
BetaSuite uses separate [keys for detecting, censoring, and encoding](explanations/regeneration.md)
to decide what can be reused.

## Censor box

A region the renderer can cover with a look. It may be adjusted using padding,
tracking, or shape settings before the effect is drawn.

## Confidence

The detector's score for a proposed label and region. A cutoff controls which
scores the engine accepts. The [detection floor](settings/global_min_prob.md)
filters raw scores for every label. [Minimum confidence](settings/default_min_prob.md)
sets the later cutoff for a label that has no more specific value.

## Detector

The model that proposes where parts are and what labels they have. Different
[models](guides/looks.md#change-models) can find different sets of labels.

## Encoding

Writing rendered video frames with a codec, quality, and speed preset.
See [what re-encoding does](explanations/regeneration.md#when-betasuite-redraws-or-re-encodes).

## Feedback

A local mark on a result for a miss or too much censoring. For video, it records
the position in the source. Feedback does not change the output or train the
model. See [how to change an existing result](guides/change-result.md).

## Label

A name for a part the model recognizes, such as a face. Some parts have
separate labels depending on whether they are covered or exposed.

## Look

The effect drawn on a region, such as blur, pixelation, a bar, or a sticker.
A look can be a single effect or a weighted list that gives some effects a
better chance of being chosen. See [per-part censor style](settings/item_overrides.by-label.censor_style.md).

## Preview

**What to hide** previews looks on figure art using drawn boxes.
**Preview 20 s** in **Library** processes a short slice of a selected video
with the current settings. See [how to try a look](guides/looks.md#try-the-saved-look-on-a-clip).

## Result

A censored video or photo produced from a source. Library details can list
multiple results and show whether each is present or has been deleted.

## Reverse mode

**Reverse mode** can apply a whole-picture effect and reveal chosen parts
through windows. **Trigger effect** lets a part activate the effect through
detections, tracked censors or clear windows. **Censor this part** applies its
own look independently. **Frames with nothing found** controls what happens
without activation. See [how to set up reverse mode](guides/looks.md#show-selected-parts-through-an-obscured-frame).

## Source

The original media file. A Library entry can track more than one location
for the same source content.

## Suppression

A rule that can remove a detection when a different label overlaps it with
strong enough evidence. It runs before video tracking. See
[the pipeline](explanations/regeneration.md#from-detections-to-a-result).

## Track

Detections linked across video frames as one moving region. Tracking can smooth
motion and fill short gaps between sightings.

## Video type

A set of rules for processing a video, also called a structure profile.
It can be pinned for one file, chosen by a path or folder rule, or picked from
shot structure. See [which video type is used](explanations/precedence.md#which-video-type-is-used).

## Watched folder

A folder the Library checks for files to add or update. You choose when to run
the files it finds. See [how to process a watched folder](guides/watched-folder.md).

## Window

An area where [reverse mode](#reverse-mode) shows the original image through
the obscured frame.
