"""
betautils_catalog_feedback.py - "missed something" and "censored too
much", marked at a point in a result, kept in the catalog.

A record is the source's content hash, the time in the source, the label
it is about (or none, for "not sure"), the verdict, and the detection,
censor and encode keys of the result it was made on, so later tuning can
tell which settings it judged. Capture only: nothing here sends or acts
on a record.

The keys never come from the caller. The result being played is looked
up by its path: a finished output the catalog knows, then a run that
wrote that file (previews are kept only there), then the file's own
name for an item the catalog knows. Anything else is not a result
(feedback.not_a_result).

A photo has no timeline: its marks have no time (at_seconds NULL) and
its results no encode key.

Times are on the source's timeline: a preview slice starts at an offset
its name records (to a tenth of a second), and that offset is added, so
a mark made on a preview and one made on the full output line up.

Feedback exists nowhere else, so it is not tied to the items table: no
rebuild, missing share or new machine can cascade it away. It is keyed
by hash and joins its item again when the file is found. Forgetting an
item removes its feedback with the rest of what the catalog knew of it
(betautils_catalog_index.Index.forget). No path is stored.
"""

import math
import os
import re

import betautils_catalog_index as bu_index
import betautils_catalog_store as bu_store

VERDICTS = ( 'missed', 'too_much' )

# '-preview@600.0s+20.0s' (betautils_cache_paths.preview_cache_suffix);
# no '@' is a slice from the start.
_PREVIEW_OFFSET = re.compile( r'^-preview@([0-9]+(?:\.[0-9]+)?)s' )


def preview_offset( name ):
    """The slice offset in seconds a preview output's file name carries, or 0.0."""
    fields = _parse_name( name )
    if fields is None:
        return 0.0
    match = _PREVIEW_OFFSET.match( fields['tail'] )
    return float( match.group( 1 ) ) if match else 0.0


def _parse_name( name ):
    """A result's parsed file name (fields['kind'] video or photo), or None."""
    import betautils_catalog_scan as bu_scan
    return bu_scan.output_fields( name )


def _labels():
    import betautils_labels as bu_labels
    return bu_labels.LABELS


class Feedback:
    """The feedback table, and the result a path is."""

    def __init__( self, store, clock=None ):
        self.store = store
        self.clock = clock or store.clock

    def resolve( self, path ):
        """
        The result at path: { hash, kind, keys: {detection, censor,
        encode}, preview, offset }. Raises CatalogError
        feedback.not_a_result.
        """
        path = bu_index.norm( path )
        name = os.path.basename( path )
        rows = self.store.read( 'SELECT o.hash, o.detection_key, o.censor_key, o.encode_key, i.kind FROM outputs o'
                                ' JOIN items i ON i.hash = o.hash WHERE o.path = ? AND o.present = 1'
                                ' ORDER BY o.seen_at DESC, o.id DESC LIMIT 1', ( path, ) )
        if rows:
            return _result( rows[0], rows[0]['kind'], False, 0.0 )
        # A photo's run has no encode key; a video's always has one.
        rows = self.store.read( "SELECT r.hash, r.detection_key, r.censor_key, r.encode_key, r.preview, i.kind"
                                " FROM runs r JOIN items i ON i.hash = r.hash"
                                " WHERE r.output = ? AND r.outcome IN ( 'processed', 'skipped' )"
                                " AND r.detection_key IS NOT NULL AND r.censor_key IS NOT NULL"
                                " AND ( r.encode_key IS NOT NULL OR i.kind = ? )"
                                " ORDER BY r.ended_at DESC, r.id DESC LIMIT 1", ( path, bu_index.PHOTO ) )
        if rows and os.path.isfile( path ):
            preview = bool( rows[0]['preview'] )
            return _result( rows[0], rows[0]['kind'], preview, preview_offset( name ) if preview else 0.0 )
        fields = _parse_name( name )
        if fields is not None and os.path.isfile( path ):
            if fields['kind'] == bu_index.PHOTO:
                rows = self.store.read( 'SELECT hash FROM items WHERE pixel_hash = ? ORDER BY added_at, hash'
                                        ' LIMIT 1', ( fields['hash'], ) )
            else:
                rows = self.store.read( 'SELECT hash FROM items WHERE hash = ?', ( fields['hash'], ) )
            if rows:
                return _result( dict( fields, hash=rows[0]['hash'] ), fields['kind'], fields['preview'],
                                preview_offset( name ) )
        raise bu_store.CatalogError( 'feedback.not_a_result' )

    def add( self, path, time_seconds, verdict, label=None ):
        """
        Keep one mark made at time_seconds into the result at path (None
        for a photo, which has no time, and only for one). Returns the
        record, with time on the result's own timeline.
        """
        if verdict not in VERDICTS:
            raise ValueError( 'verdict' )
        if label is not None and label not in _labels():
            raise ValueError( 'label' )
        if time_seconds is not None and (
                isinstance( time_seconds, bool ) or not isinstance( time_seconds, ( int, float ) )
                or not math.isfinite( time_seconds ) or time_seconds < 0 ):
            raise ValueError( 'time' )
        result = self.resolve( path )
        if ( time_seconds is None ) != ( result['kind'] == bu_index.PHOTO ):
            raise ValueError( 'time' )
        keys = result['keys']
        at = None if time_seconds is None else round( float( time_seconds ) + result['offset'], 3 )
        with self.store.write() as db:
            cursor = db.execute( 'INSERT INTO feedback ( hash, at_seconds, label, verdict, detection_key, censor_key,'
                                 ' encode_key, preview, created_at, app_version ) VALUES ( ?, ?, ?, ?, ?, ?, ?, ?, ?, ? )',
                                 ( result['hash'], at, label, verdict, keys['detection'], keys['censor'],
                                   keys['encode'], int( result['preview'] ), self.clock(), bu_store._app_version() ) )
            record_id = cursor.lastrowid
        record = self.record( record_id )
        record['time'] = _time( record, result )
        return record

    def record( self, record_id ):
        rows = self.store.read( 'SELECT * FROM feedback WHERE id = ?', ( record_id, ) )
        if not rows:
            raise bu_store.CatalogError( 'feedback.no_such_record', id=record_id )
        return record_out( rows[0] )

    def of_item( self, digest ):
        """Every mark on the item, in the order of its time in the source."""
        return [ record_out( row ) for row in self.store.read(
            'SELECT * FROM feedback WHERE hash = ? ORDER BY at_seconds, id', ( digest, ) ) ]

    def of_result( self, path ):
        """
        ( result, records ): the result at path and the marks made on it
        (same item and keys), times on the result's own timeline. result is
        None, and records empty, for a file that is not a result.
        """
        try:
            result = self.resolve( path )
        except bu_store.CatalogError as err:
            if err.code == 'feedback.not_a_result':
                return None, []
            raise
        keys = result['keys']
        rows = self.store.read( 'SELECT * FROM feedback WHERE hash = ? AND detection_key = ? AND censor_key = ?'
                                ' AND encode_key IS ? ORDER BY at_seconds, id',
                                ( result['hash'], keys['detection'], keys['censor'], keys['encode'] ) )
        records = []
        for row in rows:
            record = record_out( row )
            record['time'] = _time( record, result )
            records.append( record )
        return result, records

    def remove( self, record_id ):
        """Drop one mark. Returns the hash it was on."""
        with self.store.write() as db:
            row = db.execute( 'SELECT hash FROM feedback WHERE id = ?', ( record_id, ) ).fetchone()
            if row is None:
                raise bu_store.CatalogError( 'feedback.no_such_record', id=record_id )
            db.execute( 'DELETE FROM feedback WHERE id = ?', ( record_id, ) )
        return row['hash']


def _time( record, result ):
    """A record's time on the result's own timeline; None for a photo's."""
    if record['at_seconds'] is None:
        return None
    return round( record['at_seconds'] - result['offset'], 3 )


def _result( row, kind, preview, offset ):
    return { 'hash': row['hash'], 'kind': kind,
             'keys': { 'detection': row['detection_key'], 'censor': row['censor_key'], 'encode': row['encode_key'] },
             'preview': bool( preview ), 'offset': offset }


def record_out( row ):
    return {
        'id': row['id'], 'hash': row['hash'], 'at_seconds': row['at_seconds'], 'label': row['label'],
        'verdict': row['verdict'],
        'keys': { 'detection': row['detection_key'], 'censor': row['censor_key'], 'encode': row['encode_key'] },
        'preview': bool( row['preview'] ), 'created_at': row['created_at'], 'app_version': row['app_version'],
    }
