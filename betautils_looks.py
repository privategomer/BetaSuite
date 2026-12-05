"""
betautils_looks.py - named look presets.

A preset is a censor_style value with a name: choosing it sets a label's
item_overrides.<label>.censor_style to exactly that value, and a label
whose value equals a preset's shows that preset's name. Presets are data,
served to the app by config.schema, so a new one is a new entry here, and
a preset shared later as a file can use the same shape with its own
written name in place of name_key.

    id        stable name, [a-z][a-z0-9_]*
    version   bumped when the style changes, so a saved choice can tell
    name_key  message catalog key of its name
    style     a censor_style value: one style dict, or a weighted list
    requires  optional: 'tagged_stickers' offers the preset only for the
              labels the sticker library has stickers tagged for; it is
              served with those labels, and left out when there are none

Pixelate's strength (20) was picked on the figure art in every style: it
reads clearly as a mosaic and leaves some tone, the middle ground between
14 (detail survives) and 28 or more (a few large blocks). Strength scales
with box size, so it reads the same on video.
"""

import copy

PRESETS = (
    { 'id': 'blur', 'version': 1, 'name_key': 'look.preset.blur',
      'style': { 'type': 'blur', 'method': 'triple_box', 'strength': 65 } },
    { 'id': 'pixelate', 'version': 1, 'name_key': 'look.preset.pixelate',
      'style': { 'type': 'pixel', 'pattern': 'square', 'strength': 20 } },
    { 'id': 'bars', 'version': 1, 'name_key': 'look.preset.bars',
      'style': { 'type': 'bar', 'color': [ 0, 0, 0 ], 'thickness': 1.0 } },
    { 'id': 'mixed', 'version': 1, 'name_key': 'look.preset.mixed',
      'style': [ { 'type': 'blur', 'method': 'triple_box', 'strength': 65, 'weight': 1 },
                 { 'type': 'pixel', 'pattern': 'square', 'strength': 20, 'weight': 1 },
                 { 'type': 'bar', 'color': [ 0, 0, 0 ], 'thickness': 1.0, 'weight': 1 } ] },
    # The stickers tagged for the label (betautils_stickers).
    { 'id': 'stickers', 'version': 1, 'name_key': 'look.preset.stickers', 'requires': 'tagged_stickers',
      'style': { 'type': 'sticker' } },
)
TAGGED_STICKERS = 'tagged_stickers'


def presets( labels_with_stickers=None ):
    """
    Every preset that applies now, as plain JSON values (copies). One that
    needs tagged stickers carries the labels it is offered for, and is left
    out when no label has any. labels_with_stickers: a function giving
    them (default: the sticker library's).
    """
    out = []
    for preset in copy.deepcopy( list( PRESETS ) ):
        if preset.pop( 'requires', None ) == TAGGED_STICKERS:
            if labels_with_stickers is None:
                import betautils_stickers as bu_stickers
                labels_with_stickers = bu_stickers.labels_with_stickers
            labels = labels_with_stickers()
            if not labels:
                continue
            preset['labels'] = labels
        out.append( preset )
    return out


def _plain( value ):
    if isinstance( value, ( list, tuple ) ):
        return [ _plain( item ) for item in value ]
    if isinstance( value, dict ):
        return { key: _plain( item ) for key, item in value.items() }
    return value


def matching( style ):
    """The id of the preset whose style equals this censor_style value, or None."""
    plain = _plain( style )
    for preset in PRESETS:
        if _plain( preset['style'] ) == plain:
            return preset['id']
    return None
