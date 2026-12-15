"""
betautils_catalog.py - the library catalog, composed from its parts.

  betautils_catalog_store   the SQLite file, schema steps, the lock
  betautils_catalog_index   folders, items, locations, outputs, re-finding
  betautils_catalog_scan    passes over the disk, settling, hashing
  betautils_catalog_types   which video type an item gets, and why
  betautils_catalog_history every run of every item, from the run records
  betautils_catalog_status  queued and processing, while a job runs

Catalog wires them together and answers in the shapes the engine
protocol sends (protocol/README.md, "Catalog"). Each part owns its own
logic and tables; this module only composes them, so a front end that
needs one part (the CLI reading pins, the rebuild tool) builds just
that.

A NEW CATALOG watches the library's video input folders (source/ and
uncensored_vids/, where they exist) and the video folders a 1.x
migration recorded (data/migrated_from.json), each with its folder rule
on: a 1.x tree's folder names pick the video type, as they always did.
"""

import json
import os

import betautils_catalog_censors as bu_censors
import betautils_catalog_history as bu_history
import betautils_catalog_index as bu_index
import betautils_catalog_scan as bu_scan
import betautils_catalog_status as bu_status
import betautils_catalog_store as bu_store
import betautils_catalog_types as bu_types

LIST_LIMIT_MAX = 500
LIST_LIMIT_DEFAULT = 200
CHANGED_ITEMS_MAX = 1000

SORT_KEYS = ( 'name', 'added_at', 'size', 'status' )
VIDEO_INPUT_FOLDER_NAMES = ( 'uncensored_vids', 'source' )
PHOTO_INPUT_FOLDER_NAMES = ( 'uncensored_pics', )
MIGRATION_RECORD = 'migrated_from.json'
PHOTOS_STEP = 5


def default_seed_folders():
    """The input folders a new catalog watches: the videos', then the photos'."""
    import betaconst
    import betautils_paths as bu_paths
    seeds = [ betaconst.video_path_source_backup, betaconst.video_path_uncensored ]
    record = os.path.join( bu_paths.kind_dir( 'data' ), MIGRATION_RECORD )
    try:
        with open( record, 'r', encoding='utf-8' ) as handle:
            folders = json.load( handle ).get( 'media_folders' ) or []
    except ( OSError, ValueError, AttributeError ):
        folders = []
    for folder in folders:
        if isinstance( folder, str ) and os.path.basename( os.path.normpath( folder ) ) in (
                VIDEO_INPUT_FOLDER_NAMES + PHOTO_INPUT_FOLDER_NAMES ):
            seeds.append( folder )
    seeds.extend( photo_seed_folders() )
    unique, seen = [], set()
    for folder in seeds:
        key = os.path.normcase( bu_index.norm( folder ) )
        if key not in seen:
            seen.add( key )
            unique.append( bu_index.norm( folder ) )
    return unique


def photo_seed_folders():
    """The photo input folder, watched from the schema step that added photos (5)."""
    import betaconst
    return [ bu_index.norm( betaconst.picture_path_uncensored ) ]


def seed( index, folders, logger=None ):
    """
    Watch the folders a new catalog starts with, those that exist: folder
    rule on, except for the photo input folder (a photo has no video type).
    """
    photos = { os.path.normcase( folder ) for folder in photo_seed_folders() }
    for folder in folders:
        if os.path.isdir( folder ):
            try:
                index.add_folder( folder, type_from_folder=os.path.normcase( bu_index.norm( folder ) ) not in photos )
            except bu_store.CatalogError as err:
                if logger is not None:
                    logger.info( "catalog: not watching %s (%s)"%( folder, err.params.get( 'reason' ) ) )


class Catalog:
    """
    The open catalog.

    on_change( items, reason ) is told about every change: items is a
    set of item hashes (or None for "anything may have changed"), reason
    one of scan, job, pin, external. busy() says whether a job runs.
    """

    def __init__( self, path=None, clock=None, logger=None, on_change=None, busy=None,
                  hasher=None, interval=None, settle=None, seed_folders=None, thumbnails=True,
                  photo_reader=None ):
        import time
        self.logger = logger
        self.store = bu_store.Store( path, clock=clock or time.time, logger=logger )
        try:
            self.index = bu_index.Index( self.store, logger=logger )
            self.on_change = on_change or ( lambda items, reason: None )
            self.history = bu_history.History( self.store, self.index )
            # The run recorder's sink: a run's record lands in the history.
            self.sink = bu_history.HistorySink( self.history, on_change=self._changed )
            self.status = bu_status.ItemStatus( self.index )
            self.scanner = bu_scan.Scanner(
                self.index, hasher=hasher, busy=busy, on_change=self._changed, logger=logger,
                interval=bu_scan.DEFAULT_INTERVAL_SECONDS if interval is None else interval,
                settle=bu_scan.DEFAULT_SETTLE_SECONDS if settle is None else settle,
                on_indexed=self._indexed if thumbnails else None, photo_reader=photo_reader )
            self._busy = busy or ( lambda: False )
            self._thumb_backlog = set()
            if self.store.created:
                seed( self.index, default_seed_folders() if seed_folders is None else seed_folders, logger )
            elif PHOTOS_STEP in self.store.applied and seed_folders is None:
                # A catalog made before photos: it starts watching the photo folder once.
                seed( self.index, photo_seed_folders(), logger )
            self._data_version = self.store.data_version()
        except BaseException:
            self.store.close()
            raise

    def _changed( self, items, reason ):
        self._data_version = self.store.data_version()
        self.on_change( items, reason )

    def job_event( self, name, data, files ):
        """A job event from the engine's queue: queued and processing items."""
        touched = self.status.job_event( name, data, files )
        if touched:
            self.on_change( touched, 'job' )

    def pin_type( self, digest, pin ):
        """
        Pin an item's video type (a profile name), or None for Auto.
        Refused while a job holds the item, and for a name that is not a
        profile. A pin moves the item's censor key: its next run renders
        again, even if the pin names the type the rules picked.
        """
        self.index.item_row( digest )
        if bu_types.pin_problem( pin ) is not None:
            raise bu_store.CatalogError( 'catalog.bad_type', type=pin )
        active = self.status.status_of( digest )
        if active is not None:
            raise bu_store.CatalogError( 'catalog.item_busy', item=digest, job=active[1] )
        self.index.set_pin( digest, pin )
        self._changed( { digest }, 'pin' )

    def run_types( self ):
        """The RunTypes a job's runner asks for pins and folder rules."""
        return bu_types.RunTypes( self.index.pin_of, self.folder_roots_for, self.logger )

    def check_external( self ):
        """Tell on_change when another process (the CLI) wrote the file."""
        version = self.store.data_version()
        if version != self._data_version:
            self._data_version = version
            self.on_change( None, 'external' )

    def start( self ):
        self.scanner.start( watch_external=self.check_external )

    def close( self ):
        self.scanner.stop()
        self.store.close()

    # --- folders ------------------------------------------------------------

    def folders( self ):
        counts = { row[0]: row[1] for row in self.store.read(
            'SELECT folder_id, COUNT( DISTINCT hash ) FROM locations GROUP BY folder_id' ) }
        return [ self._folder_out( folder, counts.get( folder['id'], 0 ) ) for folder in self.index.folders() ]

    @staticmethod
    def _folder_out( folder, items ):
        return { 'folder': folder['id'], 'path': folder['path'],
                 'type_from_folder': bool( folder['type_from_folder'] ),
                 'available': os.path.isdir( folder['path'] ), 'items': items }

    def add_folder( self, path, type_from_folder=False ):
        folder, created = self.index.add_folder( path, type_from_folder )
        self.scanner.rescan()
        return self._folder_out( folder, 0 ), created

    def remove_folder( self, folder_id ):
        touched = self.index.remove_folder( folder_id )
        self._changed( touched, 'scan' )
        return touched

    # --- files --------------------------------------------------------------

    def add_files( self, paths ):
        return self.scanner.add_files( paths )

    def rescan( self, on_finished=None ):
        return self.scanner.rescan( on_finished )

    def forget( self, digest ):
        touched = self.index.forget( digest )
        import betautils_catalog_thumbs as bu_thumbs
        bu_thumbs.forget( digest )
        self._changed( touched, 'scan' )

    # --- thumbnails ---------------------------------------------------------

    def _present_path( self, digest ):
        for location in self.index.locations_of( digest ):
            if location['state'] == bu_index.PRESENT and os.path.exists( location['path'] ):
                return location['path']
        return None

    def thumbnail( self, digest, reveal=False, of='source' ):
        """
        An item's thumbnail as { mime, data (base64), width, height, cached }.

        of 'source': the blurred one, the only kind written to disk, or with
        reveal the clear frame, made in memory and written nowhere.
        of 'output': the item's censored output, stored like any thumbnail.
        """
        import betautils_catalog_thumbs as bu_thumbs
        self.index.item_row( digest )
        try:
            if of == 'output':
                present = [ output['path'] for output in self.index.outputs_of( digest )
                            if output['present'] and os.path.exists( output['path'] ) ]
                if not present:
                    raise bu_store.CatalogError( 'catalog.missing', item=digest )
                return bu_thumbs.output_thumbnail( present[-1] )
            path = self._present_path( digest )
            if path is None:
                raise bu_store.CatalogError( 'catalog.missing', item=digest )
            return bu_thumbs.revealed( path ) if reveal else bu_thumbs.blurred( digest, path )
        except bu_thumbs.ThumbnailError as err:
            raise bu_store.CatalogError( 'catalog.thumbnail_failed', item=digest, reason=err.reason )

    def _indexed( self, digests ):
        """
        Blurred thumbnails for items just added, ahead of the library
        asking. Those a run interrupts wait in a backlog, which the scanner
        drains (an empty call) whenever it is idle.
        """
        import betautils_catalog_thumbs as bu_thumbs
        self._thumb_backlog |= set( digests )
        for digest in sorted( self._thumb_backlog ):
            if self._busy():
                return
            self._thumb_backlog.discard( digest )
            path = self._present_path( digest )
            if path is None or os.path.exists( bu_thumbs.blurred_path( digest ) ):
                continue
            try:
                bu_thumbs.blurred( digest, path )
            except bu_thumbs.ThumbnailError:
                continue

    # --- reading ------------------------------------------------------------

    def _items( self ):
        """Every item with its locations, in one pass over the tables."""
        items = { row['hash']: dict( row ) for row in self.store.read( 'SELECT * FROM items' ) }
        for item in items.values():
            item['locations'] = []
            item['outputs'] = 0
            item['outputs_missing'] = 0
        for row in self.store.read( 'SELECT hash, path, folder_id, state FROM locations ORDER BY added_at, id' ):
            if row['hash'] in items:
                items[row['hash']]['locations'].append( dict( row ) )
        for row in self.store.read( 'SELECT hash, present, COUNT(*) FROM outputs GROUP BY hash, present' ):
            if row[0] in items:
                items[row[0]]['outputs' if row[1] else 'outputs_missing'] = row[2]
        for item in items.values():
            item['censor_sets'] = []
        for row in self.store.read( 'SELECT hash, censor_key FROM outputs WHERE present = 1 ORDER BY id' ):
            if row[0] in items:
                items[row[0]]['censor_sets'].append( bu_censors.censors_of( row[1] ) )
        return items

    def _shape( self, item, folders ):
        """One item as catalog.list sends it."""
        present = [ location for location in item['locations'] if location['state'] == bu_index.PRESENT ]
        shown_at = ( present or item['locations'] or [ { 'path': None, 'folder_id': None } ] )[0]
        roots = self._folder_roots( shown_at['path'], folders ) if shown_at['path'] else ()
        last = { 'profile': item['last_profile'], 'rule': item['last_rule'],
                 'params': bu_index.loads_params( item['last_rule_params'] ) }
        return {
            'item': item['hash'],
            'name': os.path.basename( shown_at['path'] ) if shown_at['path'] else item['name'],
            'kind': item['kind'],
            'size': item['size'],
            'status': self._status( item ),
            'availability': bu_index.availability( { location['state'] for location in item['locations'] } ),
            'copies': len( present ),
            'pin': item['type_pin'],
            'type': bu_types.shown_type( shown_at['path'], item['type_pin'], roots, last ),
            'outputs': item['outputs'],
            'outputs_missing': item['outputs_missing'],
            'censors': bu_censors.summary( item['censor_sets'] ),
            'added_at': item['added_at'],
        }

    def _status( self, item ):
        active = self.status.status_of( item['hash'] )
        return active[0] if active is not None else item['status']

    @staticmethod
    def _folder_roots( path, folders ):
        holding = [ folder for folder in folders
                    if folder['type_from_folder'] and bu_index.is_within( path, folder['path'] ) ]
        holding.sort( key=lambda folder: len( folder['path'] ), reverse=True )
        return tuple( folder['path'] for folder in holding )

    def folder_roots_for( self, path ):
        """The watched roots whose folder rule applies to path, deepest first."""
        return self._folder_roots( path, self.index.folders() )

    def list( self, filters=None, sort='name', descending=False, offset=0, limit=LIST_LIMIT_DEFAULT ):
        filters = filters or {}
        folders = self.index.folders()
        triples = [ ( self._shape( item, folders ), { location['folder_id'] for location in item['locations'] },
                      item['censor_sets'] )
                    for item in self._items().values() if item['locations'] ]
        reclaimable = sum( item['size'] * ( item['copies'] - 1 ) for item, _, _ in triples if item['copies'] > 1 )
        chosen = [ item for item, item_folders, censor_sets in triples
                   if _matches( item, filters, item_folders, censor_sets ) ]
        if filters.get( 'done_today' ):
            completed = self.history.completed_today()
            chosen = [ item for item in chosen if item['item'] in completed ]
        if filters.get( 'previews' ):
            available = self.history.preview_items( { item['item'] for item in chosen } )
            chosen = [ item for item in chosen if item['item'] in available ]
        chosen.sort( key=lambda item: ( _sort_value( item, sort ), item['item'] ), reverse=descending )
        return { 'items': chosen[offset:offset + limit], 'total': len( chosen ),
                 'pending': self.scanner.pending_count(), 'reclaimable_bytes': reclaimable }

    def get( self, digest ):
        self.index.item_row( digest )   # raises catalog.no_such_item
        items = self._items()
        shaped = self._shape( items[digest], self.index.folders() )
        shaped['locations'] = [ { 'path': location['path'], 'folder': location['folder_id'],
                                  'availability': location['state'] }
                                for location in items[digest]['locations'] ]
        shaped['output_files'] = [ { 'path': output['path'], 'detection_key': output['detection_key'],
                                     'censor_key': output['censor_key'], 'encode_key': output['encode_key'],
                                     'present': bool( output['present'] ) }
                                   for output in self.index.outputs_of( digest ) ]
        shaped['preview_files'] = self.history.preview_files( digest )
        shaped['history'] = self.history.runs_of( digest )
        return shaped


def _matches( item, filters, item_folders, censor_sets=() ):
    censored = filters.get( 'censored' )
    if censored is not None and not bu_censors.matches( censor_sets, censored.get( 'labels', () ),
                                                        censored.get( 'looks', () ) ):
        return False
    if filters.get( 'kind' ) and item['kind'] not in filters['kind']:
        return False
    if filters.get( 'status' ) and item['status'] not in filters['status']:
        return False
    if filters.get( 'availability' ) and item['availability'] not in filters['availability']:
        return False
    if 'type' in filters and filters['type']:
        wanted = set( filters['type'] )
        if item['type']['profile'] not in wanted and not ( 'auto' in wanted and item['pin'] is None ):
            return False
    if filters.get( 'pinned' ) is not None and ( item['pin'] is not None ) != filters['pinned']:
        return False
    if filters.get( 'output' ) and _output_state( item ) not in filters['output']:
        return False
    if filters.get( 'duplicates' ) and item['copies'] < 2:
        return False
    if filters.get( 'folder' ) is not None and filters['folder'] not in item_folders:
        return False
    return True


def _output_state( item ):
    """present: a censored output is on disk; missing: every one was lost; none: never made."""
    if item['outputs']:
        return 'present'
    return 'missing' if item['outputs_missing'] else 'none'


def _sort_value( item, sort ):
    if sort == 'name':
        return item['name'].casefold()
    return item[sort]
