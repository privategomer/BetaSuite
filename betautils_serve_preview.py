"""
betautils_serve_preview.py - preview.look over the engine protocol.

    data:   { previews: [ { art: { style, item } } | { image, boxes }, plus
                          optional labels, seed and mode per entry ],
              overrides?: { dotted path: value }, resets?: [ dotted path ] }
    result: { previews: [ { path, key, cached, width, height, boxes, mode } ] }

mode 'reverse' draws the entry as reverse mode renders a photo, with
reverse.enabled on for that entry whatever the settings say (so a client
can show reverse mode before it is switched on); person windows are not
drawn. Its default labels are reverse mode's windows and censored labels.
frame 'on' (reverse only) draws the frame style whatever triggers it. A
normal entry is drawn with reverse mode off whatever the settings say, as
a normal run renders it.

Each entry is drawn by the real censor code (betautils_preview). labels
are the labels to censor (default: items_to_censor), so a tile can show a
label's look while it is switched off. overrides are per-run values, the
same as config.get's, applied for this command only and never written.
resets draw as if the local config did not set those paths (as
config.reset would leave it), so a client can show a change that removes
settings, such as a reverse window taken away, before it is applied.
While a job is queued, running or paused the live config belongs to it,
so preview.look answers config.busy, as config.get does with overrides.
"""

import betautils_protocol as bu_proto
import betautils_serve_config as bu_serve_config

MAX_PREVIEWS = 64
MAX_BOXES = 256


def _bad( field, reason ):
    return bu_proto.ProtocolError( 'command.bad_params', { 'field': field, 'reason': reason } )


def _int( value ):
    return isinstance( value, int ) and not isinstance( value, bool )


def _boxes( value, field ):
    if not isinstance( value, list ):
        raise _bad( field, bu_proto.REASON_TYPE )
    if len( value ) > MAX_BOXES:
        raise _bad( field, bu_proto.REASON_VALUE )
    import betaconst
    out = []
    for box in value:
        if not isinstance( box, dict ) or not all( _int( box.get( key ) ) for key in ( 'x', 'y', 'w', 'h' ) ):
            raise _bad( field, bu_proto.REASON_TYPE )
        if box.get( 'label' ) not in betaconst.classes or box['w'] <= 0 or box['h'] <= 0:
            raise _bad( field, bu_proto.REASON_VALUE )
        out.append( { key: box[key] for key in ( 'label', 'x', 'y', 'w', 'h' ) } )
    return out


def _entry( entry, index ):
    """One preview request, checked: ( art, image, boxes, labels, seed )."""
    import betaconst
    where = 'previews.%d'%( index, )
    if not isinstance( entry, dict ):
        raise _bad( where, bu_proto.REASON_TYPE )
    art = entry.get( 'art' )
    image = entry.get( 'image' )
    if ( art is None ) == ( image is None ):
        raise _bad( where, bu_proto.REASON_MISSING if art is None else bu_proto.REASON_VALUE )
    boxes = None
    if art is not None:
        if ( not isinstance( art, dict ) or not isinstance( art.get( 'style' ), str )
                or not isinstance( art.get( 'item' ), str ) ):
            raise _bad( where + '.art', bu_proto.REASON_TYPE )
        if 'boxes' in entry:
            boxes = _boxes( entry['boxes'], where + '.boxes' )
    else:
        if not isinstance( image, str ) or not image:
            raise _bad( where + '.image', bu_proto.REASON_TYPE )
        if 'boxes' not in entry:
            raise _bad( where + '.boxes', bu_proto.REASON_MISSING )
        boxes = _boxes( entry['boxes'], where + '.boxes' )
    labels = entry.get( 'labels' )
    if labels is not None:
        if not isinstance( labels, list ) or not all( isinstance( label, str ) for label in labels ):
            raise _bad( where + '.labels', bu_proto.REASON_TYPE )
        if any( label not in betaconst.classes for label in labels ):
            raise _bad( where + '.labels', bu_proto.REASON_VALUE )
    seed = entry.get( 'seed', 0 )
    if not _int( seed ) or seed < 0:
        raise _bad( where + '.seed', bu_proto.REASON_TYPE )
    import betautils_preview as bu_preview
    mode = entry.get( 'mode', bu_preview.NORMAL )
    if mode not in bu_preview.MODES:
        raise _bad( where + '.mode', bu_proto.REASON_VALUE if isinstance( mode, str ) else bu_proto.REASON_TYPE )
    frame = entry.get( 'frame', bu_preview.FRAME_AUTO )
    if frame not in bu_preview.FRAMES or ( frame != bu_preview.FRAME_AUTO and mode != bu_preview.REVERSE ):
        raise _bad( where + '.frame', bu_proto.REASON_VALUE if isinstance( frame, str ) else bu_proto.REASON_TYPE )
    return art, image, boxes, labels, seed, mode, frame


def _render_all( entries ):
    import betautils_preview as bu_preview
    out = []
    for art, image_path, boxes, labels, seed, mode, frame in entries:
        if art is not None:
            try:
                item = bu_preview.art_item( art['style'], art['item'] )
            except bu_preview.UnknownArt:
                raise bu_proto.ProtocolError( 'preview.unknown_art', { 'style': art['style'], 'item': art['item'] } )
            image_path = item['path']
            boxes = item['boxes'] if boxes is None else boxes
        try:
            image = bu_preview.read_image( image_path )
        except bu_preview.BadImage:
            raise bu_proto.ProtocolError( 'preview.bad_image', {} )
        height, width = image.shape[:2]
        raw = bu_preview.raw_detections( boxes, width, height )
        chosen = bu_preview.default_labels() if labels is None else labels
        result = bu_preview.preview( image, raw, chosen, seed, mode=mode, frame=frame )
        # The boxes as given, before any padding: where each label is on
        # the image, for a client to point at.
        result['boxes'] = [ dict( box ) for box in boxes ]
        result['mode'] = mode
        out.append( result )
    return out


REVERSE_ON = { ( 'reverse', 'enabled' ): True }
REVERSE_OFF = { ( 'reverse', 'enabled' ): False }


def _reverse_on( overrides ):
    """Whether the settings these overrides give have reverse mode on."""
    import betautils_reverse as bu_reverse
    if ( 'reverse', 'enabled' ) in overrides:
        return overrides[( 'reverse', 'enabled' )] is True
    return bu_reverse.enabled()


def _resets( data ):
    """The resets as path tuples, each a setting a client may reset."""
    resets = data.get( 'resets', [] )
    if not isinstance( resets, list ):
        raise _bad( 'resets', bu_proto.REASON_TYPE )
    paths = []
    for dotted in resets:
        path = bu_serve_config._path( dotted, 'resets' )
        bu_serve_config._settable( path )
        paths.append( path )
    return paths


def _render_live( overrides, entries ):
    import betautils_config as bu_config
    import betautils_config_store as bu_store
    # The live config already includes the saved settings and may also have
    # temporary changes that the store's baseline and local file miss.
    with bu_store.overrides_applied( overrides ):
        errors = [ error for error in bu_config._collect_validation_errors()
                   if error.code == 'config.invalid_strength' ]
        if errors:
            raise bu_serve_config._invalid( errors )
        return _render_all( entries )


def _render_in( current, overrides, removals, entries ):
    """Draw entries under candidate settings, refused as a run would refuse them."""
    import betautils_local as bu_local
    text = current.text()
    if removals and text:
        try:
            text = bu_local.edit_text( text, {}, removals )
        except ValueError:
            raise bu_proto.ProtocolError( 'config.local_unparsable', {} )
    # Checked first, so nothing is drawn from a config a run would refuse.
    checked = current.evaluate( text, overrides )
    if not checked.ok:
        raise bu_serve_config._invalid( checked.errors )
    return current.evaluate( text, overrides, extra=lambda _config: _render_all( entries ) ).extra


def preview_look( server, data ):
    previews = data.get( 'previews' )
    if not isinstance( previews, list ):
        raise _bad( 'previews', bu_proto.REASON_MISSING if previews is None else bu_proto.REASON_TYPE )
    if not previews or len( previews ) > MAX_PREVIEWS:
        raise _bad( 'previews', bu_proto.REASON_VALUE )
    entries = [ _entry( entry, index ) for index, entry in enumerate( previews ) ]
    overrides = bu_serve_config._overrides( data )
    removals = _resets( data )
    with bu_serve_config.config_access( server ):
        jobs = getattr( server, 'jobs', None )
        busy = jobs.busy_job() if jobs is not None else None
        if busy is not None:
            raise bu_proto.ProtocolError( 'config.busy', { 'job': busy } )
        return _draw( entries, overrides, removals )


def _draw( entries, overrides, removals ):
    import betautils_preview as bu_preview
    # A normal entry is drawn as normal mode renders it, with reverse mode
    # off whatever the settings say (its windows are not looks a normal
    # render can draw); a reverse entry with it on. Each set is drawn under
    # its own settings, then put back in the order asked.
    normal_extra = REVERSE_OFF if _reverse_on( overrides ) else {}
    drawn = {}
    for mode, extra in ( ( bu_preview.NORMAL, normal_extra ), ( bu_preview.REVERSE, REVERSE_ON ) ):
        chosen = [ ( index, entry ) for index, entry in enumerate( entries ) if entry[5] == mode ]
        if not chosen:
            continue
        batch = [ entry for _index, entry in chosen ]
        if mode == bu_preview.NORMAL and not overrides and not removals:
            results = _render_live( extra, batch )
        else:
            settings = dict( overrides )
            settings.update( extra )
            results = _render_in( bu_serve_config.store(), settings, removals, batch )
        drawn.update( zip( ( index for index, _entry in chosen ), results ) )
    return { 'previews': [ drawn[index] for index in range( len( entries ) ) ] }


HANDLERS = {
    'preview.look': preview_look,
}
