"""Protocol v1 commands for the local sticker library."""

import os
from contextlib import contextmanager

import betautils_protocol as bu_proto
from betautils_serve_catalog import catalog_for
from betautils_serve_config import config_access
from betautils_serve_config import store as config_store


def _bad( name, reason ):
    return bu_proto.ProtocolError( 'command.bad_params', { 'field': name, 'reason': reason } )


def _text( data, name ):
    if name not in data:
        raise _bad( name, bu_proto.REASON_MISSING )
    value = data[name]
    if not isinstance( value, str ):
        raise _bad( name, bu_proto.REASON_TYPE )
    if not value or '\0' in value:
        raise _bad( name, bu_proto.REASON_VALUE )
    return value


def _flag( data, name, default=False ):
    value = data.get( name, default )
    if not isinstance( value, bool ):
        raise _bad( name, bu_proto.REASON_TYPE )
    return value


def _hash( data ):
    value = _text( data, 'hash' )
    if len( value ) != 64 or any( char not in '0123456789abcdef' for char in value ):
        raise _bad( 'hash', bu_proto.REASON_VALUE )
    return value


@contextmanager
def _library( server, *, changing=False ):
    import betautils_catalog_store as bu_store
    import betautils_runlock as bu_runlock
    import betautils_stickers as bu_stickers

    try:
        library = bu_stickers.Library( catalog_for( server ).store )
        if changing:
            # Keep the effective set fixed from key calculation through rendering.
            with bu_runlock.acquire_library( 'engine', logger=server._logger ):
                yield library
        else:
            yield library
    except bu_store.CatalogError as err:
        raise bu_proto.ProtocolError( err.code, err.params ) from err
    except bu_runlock.RunLocked as err:
        error = err.error()
        raise bu_proto.ProtocolError( error['code'], error['params'] ) from err
    except OSError as err:
        server._logger.warning( 'Sticker library I/O failed', exc_info=True )
        raise bu_proto.ProtocolError( 'sticker.io_failed', {} ) from err


def stickers_list( server, data ):
    from betautils_labels import LABELS

    label = _text( data, 'label' ) if 'label' in data else None
    if label is not None and label not in LABELS:
        raise bu_proto.ProtocolError( 'sticker.unknown_label', { 'label': label } )
    with _library( server ) as library:
        return { 'stickers': library.list( label, include_eligibility=True ), 'labels': list( LABELS ) }


def stickers_import( server, data ):
    path = _text( data, 'path' )
    if not os.path.isabs( path ):
        raise _bad( 'path', bu_proto.REASON_VALUE )
    move = _flag( data, 'move' )
    labels = data.get( 'labels', [] )
    if not isinstance( labels, list ) or not all( isinstance( label, str ) for label in labels ):
        raise _bad( 'labels', bu_proto.REASON_TYPE )
    with _library( server, changing=True ) as library:
        return library.import_file( path, move=move, labels=labels )


def stickers_tag( server, data ):
    digest, label = _hash( data ), _text( data, 'label' )
    with _library( server, changing=True ) as library:
        return library.tag( digest, label )


def stickers_untag( server, data ):
    digest, label = _hash( data ), _text( data, 'label' )
    with _library( server, changing=True ) as library:
        return library.untag( digest, label )


def stickers_remove( server, data ):
    digest = _hash( data )
    with _library( server, changing=True ) as library:
        return library.remove( digest )


def stickers_migrate( server, data ):
    import betautils_stickers as bu_stickers

    dry_run = _flag( data, 'dry_run', default=True )
    # Config evaluation temporarily applies the local layer in this process.
    with config_access( server ), _library( server, changing=True ) as library:
        return bu_stickers.migrate_all( library, config_store(), dry_run=dry_run )


HANDLERS = {
    'stickers.list': stickers_list,
    'stickers.import': stickers_import,
    'stickers.tag': stickers_tag,
    'stickers.untag': stickers_untag,
    'stickers.remove': stickers_remove,
    'stickers.migrate': stickers_migrate,
}
