"""Bounded append streams. Only the active file and its .1/.2 siblings are owned."""

from collections import deque
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import stat
import tempfile

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class _Overlapped( ctypes.Structure ):
        _fields_ = [ ( 'Internal', ctypes.c_void_p ), ( 'InternalHigh', ctypes.c_void_p ),
                     ( 'Offset', wintypes.DWORD ), ( 'OffsetHigh', wintypes.DWORD ),
                     ( 'hEvent', wintypes.HANDLE ) ]

    _kernel32 = ctypes.WinDLL( 'kernel32', use_last_error=True )
    _lock_file = _kernel32.LockFileEx
    _lock_file.argtypes = [ wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                            wintypes.DWORD, wintypes.DWORD, ctypes.POINTER( _Overlapped ) ]
    _lock_file.restype = wintypes.BOOL
    _LOCKFILE_EXCLUSIVE_LOCK = 0x2
else:
    import fcntl


FILE_BYTES = 10 * 1024 * 1024
ARCHIVES = 2                     # Including active, at most 30 MiB per stream.
LOCK_NAME = '.betasuite-retention.lock'


@contextmanager
def directory_lock( directory, *, reading=False ):
    """The lock inode must outlive rotations and clear-history operations."""
    path = Path( directory ) / LOCK_NAME
    try:
        fd = os.open( path, os.O_RDWR | os.O_CREAT, 0o600 )
    except OSError as error:
        if not reading or error.errno not in ( errno.ENOENT, errno.EACCES, errno.EROFS, errno.ENOSPC ):
            raise
        try:
            fd = os.open( path, os.O_RDONLY )
        except FileNotFoundError:
            # A legacy export on read-only media has no writer or lock.
            yield
            return
    try:
        if os.name == 'nt':
            # Use a blocking kernel lock. LK_LOCK sleeps for a full second
            # on contention, even if the shell releases the lock immediately.
            operation = _Overlapped()
            if not _lock_file( msvcrt.get_osfhandle( fd ), _LOCKFILE_EXCLUSIVE_LOCK,
                               0, 1, 0, ctypes.byref( operation ) ):
                raise ctypes.WinError( ctypes.get_last_error() )
        else:
            fcntl.flock( fd, fcntl.LOCK_EX )
        yield
    finally:
        # Closing releases the OS lock even after an interrupted write.
        os.close( fd )


def _segment( path, index ):
    return path.with_name( f'{path.name}.{index}' ) if index else path


def _size( path ):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG( info.st_mode ):
        raise OSError( errno.EINVAL, 'retention segment must be a regular file', path )
    return info.st_size


def _newest_rows( handle ):
    """Repair legacy JSONL with bounded memory, even if a single old row is huge."""
    rows = deque()
    size = 0
    while line := handle.readline( FILE_BYTES + 1 ):
        if len( line ) > FILE_BYTES:
            while line and not line.endswith( b'\n' ):
                line = handle.readline( FILE_BYTES + 1 )
            continue
        if not line.endswith( b'\n' ):
            try:
                json.loads( line )
            except ValueError:
                break
            line += b'\n'
            if len( line ) > FILE_BYTES:
                break
        while size + len( line ) > FILE_BYTES:
            size -= len( rows.popleft() )
        rows.append( line )
        size += len( line )
    return rows


def _normalize( path, size, jsonl ):
    if not size or ( not jsonl and size <= FILE_BYTES ):
        return size
    with path.open( 'rb' ) as handle:
        if jsonl:
            if size <= FILE_BYTES:
                handle.seek( -1, os.SEEK_END )
                if handle.read( 1 ) == b'\n':
                    return size
                handle.seek( 0 )
            kept = _newest_rows( handle )
        else:
            handle.seek( -FILE_BYTES - 1, os.SEEK_END )
            previous, data = handle.read( 1 ), handle.read()
            if previous != b'\n' and b'\n' in data[:-1]:
                data = data.split( b'\n', 1 )[1]
            # A single oversized legacy message can start inside a UTF-8 sequence.
            start = 0
            while start < len( data ) and data[start] & 0xC0 == 0x80:
                start += 1
            kept = ( data[start:], )
    # Replace only after the retained data is written. An ENOSPC leaves the
    # source intact, so freeing the reserve or retrying later can repair it.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile( dir=path.parent, prefix='.retention-', delete=False ) as out:
            temporary = Path( out.name )
            out.writelines( kept )
        os.chmod( temporary, stat.S_IMODE( path.stat().st_mode ) )
        os.replace( temporary, path )
    finally:
        if temporary is not None:
            temporary.unlink( missing_ok=True )
    return sum( map( len, kept ) )


def prepare( path, *, jsonl=False, incoming=0, startup=False ):
    """Normalize and make room. Caller holds directory_lock through the append."""
    if path.name == LOCK_NAME:
        raise OSError( errno.EINVAL, 'stream path is reserved for the retention lock', path )
    for index in range( ARCHIVES, 0, -1 ):
        segment = _segment( path, index )
        size = _size( segment )
        if startup or ( size is not None and size > FILE_BYTES ):
            _normalize( segment, size, jsonl )
    active_size = _normalize( path, _size( path ), jsonl )
    if active_size is not None and active_size + incoming > FILE_BYTES:
        # Move oldest first. If interrupted, the surviving segments still
        # read in order through a gap and the active file is moved last.
        for index in range( ARCHIVES - 1, -1, -1 ):
            source = _segment( path, index )
            if _size( source ) is not None:
                os.replace( source, _segment( path, index + 1 ) )


def retained_lines( path ):
    """Read a consistent view, including archives left by an interrupted rotation."""
    path = Path( path )
    with directory_lock( path.parent, reading=True ):
        found = False
        for index in range( ARCHIVES, -1, -1 ):
            try:
                handle = _segment( path, index ).open( encoding='utf-8', errors='replace' )
            except FileNotFoundError:
                continue
            found = True
            with handle:
                yield from handle
        if not found:
            raise FileNotFoundError( errno.ENOENT, os.strerror( errno.ENOENT ), path )
