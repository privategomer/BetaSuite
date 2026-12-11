"""
betautils_runlock.py - one run at a time per library, CLI and app alike.

Two runs over one library write the same outputs, caches and file-hash
memo, and fight over one GPU. betatv, betastare and the engine's jobs
take this lock before they start work; a second one is refused with the
holder named, as the protocol error run.locked {program, pid,
started_at} or as a message on the command line.

HOW. The lock is the operating system's own lock on one file
(betaconst.run_lock_path, in the state folder, or output/ of a 1.x tree):
fcntl.flock on POSIX, msvcrt.locking on Windows. The kernel drops it the
moment the holding process ends, however it ends, so a run killed by the
out-of-memory killer or a power cut never leaves the library locked, and
no pid has to be checked (pids are reused). The descriptor is not
inherited, so an ffmpeg child that outlives its parent does not keep it.
The lock file itself is never deleted: removing it while another process
waits on it would let two runs each lock a different file.

Who holds it is in a small JSON file beside it (HOLDER_SUFFIX), written
after the lock is taken and removed on release. One found when the lock
is free belongs to a run that ended without releasing: the new run says
so (`recovered`). It names the program, pid and start time only, never a
path or a file name.

Stdlib only, so the Windows CI job runs it without the engine's packages.
"""

import json
import os
import time

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

# Exit code of betatv and betastare when another run holds the lock.
EXIT_LOCKED = 3

ERROR_CODE = 'run.locked'
HOLDER_FIELDS = ( 'program', 'pid', 'started_at' )
HOLDER_SUFFIX = '.json'

# A refused run reads the holder this many times, this far apart, since
# the holder writes its record just after taking the lock.
_HOLDER_READS = 10
_HOLDER_READ_GAP_SECONDS = 0.05


def default_path():
    import betaconst
    return betaconst.run_lock_path


def library_paths():
    """
    Every lock file a run on this library takes: betaconst.run_lock_path,
    plus run.lock in the input and output folders wherever they are not
    their OS defaults.

    WHY. Two layouts can share one set of video folders: an OS-layout run
    pointed at a 1.x tree's folders (BETASUITE_INPUT_DIR and
    BETASUITE_OUTPUT_DIR, as the migration suggests) and a run on that
    tree through BETASUITE_DATA_ROOT. Their state folders differ, so the
    state lock alone would let both write the same outputs at once. A
    lock in each non-default media folder makes them meet: under a data
    root the output folder's lock is the tree's output/run.lock itself.
    The default media folder (in app data) gets none: the state lock
    already covers it.
    """
    import betautils_paths as bu_paths
    paths = [ default_path() ]
    plain = { name: value for name, value in os.environ.items()
              if name not in bu_paths.OVERRIDES.values() and name != bu_paths.ENV_VAR }
    defaults = bu_paths.os_dirs( environ=plain )
    for kind in ( 'inputs', 'outputs' ):
        folder = bu_paths.kind_dir( kind )
        if os.path.normcase( os.path.abspath( folder ) ) != os.path.normcase( os.path.abspath( defaults[kind] ) ):
            paths.append( os.path.join( folder, 'run.lock' ) )
    unique, seen = [], set()
    for path in paths:
        key = os.path.normcase( os.path.abspath( path ) )
        if key not in seen:
            seen.add( key )
            unique.append( path )
    return unique


def holder_path( lock_path ):
    return lock_path + HOLDER_SUFFIX


def _try_lock( fd ):
    """True if this descriptor now holds the lock, False if another does."""
    try:
        if os.name == 'nt':
            os.lseek( fd, 0, os.SEEK_SET )
            msvcrt.locking( fd, msvcrt.LK_NBLCK, 1 )
        else:
            fcntl.flock( fd, fcntl.LOCK_EX | fcntl.LOCK_NB )
    except ( BlockingIOError, PermissionError ):
        return False
    except OSError as err:
        # msvcrt reports a held lock as EACCES or EDEADLOCK.
        if os.name == 'nt' and err.errno in ( 13, 36 ):
            return False
        raise
    return True


def _unlock( fd ):
    if os.name == 'nt':
        os.lseek( fd, 0, os.SEEK_SET )
        msvcrt.locking( fd, msvcrt.LK_UNLCK, 1 )
    else:
        fcntl.flock( fd, fcntl.LOCK_UN )


def _empty_holder():
    return { field: None for field in HOLDER_FIELDS }


def read_holder( lock_path ):
    """
    The holder record beside a lock, or None when there is none.

    Fields that are missing or of the wrong type come back as None, so
    a damaged record still names what it can.
    """
    try:
        with open( holder_path( lock_path ), 'r', encoding='utf-8' ) as handle:
            record = json.load( handle )
    except FileNotFoundError:
        return None
    except ( OSError, ValueError ):
        return _empty_holder()
    holder = _empty_holder()
    if isinstance( record, dict ):
        if isinstance( record.get( 'program' ), str ):
            holder['program'] = record['program']
        if isinstance( record.get( 'pid' ), int ) and not isinstance( record.get( 'pid' ), bool ):
            holder['pid'] = record['pid']
        started = record.get( 'started_at' )
        if isinstance( started, ( int, float ) ) and not isinstance( started, bool ):
            holder['started_at'] = started
    return holder


def _read_holder_of_live_lock( lock_path ):
    """The record of a lock someone else holds: retried briefly, since it is written just after locking."""
    for attempt in range( _HOLDER_READS ):
        holder = read_holder( lock_path )
        if holder is not None and holder['pid'] is not None:
            return holder
        if attempt + 1 < _HOLDER_READS:
            time.sleep( _HOLDER_READ_GAP_SECONDS )
    return holder or _empty_holder()


def describe( holder ):
    """'betatv (pid 4242, started 2001-09-17 20:14:41)', with 'unknown' for what the record lacks."""
    holder = holder or _empty_holder()
    started = holder.get( 'started_at' )
    when = ( time.strftime( '%Y-%m-%d %H:%M:%S', time.localtime( started ) )
             if isinstance( started, ( int, float ) ) else 'an unknown time' )
    return "%s (pid %s, started %s)"%( holder.get( 'program' ) or 'an unknown program',
                                      holder.get( 'pid' ) if holder.get( 'pid' ) is not None else 'unknown',
                                      when )


class RunLocked( Exception ):
    """Another run holds the lock. `holder` is its record (fields may be None)."""

    def __init__( self, lock_path, holder ):
        self.lock_path = lock_path
        self.holder = dict( holder )
        super().__init__( ERROR_CODE )

    def error( self ):
        """The protocol error object, {code, params}."""
        import betautils_protocol as bu_proto
        return bu_proto.error( ERROR_CODE, **{ field: self.holder.get( field ) for field in HOLDER_FIELDS } )

    def message( self ):
        """The command line's sentence."""
        return ( "another BetaSuite run is working on this library: %s. Only one run at a time can use "
                 "it (lock %s). Wait for that run to finish or stop it, then run again"%(
                     describe( self.holder ), self.lock_path ) )


class RunLock:
    """A held lock. release() (or leaving a with block) gives it up."""

    def __init__( self, path, fd, record, recovered ):
        self.path = path
        self.record = record
        self.recovered = recovered
        self._fd = fd

    @property
    def held( self ):
        return self._fd is not None

    def release( self ):
        """Remove this run's holder record and unlock. Safe to call twice."""
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            on_disk = read_holder( self.path )
            if on_disk is not None and on_disk.get( 'pid' ) == self.record['pid']:
                try:
                    os.remove( holder_path( self.path ) )
                except FileNotFoundError:
                    pass
        finally:
            try:
                _unlock( fd )
            finally:
                os.close( fd )

    def __enter__( self ):
        return self

    def __exit__( self, *exc ):
        self.release()
        return False


def _write_holder( lock_path, record ):
    target = holder_path( lock_path )
    temporary = '%s.%d.tmp'%( target, os.getpid() )
    with open( temporary, 'w', encoding='utf-8' ) as handle:
        json.dump( record, handle )
    for attempt in range( 5 ):
        try:
            os.replace( temporary, target )
            return
        except PermissionError:
            # Windows: a reader has the old record open for a moment.
            if attempt == 4:
                raise
            time.sleep( 0.05 )


def acquire( program, path=None, clock=time.time, logger=None ):
    """
    Take the run lock or raise RunLocked naming who has it.

    Args:
        program: Who is asking: 'betatv', 'betastare', 'engine', 'migrate'.
        path: The lock file; default betaconst.run_lock_path.
        clock: Epoch seconds, for the record.
        logger: Told when a holder record from a run that ended without
            releasing was found and replaced.

    Returns:
        A RunLock. Its `recovered` is the replaced record, or None.

    Raises:
        RunLocked: another process holds it.
        OSError: the lock file cannot be created or opened.
    """
    path = default_path() if path is None else path
    folder = os.path.dirname( path )
    if folder:
        os.makedirs( folder, exist_ok=True )
    fd = os.open( path, os.O_RDWR | os.O_CREAT, 0o600 )
    try:
        if not _try_lock( fd ):
            raise RunLocked( path, _read_holder_of_live_lock( path ) )
        recovered = read_holder( path )
        record = { 'program': program, 'pid': os.getpid(), 'started_at': clock() }
        _write_holder( path, record )
    except BaseException:
        os.close( fd )
        raise
    if recovered is not None and logger is not None:
        logger.warning( "the run lock was left by %s, which ended without releasing it; taken over"%(
            describe( recovered ), ) )
    return RunLock( path, fd, record, recovered )


class LibraryLock:
    """The locks of library_paths(), held together. release() gives them all up."""

    def __init__( self, locks, admission=None ):
        self.locks = locks
        self.admission = admission
        self.path = locks[0].path
        self.recovered = next( ( lock.recovered for lock in locks if lock.recovered is not None ), None )

    @property
    def held( self ):
        return any( lock.held for lock in self.locks )

    def release( self ):
        try:
            for lock in reversed( self.locks ):
                lock.release()
        finally:
            if self.admission is not None:
                self.admission.release()

    def __enter__( self ):
        return self

    def __exit__( self, *exc ):
        self.release()
        return False


def acquire_library( program, paths=None, clock=time.time, logger=None, *, allow_pending=False ):
    """
    Take every lock of this library (library_paths()) or none of them.

    Raises:
        RunLocked: another process holds one; those already taken are
            given back first.
    """
    taken = []
    admission = None
    try:
        if paths is None:
            admission = acquire_profile()
        for path in ( library_paths() if paths is None else paths ):
            taken.append( acquire( program, path=path, clock=clock, logger=logger ) )
        if not allow_pending:
            import betautils_upgrade_state
            if betautils_upgrade_state.blocks_writes():
                raise RunLocked( taken[0].path, {'program': 'installer or offline recovery'} )
    except BaseException:
        for lock in reversed( taken ):
            lock.release()
        if admission is not None:
            admission.release()
        raise
    return LibraryLock( taken, admission )


def acquire_profile():
    import sys
    import betautils_paths

    if sys.platform not in ('linux', 'win32') or betautils_paths.data_root() is not None:
        return None
    import betautils_catalog_store
    import betautils_profile_lock

    try:
        return betautils_profile_lock.acquire()
    except betautils_catalog_store.CatalogError:
        raise RunLocked(
            betautils_profile_lock.writer_directory() / 'profile.lock', {'program': 'uninstall'}
        ) from None


def run_profile_writer( main, *, locked_exit=EXIT_LOCKED ):
    """Enter before startup writes any logs or stats, and release on exit."""
    import sys
    from contextlib import nullcontext

    try:
        admission = acquire_profile()
    except (OSError, RunLocked) as error:
        message = error.message() if isinstance(error, RunLocked) else f'Cannot open the BetaSuite profile: {error}'
        print(message, file=sys.stderr)
        return locked_exit
    with admission or nullcontext():
        return main()


def library_held():
    """
    True while any run holds this library's lock: a command-line run, or
    the engine's own job queue.

    For a check made often (the catalog's scanner, before it reads a
    file whole): it looks for the holder record first and probes the
    lock only when one is there. A probe takes the lock for an instant,
    so probing on every check could make a run that starts in that
    instant see the library as locked; a holder writes its record just
    after taking the lock and removes it on release, so with no record
    there is nobody to find.
    """
    for path in library_paths():
        if os.path.exists( holder_path( path ) ) and probe( path ) is not None:
            return True
    return False


def probe( path=None ):
    """
    Who holds the lock right now, without taking it or creating anything.

    Returns:
        The holder record (fields may be None), or None when the lock is
        free or has never been made.
    """
    path = default_path() if path is None else path
    try:
        # Read-only: probing another tree (a 1.x one being migrated) must not
        # open anything in it for writing. Both locks accept such a descriptor.
        fd = os.open( path, os.O_RDONLY )
    except FileNotFoundError:
        return None
    try:
        if not _try_lock( fd ):
            return _read_holder_of_live_lock( path )
        _unlock( fd )
        return None
    finally:
        os.close( fd )
