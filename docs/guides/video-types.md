[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Choose the video type

1. In **Library**, select the video name to open its details. Read **Video
   type** and the reason below it. For an automatic choice without a run yet,
   you may see **Measured when it runs**. A reason ending in **on its last
   run** describes the recorded run
2. In the **Video type** selector, choose the type that describes the video.
   The details show **Chosen for this video** for a saved pin. Select **Auto**
   to remove the pin. Available types depend on the detector
3. Check the source row and choose **Preview 20 s**. To check the change,
   [start the slice](video-preview.md#preview-a-specific-moment) just before
   a representative cut or layout change. Play the preview, pause around the
   transition, and check that masks follow the intended parts in each shot
   or pane. Choose **Censor** after reviewing the preview and check the
   full result under **Result locations**

| Video type | When to try it |
| --- | --- |
| **Single scene** (`scene`) | A continuous scene with few cuts |
| **Fast cuts** (`quick_cut`) | Many short shots. A higher sampling rate can catch parts that are visible briefly |
| **Compilation** (`compilation`) | A sequence of clips from different videos. A slowly cut compilation can still need this pin |
| **Split screen** (`split_screen`) | Several pictures are visible at once. Check that tracking stays with the intended part in each pane |

## How Auto chooses

A per-video pin wins. With **Auto**, the order is [Video type for every file](../settings/force_structure_profile.md),
[Video type by path](../settings/profile_by_path_pattern.md),
[Video type by folder](../settings/profile_by_source_dir.by-folder.md),
measured cuts, then the detector's [default video type](../settings/detector_backend.by-backend.profiles.default.md)
where available. To use folder rules on new watched folders, see
[Let subfolder names choose a video type](watched-folder.md#let-subfolder-names-choose-a-video-type).

Automatic measurement uses cut structure. In the shipped presets,
**Compilation** and **Split screen** are [Manual only](../settings/detector_backend.by-backend.profiles.variants.by-profile.manual_only.md).
Choose them with a pin or a matching rule. The [Video types](../settings/default_profile_enabled.md)
switch (`default_profile_enabled`) controls measured and default selection.
Explicit pins and rules can still apply with it off.

## What regenerates

A type can supply per-part tracking overrides and change
[Sample rate for this type](../settings/detector_backend.by-backend.profiles.variants.by-profile.video_censor_fps.md)
(`detector_backend.<backend>.profiles.variants.<profile>.video_censor_fps`).
A different effective sampling rate needs matching detections, which may
require running the detector again. With the same detection inputs, the
render can reuse compatible detections and apply the selected type's rules.
The pin is saved for the video. Run it again to make or reuse a result for
the new effective settings.

The estimate uses the effective sample rate when a type is already known.
If a scan is still needed to choose the type, the estimate allows for the
highest possible rate and waits to confirm whether detections can be reused.
A scan that finds zero cuts supplies a measurement. A missing scan leaves
the cut count unknown.
