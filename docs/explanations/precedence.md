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
wins over the [default look](../settings/default_censor_style.md). A video type
can set supported tracking fields such as the gap between sightings.

In [reverse mode](../guides/looks.md#show-selected-parts-through-an-obscured-frame),
**Keep clear during the effect** uses the original image in its window. Reverse-only overrides can
change the look of a part set to **Censor this part**.

## Detector cutoffs and suppression

[Detection floor](../settings/global_min_prob.md) applies to every part on
every detector. Downstream label thresholds, `min_prob` and
`min_prob_continue`, use the general defaults, then the detector, its model
variant where available, and the active reverse window or censor override.
Each field inherits separately. Video types apply later to supported
tracking settings. Remove these two thresholds from any old video-type override.

[Label suppression](../settings/detector_backend.by-backend.class_suppression.md)
uses each label's effective `min_prob` for **Both above their cutoffs**.
A score equal to its cutoff fails this condition. On the active detector and
variant, the rule's **Source** shows the winning setting for each label.
Use the edit link beside a part's cutoff to change that setting in the same draft.
Changing the cutoff affects other uses of that setting, including label
admission. The raw floor, continuation cutoff and reverse trigger
confidence have separate roles.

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

If validation reports a bad local setting, use the reported path to locate
the override. Correct the value at that scope or remove the override to
inherit the next applicable value. See the [local configuration
reference](../../CONFIG_REFERENCE.md#local-config-your-own-settings) for
file syntax and retired overrides.

## Which video type is used?

A [video type](../glossary.md#video-type) pin in the item's Library details wins.
Without a pin, BetaSuite tries a forced type, a matching path pattern, a matching
folder rule, measured shot structure, then the configured default, where
profiles are available. **Auto** removes the item's pin and lets that order apply
again. A different type may change the [detection sampling and render work](regeneration.md).
