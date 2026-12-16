"""
betautils_serve_config.py - the engine's config.* commands.

    config.schema   the settings registry, for building settings pages
    config.get      current values, their defaults and where each came from
    config.set      check a change as betatv.py would; write it to the
                    local config only if it passes (or just report, dry_run)
    config.reset    remove settings from the local config

Every change goes through betautils_config_store, the same path
tools/setup/local_config.py uses, so a value set here is what the CLI
reads on its next run. Errors are codes with params, never sentences
(protocol/README.md).

betaconfig and the modules that read it are imported on first use, not
when serve starts, so hello stays fast and nothing they print at import
can reach stdout before serve has taken it over.
"""

import contextlib

import betautils_protocol as bu_proto

_STORE = None


def store():
    """The process's one ConfigStore, made on first use."""
    global _STORE
    if _STORE is None:
        import betautils_config_store as bu_store
        _STORE = bu_store.ConfigStore()
    return _STORE


def reset_store_for_tests():
    global _STORE
    _STORE = None


def config_access( server ):
    """Keep the queue state check and any live config access in one critical section."""
    condition = getattr( getattr( server, 'jobs', None ), '_cond', None )
    return condition if condition is not None else contextlib.nullcontext()


def _bad_params( field, reason ):
    return bu_proto.ProtocolError( 'command.bad_params', { 'field': field, 'reason': reason } )


def _jsonable( value ):
    import betautils_settings as bu_settings
    return bu_settings._jsonable( value )


def _path( text, field ):
    if not isinstance( text, str ) or not text:
        raise _bad_params( field, bu_proto.REASON_TYPE )
    parts = tuple( text.split( '.' ) )
    if any( not part for part in parts ):
        raise _bad_params( field, bu_proto.REASON_VALUE )
    return parts


def _settable( path, value=None ):
    """The registry entry a client may set at this path, or a ProtocolError."""
    import betautils_settings as bu_settings
    import betautils_local as bu_local
    if path == bu_local.RETIRED_FLOOR:
        raise bu_proto.ProtocolError( 'config.retired_setting', {
            'path': '.'.join( path ), 'received': repr( value ), 'replacement': 'global_min_prob' } )
    entry = bu_settings.find( path )
    dotted = '.'.join( path )
    if entry is None:
        raise bu_proto.ProtocolError( 'config.unknown_key',
                                      { 'path': dotted, 'suggestion': bu_settings.suggestion( path ) } )
    if len( entry.path ) != len( path ):
        # Inside a value that is set whole (a censor style, a rule list).
        whole = '.'.join( path[:len( entry.path )] )
        raise bu_proto.ProtocolError( 'config.not_settable', { 'path': dotted, 'setting': whole } )
    return entry


def _overrides( data ):
    overrides = data.get( 'overrides', {} )
    if not isinstance( overrides, dict ):
        raise _bad_params( 'overrides', bu_proto.REASON_TYPE )
    out = {}
    for dotted, value in overrides.items():
        path = _path( dotted, 'overrides' )
        _settable( path, value )
        out[path] = value
    return out


def _invalid( errors ):
    return bu_proto.ProtocolError( 'config.invalid',
                                   { 'problems': [ _problem( error ) for error in errors ] } )


# The rule id for a check that returned plain text. tests/test_settings_validation.py
# proves no shipped check does; the id is in errors.schema.json all the same.
UNCLASSIFIED_RULE = 'config.unclassified'


def _problem( error ):
    import betautils_settings as bu_settings
    if isinstance( error, bu_settings.Problem ):
        return bu_proto.error( error.code, **_jsonable( error.params ) )
    # A check that has not been given a code yet: still never a sentence.
    return bu_proto.error( 'config.rule', rule=UNCLASSIFIED_RULE, path='' )


# --- commands -----------------------------------------------------------------

def get_options( data ):
    """Parse the read options shared by live and snapshot responses."""
    prefixes = data.get( 'paths' )
    if prefixes is not None and ( not isinstance( prefixes, list )
                                  or not all( isinstance( prefix, str ) for prefix in prefixes ) ):
        raise _bad_params( 'paths', bu_proto.REASON_TYPE )
    want_labels = data.get( 'labels', False )
    if not isinstance( want_labels, bool ):
        raise _bad_params( 'labels', bu_proto.REASON_TYPE )
    return prefixes, want_labels


def matches_prefix( path, prefixes ):
    return not prefixes or any( path == prefix or path.startswith( prefix + '.' ) for prefix in prefixes )


def config_schema( _server, _data ):
    import betautils_settings as bu_settings
    return bu_settings.schema()


def config_get( _server, data ):
    """
    data: { paths?: [dotted path prefix], overrides?: { dotted path: value },
            labels?: bool }
    result: { settings: [ { path, value, default?, source, changed, layers, problems? } ],
              labels?: [ see betautils_config.label_views ] }

    overrides are per-run values, shown with source 'run' and never
    written. An override that would fail validation is config.invalid.
    Saved nonfinite numbers are returned as text. Rows with invalid
    values include their validation problems so an editor can repair them.
    layers lists, lowest first, each layer that sets the value: default
    (betaconfig.py), local (the local config), run (an override). labels
    adds every label as a run resolves it, with where each value comes from.
    """
    import betautils_config as bu_config
    prefixes, want_labels = get_options( data )
    overrides = _overrides( data )
    current = store()
    evaluation = current.evaluate( current.text(), overrides, include_labels=want_labels )
    if overrides and not evaluation.ok:
        raise _invalid( evaluation.errors )
    labels = evaluation.labels
    if want_labels and not evaluation.ok:
        # Preserve resolvable label chains for repair. A malformed label
        # list can prevent resolution but must not hide the settings rows.
        with current.evaluation_applied( evaluation ):
            try:
                labels = bu_config.label_views()
            except ( TypeError, ValueError, AttributeError, KeyError ):
                labels = None
    return _settings_view( current, evaluation, overrides, prefixes, labels )


def saved_snapshot( capture_context ):
    """Capture the saved settings view and estimate context before a worker reads config."""
    current = store()
    evaluation = current.evaluate( current.text(), include_labels=True )
    view = _settings_view( current, evaluation, {}, labels=evaluation.labels )
    with current.evaluation_applied( evaluation ):
        context = capture_context()
    return view, context


def _settings_view( current, evaluation, overrides, prefixes=None, labels=None ):
    """Serialize a saved or draft evaluation with the same precedence and rows."""
    import betautils_config_store as bu_store
    import betautils_settings as bu_settings
    local_sources = { tuple( path ): 'local' for path in evaluation.loaded.applied }
    sources = dict( local_sources )
    sources.update( { path: 'run' for path in overrides } )
    problems = {}
    for error in evaluation.errors:
        if ( error.code in ( 'config.bad_type', 'config.out_of_range', 'config.invalid_strength',
                             'config.suppression_conflict' )
             or ( error.code == 'config.rule' and error.params['rule'] in bu_proto.THRESHOLD_RULES ) ):
            path = error.params['path']
            # A look or rule is edited as a whole even when a field inside it failed.
            dotted = bu_settings.located( path ) if '[' in path else path
            entry = bu_settings.find( dotted )
            if entry is not None:
                owner = '.'.join( dotted.split( '.' )[:len( entry.path )] )
                problems.setdefault( owner, [] ).append( _problem( error ) )
    settings = []
    for path, value, entry in bu_settings.concrete_leaves( evaluation.values ):
        if entry is None or len( entry.path ) != len( path ):
            continue
        dotted = '.'.join( str( part ) for part in path )
        if not matches_prefix( dotted, prefixes ):
            continue
        row = { 'path': dotted, 'value': _jsonable( value ),
                'source': bu_store.source_of( path, sources ) }
        default = bu_store._get( current.base, path )
        layers = []
        if default is not bu_store.MISSING:
            row['default'] = _jsonable( default )
            layers.append( { 'layer': 'default', 'value': row['default'] } )
        if bu_store.source_of( path, local_sources ) == 'local':
            layers.append( { 'layer': 'local',
                             'value': _jsonable( bu_store._get( evaluation.local_values, path ) ) } )
        if row['source'] == 'run':
            layers.append( { 'layer': 'run', 'value': row['value'] } )
        row['changed'] = default is bu_store.MISSING or default != value
        row['layers'] = layers
        if dotted in problems:
            row['problems'] = problems[dotted]
        settings.append( row )
    result = { 'settings': settings }
    if labels is not None:
        result['labels'] = _jsonable( labels )
    return result


def _dry_run_options( data ):
    dry_run = data.get( 'dry_run', False )
    if not isinstance( dry_run, bool ):
        raise _bad_params( 'dry_run', bu_proto.REASON_TYPE )
    include_draft = data.get( 'include_draft', False )
    if not isinstance( include_draft, bool ):
        raise _bad_params( 'include_draft', bu_proto.REASON_TYPE )
    return dry_run, dry_run and include_draft


def _edit( data, updates, removals, *, isolated=False, check_candidate=None ):
    return _edit_at( store(), data, updates, removals, isolated=isolated, check_candidate=check_candidate )


def _edit_at( current, data, updates, removals, *, isolated=False, saved_text=None, check_candidate=None ):
    import betautils_config_store as bu_store
    import betautils_settings as bu_settings
    if not current.path:
        raise bu_proto.ProtocolError( 'config.local_off', {} )
    dry_run, include_draft = _dry_run_options( data )
    try:
        if isolated:
            if not dry_run or include_draft:
                raise ValueError( 'Isolated validation requires a dry run without draft values' )
            from betautils_serve_config_validation import check
            return check( current, current.text(), updates, removals )
        evaluation, moves, written = current.edit( updates, removals, dry_run=dry_run,
                                                   include_labels=include_draft, saved_text=saved_text,
                                                   check_candidate=check_candidate )
    except bu_store.ConfigChanged:
        raise bu_proto.ProtocolError( 'config.local_changed', {} )
    except ValueError:
        raise bu_proto.ProtocolError( 'config.local_unparsable', {} )
    except OSError as err:
        import errno
        raise bu_proto.ProtocolError( 'config.local_unwritable',
                                      { 'reason': errno.errorcode.get( err.errno, 'unknown' ) } )
    if not evaluation.ok:
        if evaluation.loaded.problems and updates:
            # An overflowed JSON number becomes an unreadable literal (inf).
            # Report the submitted value even when parsing skipped its line.
            import betautils_config as bu_config
            with current.evaluation_applied( evaluation ), bu_store.overrides_applied( updates ):
                evaluation.errors.extend( error for error in bu_config._collect_validation_errors()
                                          if error.code in ( 'config.bad_type', 'config.out_of_range' )
                                          and error.params['received'] in ( 'inf', '-inf', 'nan' )
                                          and error not in evaluation.errors )
        raise _invalid( evaluation.errors )
    # Keys the change can move for some files only (a file's profile or
    # preview slice), on top of the config's own, for each setting whose
    # value actually changes.
    may_move = set()
    for path in list( updates ) + list( removals ):
        before = bu_store._get( evaluation.before_values, path )
        after = bu_store._get( evaluation.values, path )
        # Dict equality misses a new first match and its possible change of sample rate.
        if path == ( 'profile_by_path_pattern', ) and isinstance( before, dict ) and isinstance( after, dict ):
            before, after = list( before.items() ), list( after.items() )
        if before != after:
            may_move |= bu_settings.find( path ).may_move
    result = { 'moves': moves, 'may_move': [ kind for kind in bu_settings.CACHE_KEYS
                                            if kind in may_move and kind not in moves ],
               'written': written, 'dry_run': dry_run }
    if include_draft:
        result['draft'] = _settings_view( current, evaluation, {}, labels=evaluation.labels )
    return result


def config_set( _server, data ):
    """
    data: { values: { dotted path: value }, resets?: [ dotted path ],
            dry_run?: bool, include_draft?: bool }
    result: { moves: [ cache key ], may_move: [ cache key ], written: bool,
              dry_run: bool, draft?: { settings, labels } }

    resets are removed in the same edit, as config.reset removes them, so
    a change that needs both is checked whole: a label moved from a
    reverse window to the censored labels would fail as two steps.

    moves names the cache keys the change moves, worked out from the
    keys themselves: what the change costs (re-detect, re-render,
    re-encode) before it is made. may_move names keys it can move for
    some files only, by changing their structure profile or preview
    slice (betautils_settings.MAY_MOVE).
    include_draft adds the edited settings and resolved labels to a dry run.
    """
    import betautils_serve_changes as bu_changes
    values = data.get( 'values' )
    if not isinstance( values, dict ):
        raise _bad_params( 'values', bu_proto.REASON_MISSING if values is None else bu_proto.REASON_TYPE )
    updates, removals = bu_changes.parse_change( { 'values': values, 'resets': data.get( 'resets', [] ) } )
    return _edit( data, updates, removals )


def config_reset( _server, data ):
    """
    data: { paths: [ dotted path ], dry_run?: bool, include_draft?: bool }
    result: as config.set. A path the local config does not set changes nothing.
    """
    paths = data.get( 'paths' )
    if not isinstance( paths, list ):
        raise _bad_params( 'paths', bu_proto.REASON_MISSING if paths is None else bu_proto.REASON_TYPE )
    if not paths:
        raise _bad_params( 'paths', bu_proto.REASON_VALUE )
    removals = []
    for dotted in paths:
        path = _path( dotted, 'paths' )
        _settable( path )
        removals.append( path )
    return _edit( data, {}, removals )


HANDLERS = {
    'config.schema': config_schema,
    'config.get': config_get,
    'config.set': config_set,
    'config.reset': config_reset,
}
