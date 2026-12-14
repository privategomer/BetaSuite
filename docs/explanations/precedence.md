[Desktop docs](../README.md) › [Explanations](../README.md#explanations)

# Which setting wins?

BetaSuite first decides which value is set at each configuration key. Then it
uses the most specific applicable setting for the model, part, or video.

## Where a value comes from

For the same key, BetaSuite starts with the shipped value, applies saved local
changes, then uses any override for the current run. The desktop app and command
line use the same saved settings. A run override expires when the run ends.
Two [detector environment variables](../command-line.md#overrides) can override
the backend and model variant for command-line runs.

![Two precedence ladders. For the same key, a run override wins over a saved value and the shipped value. For normal per-part tuning, a video type override wins over a model variant, detector, shared per-part setting, and general fallback, where the field supports those tiers.](../images/precedence.svg)

For example, [a look for one part](../settings/item_overrides.by-label.censor_style.md)
wins over the [default look](../settings/default_censor_style.md).
Some tuning settings, such as [minimum confidence](../glossary.md#confidence),
can also have a detector-specific, model-variant, or video-type override for
that part. Look settings themselves are shared across detectors. In
[reverse mode](../guides/looks.md#show-selected-parts-through-an-obscured-frame),
a part set to **Show** uses the original image in its window, and reverse-only
overrides can change the look of a part set to **Hide inside**.

## Where to see the effective setting

**Settings** groups controls by topic, including **Run**, **What to hide**,
**Models**, **Library**, **Reverse mode**, **Resources**, and **Other**. In
**Other**, find app preferences, logging, and advanced detection and tracking
controls. Use **Show N advanced settings** in a group to reveal its
advanced controls. The number tells you how many settings are hidden there.

**All settings** searches every topic by name or key and can filter by tab,
regeneration cost, and changed values. Each row shows what it accepts and where
to start. Check the row's source and any note about when the value takes effect.
Use **Reset** to remove a saved override or **Learn more** to read about the
setting alongside its controls. Close Help or press Escape to return to the
link that opened it. The
[settings reference](../settings/README.md) is also available here.

## Which video type is used?

A [video type](../glossary.md#video-type) pin in the item's Library details wins.
Without a pin, BetaSuite tries a forced type, a matching path pattern, a matching
folder rule, measured shot structure, then the configured default, where
profiles are available. **Auto** removes the item's pin and lets that order apply
again. A different type may change the [detection sampling and render work](regeneration.md).
