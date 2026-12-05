"""
betautils_stickers.py - the sticker library: the user's own sticker
images, each kept once in the data folder and tagged for the labels it
may cover.

A sticker is known by the SHA-256 of its file. Its file is stored flat
as <first 16 hex of the hash>.<ext> in kind_dir('data')/stickers, and
the catalog (tables stickers and sticker_tags, schema step 6) keeps the
name it came with, its size in pixels, when it was added and its tags.
The same picture imported twice is one sticker; a rename changes
nothing a render depends on.

Import copies by default. move=True removes the user's file, and only
once the copy is in place and recorded. Every copy goes through a
temporary file and os.replace, so a half-written sticker is never seen.

Before the library, a sticker style named a folder of PNGs ('dir'), one
folder per look, usually as sub-folders of the stickers folder. migrate
brings those in: every image copied (never moved), duplicates merged by
hash, each tagged by its folder's name (ALIASES, or a label's own name).
A folder named nothing it knows is imported untagged. A second run
copies nothing. The old folders are left as they are.

Analogy: a photo library that files every print once by its content and
lets the same print sit in several albums (labels), instead of keeping a
copy in each album's shoebox.
"""

import functools
import hashlib
import os
import pathlib
import shutil
import sqlite3
import tempfile

import betautils_catalog_store as bu_store
import betautils_paths as bu_paths

FOLDER_NAME = 'stickers'
IMAGE_EXTENSIONS = ( '.png', '.webp' )
FILE_HASH_CHARS = 16
PART_SUFFIX = '.part'

# Old sticker folder names and the labels their stickers were for.
ALIASES = {
    'breasts': ( 'exposed_breast', ),
    'breast': ( 'exposed_breast', ),
    'vulva': ( 'exposed_vulva', ),
    'vulvas': ( 'exposed_vulva', ),
}


def default_folder():
    return os.path.join( bu_paths.kind_dir( 'data' ), FOLDER_NAME )


# ---------------------------------------------------------------------------
# What a render reads: the stickers tagged for a label
# ---------------------------------------------------------------------------
# A sticker style with neither 'dir' nor 'images' is "the stickers tagged
# for this label". The render path reads the tags through a read-only
# connection (no catalog lock, nothing written), so the CLI and the
# engine's render workers can ask while the app holds the catalog. Cached
# on the catalog file's state, so a tag change is seen at once. Asset hashes are checked again when their
# file metadata changes.

LIBRARY_KEY = 'library'

_tagged_cache = {}


def is_library_style( style ):
    return isinstance( style, dict ) and style.get( 'type' ) == 'sticker' \
        and 'dir' not in style and 'images' not in style


def _catalog_stamp( path ):
    stamp = []
    for one in ( path, path + '-wal' ):
        try:
            info = os.stat( one )
        except OSError:
            stamp.append( None )
            continue
        stamp.append( ( info.st_mtime_ns, info.st_size ) )
    return None if stamp[0] is None else tuple( stamp )


@functools.lru_cache( maxsize=512 )
def _file_matches( path, digest, stamp ):
    try:
        with open( path, 'rb' ) as handle:
            return hashlib.sha256( handle.read() ).hexdigest() == digest
    except OSError:
        return False


def _stored_image_matches( path, digest ):
    try:
        info = os.stat( path )
    except OSError:
        return False
    return _file_matches( path, digest, ( info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino ) )


def tagged_files( label, catalog_path=None, folder=None ):
    """Return usable (full hash, stored filename) pairs in hash order."""
    path = catalog_path or bu_store.default_path()
    folder = folder or default_folder()
    stamp = _catalog_stamp( path )
    if stamp is None:
        return []
    key = ( path, label )
    cached = _tagged_cache.get( key )
    if cached is None or cached[0] != stamp:
        try:
            db = sqlite3.connect( pathlib.Path( os.path.abspath( path ) ).as_uri() + '?mode=ro', uri=True,
                                  timeout=bu_store.BUSY_TIMEOUT_SECONDS )
            try:
                rows = db.execute( 'SELECT s.hash, s.file FROM stickers s JOIN sticker_tags t ON t.hash = s.hash'
                                   ' WHERE t.label = ? ORDER BY s.hash', ( label, ) ).fetchall()
            finally:
                db.close()
        except sqlite3.Error:
            return []
        _tagged_cache[key] = ( stamp, rows )
    else:
        rows = cached[1]
    return [ ( digest, name ) for digest, name in rows
             if _stored_image_matches( os.path.join( folder, name ), digest ) ]


def style_identity( style ):
    """Key a library style by content while retaining its other parameters."""
    if isinstance( style, list ):
        return [ style_identity( one ) for one in style ]
    if isinstance( style, dict ) and LIBRARY_KEY in style:
        return dict( style, **{ LIBRARY_KEY: [ digest for digest, _ in style[LIBRARY_KEY] ] } )
    return style


def has_resolved_library( style ):
    if isinstance( style, list ):
        return any( has_resolved_library( one ) for one in style )
    return isinstance( style, dict ) and LIBRARY_KEY in style


def with_library( style, label ):
    """
    The censor_style value with each library sticker style given the files
    it draws from (LIBRARY_KEY). Other styles, and 'dir' or 'images'
    stickers, are returned as they are, so their censor key is unchanged.
    """
    if isinstance( style, list ):
        return [ with_library( one, label ) for one in style ]
    if is_library_style( style ):
        return dict( style, **{ LIBRARY_KEY: tagged_files( label ) } )
    return style


def without_library( style ):
    """with_library undone: the censor_style value as configured."""
    if isinstance( style, list ):
        return [ without_library( one ) for one in style ]
    if isinstance( style, dict ) and LIBRARY_KEY in style:
        return { key: value for key, value in style.items() if key != LIBRARY_KEY }
    return style


def labels_with_stickers( catalog_path=None ):
    """Labels at least one sticker is tagged for, sorted."""
    import betautils_labels as bu_labels
    return sorted( label for label in bu_labels.LABELS if tagged_files( label, catalog_path ) )


def _labels():
    import betautils_labels as bu_labels
    return bu_labels.LABELS


def _is_image_name( name ):
    return os.path.splitext( name )[1].lower() in IMAGE_EXTENSIONS


def folder_labels( name ):
    """The labels an old sticker folder's name stands for: an alias, a label's own name, or none."""
    key = name.strip().lower()
    if key in ALIASES:
        return list( ALIASES[key] )
    return [ key ] if key in _labels() else []


def _decode_size( data ):
    """( width, height ) of image bytes, or None when they are not an image cv2 reads."""
    import cv2
    import numpy as np
    if not data:
        return None
    image = cv2.imdecode( np.frombuffer( data, dtype=np.uint8 ), cv2.IMREAD_UNCHANGED )
    if image is None:
        return None
    return int( image.shape[1] ), int( image.shape[0] )


def _read_image( path ):
    name = os.path.basename( path )
    ext = os.path.splitext( name )[1].lower()
    if ext not in IMAGE_EXTENSIONS:
        raise bu_store.CatalogError( 'sticker.not_an_image', name=name )
    try:
        with open( path, 'rb' ) as handle:
            data = handle.read()
    except OSError as err:
        raise bu_store.CatalogError( 'sticker.unreadable', name=name ) from err
    png = ext == '.png' and data.startswith( b'\x89PNG\r\n\x1a\n' )
    webp = ext == '.webp' and data.startswith( b'RIFF' ) and data[8:12] == b'WEBP'
    if not ( png or webp ):
        raise bu_store.CatalogError( 'sticker.not_an_image', name=name )
    return data, ext


def _place( data, path ):
    """Write data at path through a temporary file, so it appears whole or not at all."""
    fd, part = tempfile.mkstemp( dir=os.path.dirname( path ), suffix=PART_SUFFIX )
    try:
        with os.fdopen( fd, 'wb' ) as handle:
            handle.write( data )
            handle.flush()
            os.fsync( handle.fileno() )
        os.replace( part, path )
    finally:
        if os.path.exists( part ):
            os.remove( part )


class Library:
    """The sticker library: files in folder, records in the catalog store."""

    def __init__( self, store, folder=None, clock=None ):
        self.store = store
        self.folder = folder or default_folder()
        self.clock = clock or store.clock
        # Each migrated folder's sticker hashes, from the last migrate.
        self.hashes_by_folder = {}

    # --- reading -----------------------------------------------------------

    def path_of( self, row ):
        return os.path.join( self.folder, row['file'] )

    def _out( self, row, tags ):
        return { 'hash': row['hash'], 'name': row['name'], 'file': row['file'], 'path': self.path_of( row ),
                 'width': row['width'], 'height': row['height'], 'added': row['added'],
                 'labels': sorted( tags.get( row['hash'], () ) ) }

    def _tags( self ):
        tags = {}
        for row in self.store.read( 'SELECT hash, label FROM sticker_tags' ):
            tags.setdefault( row['hash'], [] ).append( row['label'] )
        return tags

    def list( self, label=None ):
        """Every sticker, oldest first, or those tagged for label."""
        if label is None:
            rows = self.store.read( 'SELECT * FROM stickers ORDER BY added, hash' )
        else:
            rows = self.store.read( 'SELECT s.* FROM stickers s JOIN sticker_tags t ON t.hash = s.hash'
                                    ' WHERE t.label = ? ORDER BY s.added, s.hash', ( label, ) )
        tags = self._tags()
        return [ self._out( row, tags ) for row in rows ]

    def sticker( self, digest ):
        rows = self.store.read( 'SELECT * FROM stickers WHERE hash = ?', ( digest, ) )
        if not rows:
            raise bu_store.CatalogError( 'sticker.no_such_sticker', hash=digest )
        return self._out( rows[0], self._tags() )

    def tagged( self, label ):
        """[ ( hash, path ) ] of the stickers tagged for label whose file is there, by hash."""
        rows = self.store.read( 'SELECT s.hash, s.file FROM stickers s JOIN sticker_tags t ON t.hash = s.hash'
                                ' WHERE t.label = ? ORDER BY s.hash', ( label, ) )
        out = []
        for row in rows:
            path = self.path_of( row )
            if os.path.isfile( path ):
                out.append( ( row['hash'], path ) )
        return out

    def old_folders( self ):
        """Sub-folders of the sticker folder that hold images: stickers from before the library."""
        if not os.path.isdir( self.folder ):
            return []
        out = []
        for name in sorted( os.listdir( self.folder ) ):
            path = os.path.join( self.folder, name )
            if os.path.isdir( path ) and any( _is_image_name( item ) for item in os.listdir( path ) ):
                out.append( os.path.normpath( path ) )
        return out

    # --- changing ----------------------------------------------------------

    def _check_label( self, label ):
        if label not in _labels():
            raise bu_store.CatalogError( 'sticker.unknown_label', label=label )

    def import_file( self, path, move=False, labels=() ):
        """Store an image once by content and add its labels."""
        for label in labels:
            self._check_label( label )
        data, ext = _read_image( path )
        digest = hashlib.sha256( data ).hexdigest()
        with self.store.write() as db:
            existing = db.execute( 'SELECT file FROM stickers WHERE hash = ?', ( digest, ) ).fetchone()
            new = existing is None
            name = digest[:FILE_HASH_CHARS] + ext if new else existing['file']
            destination = os.path.join( self.folder, name )
            if new:
                size = _decode_size( data )
                if size is None:
                    raise bu_store.CatalogError( 'sticker.not_an_image', name=os.path.basename( path ) )
                if db.execute( 'SELECT 1 FROM stickers WHERE file = ?', ( name, ) ).fetchone():
                    name = digest + ext
                    destination = os.path.join( self.folder, name )
                db.execute( 'INSERT INTO stickers ( hash, file, name, width, height, added ) VALUES ( ?, ?, ?, ?, ?, ? )',
                            ( digest, name, os.path.basename( path ), size[0], size[1], self.clock() ) )
            if new or not _stored_image_matches( destination, digest ):
                os.makedirs( self.folder, exist_ok=True )
                _place( data, destination )
            for label in labels:
                db.execute( 'INSERT OR IGNORE INTO sticker_tags ( hash, label ) VALUES ( ?, ? )', ( digest, label ) )
        row = self.sticker( digest )
        if move and os.path.realpath( path ) != os.path.realpath( destination ):
            os.remove( path )
        return dict( row, new=new )

    def tag( self, digest, label ):
        self._check_label( label )
        self.sticker( digest )
        with self.store.write() as db:
            db.execute( 'INSERT OR IGNORE INTO sticker_tags ( hash, label ) VALUES ( ?, ? )', ( digest, label ) )
        return self.sticker( digest )

    def untag( self, digest, label ):
        self._check_label( label )
        self.sticker( digest )
        with self.store.write() as db:
            db.execute( 'DELETE FROM sticker_tags WHERE hash = ? AND label = ?', ( digest, label ) )
        return self.sticker( digest )

    def remove( self, digest ):
        """Forget a sticker and delete its stored file (never the file it was imported from)."""
        row = self.sticker( digest )
        with self.store.write() as db:
            db.execute( 'DELETE FROM stickers WHERE hash = ?', ( digest, ) )
        try:
            os.remove( row['path'] )
        except FileNotFoundError:
            pass
        return row

    def migrate( self, folders=None, dry_run=False ):
        """Copy old folder images or report the same changes without writing."""
        report = { 'imported': 0, 'already': 0, 'failed': [], 'folders': [] }
        self.hashes_by_folder = {}
        known = { row['hash'] for row in self.list() } if dry_run else set()
        for folder in ( self.old_folders() if folders is None else folders ):
            labels = folder_labels( os.path.basename( folder ) )
            try:
                names = sorted( name for name in os.listdir( folder ) if _is_image_name( name ) )
            except OSError:
                report['failed'].append( { 'path': folder, 'code': 'sticker.unreadable' } )
                continue
            report['folders'].append( { 'path': folder, 'labels': labels, 'files': len( names ) } )
            hashes = []
            failed = False
            for name in names:
                path = os.path.join( folder, name )
                try:
                    if dry_run:
                        data, _ = _read_image( path )
                        digest = hashlib.sha256( data ).hexdigest()
                        new = digest not in known
                        if new and _decode_size( data ) is None:
                            raise bu_store.CatalogError( 'sticker.not_an_image', name=name )
                        known.add( digest )
                    else:
                        added = self.import_file( path, labels=labels )
                        digest, new = added['hash'], added['new']
                except ( bu_store.CatalogError, OSError ) as err:
                    code = err.code if isinstance( err, bu_store.CatalogError ) else 'sticker.io_failed'
                    report['failed'].append( { 'path': path, 'code': code } )
                    failed = True
                    continue
                hashes.append( digest )
                report['imported' if new else 'already'] += 1
            if not failed and hashes:
                self.hashes_by_folder[folder] = hashes
        return report


# ---------------------------------------------------------------------------
# The local config's folder styles, brought over to the library
# ---------------------------------------------------------------------------
# Where a censor style can name a sticker folder per label. A style there
# with 'dir' becomes the tag form once its folder is in the library and
# its stickers are tagged for that label, so it draws from the same set.
# default_censor_style has no label to tag for, so it is left as it is.

def _style_places( evaluation ):
    """Find per-label style values with a local assignment."""
    for prefix in ( ( 'item_overrides', ), ( 'reverse', 'censor', 'overrides' ) ):
        block = evaluation.local_values
        for part in prefix:
            block = block.get( part, {} ) if isinstance( block, dict ) else {}
        for label, entry in ( block or {} ).items():
            if label not in _labels() or not isinstance( entry, dict ) or 'censor_style' not in entry:
                continue
            path = prefix + ( label, 'censor_style' )
            if any( path[:len( applied )] == applied for applied in evaluation.loaded.applied ):
                yield path, label, entry['censor_style']


def _folder_styles( value ):
    return [ one for one in ( value if isinstance( value, list ) else [ value ] )
             if isinstance( one, dict ) and one.get( 'type' ) == 'sticker'
             and one.get( 'dir' ) and 'images' not in one ]


def _resolved_dir( style ):
    return os.path.abspath( bu_paths.resolve( style['dir'] ) )


def migrate_all( library, config_store, dry_run=False ):
    """Copy legacy stickers and convert complete, local per-label styles."""
    text = config_store.text()
    evaluation = config_store.evaluate( text )
    places = list( _style_places( evaluation ) )
    folders = set( library.old_folders() )
    folders.update( _resolved_dir( one ) for _, _, value in places for one in _folder_styles( value ) )
    report = library.migrate( sorted( folders ), dry_run=dry_run )
    report.update( config=[], backup=None )
    updates = {}
    tags = set()
    for path, label, value in places:
        named = _folder_styles( value )
        if not named:
            continue
        dirs = { _resolved_dir( one ) for one in named }
        if not dirs <= library.hashes_by_folder.keys():
            continue
        for folder in dirs:
            tags.update( ( digest, label ) for digest in library.hashes_by_folder[folder] )
        converted = [ { key: item for key, item in one.items() if key != 'dir' } if one in named else one
                      for one in ( value if isinstance( value, list ) else [ value ] ) ]
        updates[path] = converted if isinstance( value, list ) else converted[0]
        report['config'].append( { 'path': '.'.join( path ), 'label': label, 'dirs': sorted( dirs ) } )

    if updates and not dry_run:
        if config_store.text() != text:
            raise bu_store.CatalogError( 'sticker.config_refused', problems=1 )
        evaluation, _, _ = config_store.edit( updates, dry_run=True )
        if not evaluation.ok:
            raise bu_store.CatalogError( 'sticker.config_refused', problems=len( evaluation.errors ) )
        with library.store.write() as db:
            db.executemany( 'INSERT OR IGNORE INTO sticker_tags ( hash, label ) VALUES ( ?, ? )', sorted( tags ) )
        with tempfile.NamedTemporaryFile(
                                          dir=os.path.dirname( os.path.abspath( config_store.path ) ),
                                          prefix=os.path.basename( config_store.path ) + '.before-stickers.',
                                          suffix='.bak', delete=False ) as backup:
            report['backup'] = backup.name
        shutil.copy2( config_store.path, report['backup'] )
        evaluation, _, written = config_store.edit( updates )
        if not evaluation.ok or not written:
            raise bu_store.CatalogError( 'sticker.config_refused', problems=len( evaluation.errors ) )
    return report
