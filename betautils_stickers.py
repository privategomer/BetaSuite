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

import hashlib
import os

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
    image = cv2.imdecode( np.frombuffer( data, dtype=np.uint8 ), cv2.IMREAD_UNCHANGED )
    if image is None:
        return None
    return int( image.shape[1] ), int( image.shape[0] )


def _place( data, path ):
    """Write data at path through a temporary file, so it appears whole or not at all."""
    part = path + PART_SUFFIX
    with open( part, 'wb' ) as handle:
        handle.write( data )
        handle.flush()
        os.fsync( handle.fileno() )
    os.replace( part, path )


class Library:
    """The sticker library: files in folder, records in the catalog store."""

    def __init__( self, store, folder=None, clock=None ):
        self.store = store
        self.folder = folder or default_folder()
        self.clock = clock or store.clock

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
                out.append( path )
        return out

    # --- changing ----------------------------------------------------------

    def _check_label( self, label ):
        if label not in _labels():
            raise bu_store.CatalogError( 'sticker.unknown_label', label=label )

    def import_file( self, path, move=False, labels=() ):
        """
        Bring one image in, tagged for labels. The same picture already in
        the library is not copied again; its tags are added to. Returns the
        sticker with 'new': whether it was added now.
        """
        for label in labels:
            self._check_label( label )
        ext = os.path.splitext( path )[1].lower()
        if ext not in IMAGE_EXTENSIONS:
            raise bu_store.CatalogError( 'sticker.not_an_image', name=os.path.basename( path ) )
        try:
            with open( path, 'rb' ) as handle:
                data = handle.read()
        except OSError as err:
            raise bu_store.CatalogError( 'sticker.unreadable', name=os.path.basename( path ) ) from err
        digest = hashlib.sha256( data ).hexdigest()
        new = not self.store.read( 'SELECT 1 FROM stickers WHERE hash = ?', ( digest, ) )
        if new:
            size = _decode_size( data )
            if size is None:
                raise bu_store.CatalogError( 'sticker.not_an_image', name=os.path.basename( path ) )
            name = digest[:FILE_HASH_CHARS] + ext
            os.makedirs( self.folder, exist_ok=True )
            _place( data, os.path.join( self.folder, name ) )
            with self.store.write() as db:
                db.execute( 'INSERT INTO stickers ( hash, file, name, width, height, added ) VALUES ( ?, ?, ?, ?, ?, ? )',
                            ( digest, name, os.path.basename( path ), size[0], size[1], self.clock() ) )
        with self.store.write() as db:
            for label in labels:
                db.execute( 'INSERT OR IGNORE INTO sticker_tags ( hash, label ) VALUES ( ?, ? )', ( digest, label ) )
        row = self.sticker( digest )
        if move and os.path.abspath( path ) != os.path.abspath( row['path'] ):
            os.remove( path )
        return dict( row, new=new )

    def tag( self, digest, label ):
        self._check_label( label )
        self.sticker( digest )
        with self.store.write() as db:
            db.execute( 'INSERT OR IGNORE INTO sticker_tags ( hash, label ) VALUES ( ?, ? )', ( digest, label ) )
        return self.sticker( digest )

    def untag( self, digest, label ):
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

    def migrate( self, folders=None ):
        """
        Copy every image in the old sticker folders (default: old_folders())
        into the library, tagged by each folder's name. Never moves or
        deletes anything. Returns { imported, already, failed,
        folders: [ { path, labels, files } ] }.
        """
        report = { 'imported': 0, 'already': 0, 'failed': [], 'folders': [] }
        for folder in ( self.old_folders() if folders is None else folders ):
            labels = folder_labels( os.path.basename( os.path.normpath( folder ) ) )
            names = sorted( name for name in os.listdir( folder ) if _is_image_name( name ) ) \
                if os.path.isdir( folder ) else []
            report['folders'].append( { 'path': folder, 'labels': labels, 'files': len( names ) } )
            for name in names:
                try:
                    added = self.import_file( os.path.join( folder, name ), labels=labels )
                except bu_store.CatalogError as err:
                    report['failed'].append( { 'path': os.path.join( folder, name ), 'code': err.code } )
                    continue
                report['imported' if added['new'] else 'already'] += 1
        return report
