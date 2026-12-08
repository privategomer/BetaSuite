"""
betautils_log.py - Logging, progress reporting, and structured run stats.

Three responsibilities, all shared by every entry point:

  1. get_logger()      one lazily-configured 'betasuite' logger, writing
                       to a file at `log_level` and to the console at
                       `console_level`, independently settable.
  2. progress()        a throttled progress reporter, so a per-frame
                       loop cannot flood the log with one line per frame
                       (see ProgressReporter).
  3. write_stats()     one JSON-Lines record per processed file, for
                       after-the-fact analysis of real runs.

Level vocabulary is trace / debug / info / warn / error, defaulting to
info. TRACE is a BetaSuite addition below DEBUG, for per-frame and
per-box detail that would drown a debug log.

Everything a run prints goes through this module. Bare print() in the
pipeline is a bug: it bypasses the level filter, bypasses the log file,
and (in the per-frame case) produced 16KB of carriage-return spam per
video in the earlier logs.
"""

import errno
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time

import betaconfig
import betautils_paths as bu_paths
import betautils_retention as retention


# --- Level vocabulary -------------------------------------------------------

TRACE = 5
logging.addLevelName( TRACE, 'TRACE' )

LEVEL_NAMES = {
    'trace': TRACE,
    'debug': logging.DEBUG,
    'info':  logging.INFO,
    'warn':  logging.WARNING,
    'error': logging.ERROR,
}

DEFAULT_LOG_PATH = bu_paths.resolve( '../output/logs/betasuite.log' )
DEFAULT_STATS_PATH = bu_paths.resolve( '../output/stats/betasuite_stats.jsonl' )


def configured_log_path():
    """betaconfig.log_path (or the default), where it really is on disk."""
    return bu_paths.resolve( getattr( betaconfig, 'log_path', None ) or DEFAULT_LOG_PATH )


def configured_stats_path():
    """betaconfig.stats_path (or the default), where it really is on disk."""
    return bu_paths.resolve( getattr( betaconfig, 'stats_path', None ) or DEFAULT_STATS_PATH )


_REPO_DIR = os.path.dirname( os.path.abspath( __file__ ) )


def log_data_layout( logger, repo_dir=_REPO_DIR ):
    """
    At run start: which layout the data is in, at debug, and a warning
    when a 1.x tree beside the code is not being read
    (betautils_paths.legacy_tree_hint).
    """
    try:
        root = bu_paths.data_root()
        if root is not None:
            logger.debug( "data: the 1.x layout under %s (%s)"%( root, bu_paths.ENV_VAR ) )
        else:
            logger.debug( "data: OS folders by kind, %s"%( ', '.join(
                '%s %s'%( kind, bu_paths.kind_dir( kind ) ) for kind in bu_paths.KINDS ), ) )
    except bu_paths.PathsError as err:
        logger.debug( "data: %s"%( err, ) )
    hint = bu_paths.legacy_tree_hint( repo_dir )
    if hint:
        logger.warning( hint )

_logger = None
_logger_lock = threading.Lock()


def resolve_level( level_name, default=logging.INFO ):
    """
    Translate a betaconfig.py / CLI level string into a logging constant.

    Args:
        level_name: One of LEVEL_NAMES' keys (case-insensitive).
        default: Returned when level_name is not recognised.

    Returns:
        A logging level int.
    """
    if not isinstance( level_name, str ):
        return default
    return LEVEL_NAMES.get( level_name.strip().lower(), default )


class _BetaLogger( logging.Logger ):
    """A Logger that also understands trace()."""

    def trace( self, msg, *args, **kwargs ):
        if self.isEnabledFor( TRACE ):
            self._log( TRACE, msg, args, **kwargs )


FILE_FORMAT = '%(asctime)s [%(levelname)-5s] %(message)s'
CONSOLE_FORMAT = '%(message)s'


def _trace_capable( name ):
    """
    logging.getLogger( name ) as a _BetaLogger, whoever created it first.

    Pipeline code calls logger.trace(). A tool that built its own plain
    logging.Logger and handed it to the render path got AttributeError on
    every chunk (suppression_ab), so every logger in the
    project comes from here.
    """
    logger = logging.getLogger( name )
    if not isinstance( logger, _BetaLogger ):
        # A subclass adding one method: retyping in place keeps every
        # reference, handler and level the logger already had.
        logger.__class__ = _BetaLogger
    return logger


# --- Console color ----------------------------------------------------------

COLOR_MODES = ( 'auto', 'always', 'never' )

_RESET = '\033[0m'

# Each palette maps a role to an SGR code. Roles: start/done/detail/skipped/
# failed (a file's life), warn/error/quiet (by log level), and one per phase
# of a run. 'deuteranopia' (also served to protanopia, which shares its
# red-green confusion) never uses red against green: its hues are an
# Okabe-Ito blue, sky, bluish-green, purple and vermillion, picked so no two
# phases collapse into each other under a deuteranopia/protanopia simulation,
# and failures and errors carry reverse video, so they do not rely on hue.
# 'monochrome' uses weight alone (bold, dim, underline, reverse).
PALETTES = {
    'standard': {
        'start': '1;4;36', 'done': '1;32', 'detail': '32', 'skipped': '2',
        'failed': '1;31', 'warn': '33', 'error': '31', 'quiet': '2',
        'detect': '34', 'structure': '35', 'render': '36',
        'reverse': '38;5;208', 'prep': '90',
    },
    'deuteranopia': {
        'start': '1;4', 'done': '1;38;5;79', 'detail': '38;5;79', 'skipped': '2',
        'failed': '1;7;38;5;202', 'warn': '1;38;5;227', 'error': '1;7;38;5;202', 'quiet': '2',
        'detect': '38;5;33', 'structure': '38;5;133', 'render': '38;5;79',
        'reverse': '38;5;202', 'prep': '38;5;153',
    },
    'monochrome': {
        'start': '1;4', 'done': '1', 'detail': '', 'skipped': '2',
        'failed': '1;7', 'warn': '1', 'error': '1;7', 'quiet': '2',
        'detect': '', 'structure': '', 'render': '', 'reverse': '', 'prep': '2',
    },
}
PALETTES['protanopia'] = PALETTES['deuteranopia']
PALETTE_NAMES = tuple( PALETTES )

# betatv logs one line at the start and one at the end of every file,
# "processing 3/53: name" and "done 3/53: name  detect=...": the label
# is what tells them from any other line that starts with those words.
_FILE_LINE = re.compile( r'^(processing|done|skipping|failed) \d+/\d+: ' )
_DETAIL_START = '  detect='

# First match wins. A line no row matches keeps the terminal's own color.
_PHASES = (
    ( 'detect',    re.compile( r'^(size \d+[: ]|detect\b|detector|raw detections)' ) ),
    ( 'structure', re.compile( r'^(shot[- ]cut|shot structure|structure profile|promotion|tracking )' ) ),
    ( 'reverse',   re.compile( r'^(reverse|person)' ) ),
    ( 'render',    re.compile( r'^render' ) ),
    ( 'prep',      re.compile( r'^(transcod|reusing cached transcode|preview slice|decod)' ) ),
)


def phase_of( message ):
    """The run phase a log line belongs to ('detect', 'render', ...), or None."""
    for name, pattern in _PHASES:
        if pattern.match( message ):
            return name
    return None


def _enable_windows_ansi():
    """Turn on ANSI escape handling for stdout in a Windows console. True if it took."""
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle( -11 )
        mode = ctypes.c_ulong()
        if not kernel32.GetConsoleMode( handle, ctypes.byref( mode ) ):
            return False
        return bool( kernel32.SetConsoleMode( handle, mode.value | 0x0004 ) )
    except Exception:
        return False


def color_enabled( stream, mode=None, environ=None ):
    """
    Whether the terminal view should carry color for this stream.

    'never' is off and 'always' is on, whatever the environment says.
    'auto' (also what an unknown value means) is on only for a terminal
    that is not TERM=dumb; NO_COLOR turns it off and FORCE_COLOR turns it
    on (https://no-color.org), so piping through tee keeps plain text
    unless you ask otherwise.
    """
    if mode is None:
        mode = getattr( betaconfig, 'console_color', 'auto' )
    env = os.environ if environ is None else environ
    if mode == 'never':
        return False
    if mode == 'always':
        return True
    if env.get( 'NO_COLOR' ):
        return False
    if env.get( 'FORCE_COLOR' ):
        return True
    try:
        is_terminal = bool( stream.isatty() )
    except Exception:
        is_terminal = False
    if not is_terminal or env.get( 'TERM' ) == 'dumb':
        return False
    if os.name == 'nt':
        return _enable_windows_ansi()
    return True


def _palette():
    name = getattr( betaconfig, 'console_palette', 'standard' )
    return PALETTES.get( name, PALETTES['standard'] )


def _paint( style, text, palette=None ):
    code = ( palette or _palette() )[style]
    if not code:
        return text
    return '\033[' + code + 'm' + text + _RESET


class ColorFormatter( logging.Formatter ):
    """
    The terminal's formatter when color is on: the same text as
    logging.Formatter, wrapped in escape codes. It colors the finished
    string and leaves the record alone, so the log file's handler, which
    formats the same record, never sees a code.
    """

    def format( self, record ):
        text = super().format( record )
        message = record.getMessage()
        palette = _palette()
        event = _FILE_LINE.match( message )
        event = event.group( 1 ) if event else None
        if event == 'processing':
            return _paint( 'start', text, palette )
        if event == 'done':
            split = text.find( _DETAIL_START )
            if split > 0:
                return _paint( 'done', text[:split], palette ) + _paint( 'detail', text[split:], palette )
            return _paint( 'done', text, palette )
        if event == 'skipping':
            return _paint( 'skipped', text, palette )
        if event == 'failed':
            return _paint( 'failed', text, palette )
        if record.levelno >= logging.ERROR:
            return _paint( 'error', text, palette )
        if record.levelno >= logging.WARNING:
            return _paint( 'warn', text, palette )
        if record.levelno < logging.INFO:
            return _paint( 'quiet', text, palette )
        phase = phase_of( message )
        if phase:
            return _paint( phase, text, palette )
        return text


def _console_formatter( fmt, stream ):
    if color_enabled( stream ):
        return ColorFormatter( fmt )
    return logging.Formatter( fmt )


def _as_level( level ):
    return level if isinstance( level, int ) else resolve_level( level )


def close_logger( logger ):
    """Remove and close a tool_logger's handlers, so its log file is let go (Windows cannot move an open file)."""
    for handler in list( logger.handlers ):
        logger.removeHandler( handler )
        try:
            handler.close()
        except Exception:
            pass


class LogFileHandler( logging.FileHandler ):
    """
    The log file. A full disk gives up the space reserve (ensure_reserve)
    and writes the line that did not fit, so a disk that fills during a
    run does not leave a hole in the log. A full disk once did.
    """

    def handleError( self, record ):
        err = sys.exc_info()[1]
        if isinstance( err, OSError ) and err.errno == errno.ENOSPC and self.stream is not None \
                and release_reserve():
            try:
                # The line is still in the stream's buffer: write it, once.
                self.stream.flush()
                return
            except OSError:
                pass
        super().handleError( record )


class BoundedLogHandler( logging.Handler ):
    """Engine and serve share a destination by default, even across processes."""

    def __init__( self, path ):
        super().__init__()
        self.path = Path( path ).absolute()
        _write_bounded( self.path, b'', create=True )

    def emit( self, record ):
        try:
            line = self.format( record ) + '\n'
            if os.name == 'nt':
                line = line.replace( '\n', '\r\n' )
            line = line.encode( 'utf-8' )
            if len( line ) > retention.FILE_BYTES:
                line = b'[WARNING] log record dropped: exceeds 10 MiB\n'
            _write_bounded( self.path, line )
        except Exception:
            self.handleError( record )


def tool_logger( name, log_path=None, file_level='info', console_level='info', file_mode='a',
                 file_format=FILE_FORMAT, console_format=CONSOLE_FORMAT, console_stream=None, bounded=False ):
    """
    A tool's own logger: everything at file_level to log_path, and a view
    filtered at console_level to the terminal. Trace-capable, so it can
    be handed to any pipeline function.

    Args:
        name: Logger name, usually the tool's.
        log_path: The log file, or None for none.
        file_level, console_level: Level names ('trace'..'error') or
            logging ints. console_level None means no terminal output.
        file_mode: 'a' to append, 'w' to start the file fresh.
        file_format, console_format: logging format strings.
        bounded: Use shared engine retention for an append-only destination.
        console_stream: Where the terminal view goes; stdout by default.

    Returns:
        The logger. Building it again replaces its handlers.
    """
    logger = _trace_capable( name )
    logger.propagate = False
    logger.setLevel( TRACE )
    for handler in list( logger.handlers ):
        logger.removeHandler( handler )
        try:
            handler.close()
        except Exception:
            pass
    if log_path:
        log_dir = os.path.dirname( log_path )
        if log_dir:
            os.makedirs( log_dir, exist_ok=True )
        file_handler = ( BoundedLogHandler( log_path ) if bounded else
                         LogFileHandler( log_path, mode=file_mode, encoding='UTF-8' ) )
        file_handler.setLevel( _as_level( file_level ) )
        file_handler.setFormatter( logging.Formatter( file_format ) )
        logger.addHandler( file_handler )
    if console_level is not None:
        stream = console_stream or sys.stdout
        console_handler = logging.StreamHandler( stream )
        console_handler.setLevel( _as_level( console_level ) )
        console_handler.setFormatter( _console_formatter( console_format, stream ) )
        logger.addHandler( console_handler )
    return logger


def silent_logger( name ):
    """A trace-capable logger that discards everything, for replays and workers."""
    logger = _trace_capable( name )
    logger.propagate = False
    if not logger.handlers:
        logger.addHandler( logging.NullHandler() )
    return logger


def _build_configured_logger():
    """
    Construct the 'betasuite' logger from betaconfig's current settings.

    Two independent handlers so the file can capture trace detail while
    the console stays readable:
      - FileHandler   at betaconfig.log_level      (default 'info')
      - StreamHandler at betaconfig.console_level  (default 'info')

    When logging_enabled is falsy the file handler is omitted; the
    console handler stays, because a run with no output at all is a
    worse failure mode than a noisy one.

    Returns:
        A configured logging.Logger (uncached - go through get_logger()).
    """
    logger = _trace_capable( 'betasuite' )
    logger.propagate = False

    if logger.handlers:
        return logger

    file_level = resolve_level( getattr( betaconfig, 'log_level', 'info' ) )
    console_level = resolve_level( getattr( betaconfig, 'console_level', 'info' ) )

    # The logger itself must pass through the most permissive of the two,
    # or a handler can never see a record its own level would allow.
    logger.setLevel( min( file_level, console_level ) )

    if getattr( betaconfig, 'logging_enabled', False ):
        file_handler = BoundedLogHandler( configured_log_path() )
        file_handler.setLevel( file_level )
        file_handler.setFormatter( logging.Formatter( FILE_FORMAT ) )
        logger.addHandler( file_handler )

    console_handler = logging.StreamHandler( sys.stdout )
    console_handler.setLevel( console_level )
    console_handler.setFormatter( _console_formatter( CONSOLE_FORMAT, sys.stdout ) )
    logger.addHandler( console_handler )

    return logger


def get_logger():
    """
    Return BetaSuite's shared logger, configuring it on first use.

    Thread-safe and idempotent: every caller in the process gets the same
    instance with the same handlers attached exactly once.
    """
    global _logger
    if _logger is None:
        with _logger_lock:
            if _logger is None:
                _logger = _build_configured_logger()
    return _logger


def reset_logger_for_tests():
    """Drop the cached logger and its handlers. Test-support only."""
    global _logger
    with _logger_lock:
        logger = logging.getLogger( 'betasuite' )
        for handler in list( logger.handlers ):
            logger.removeHandler( handler )
            try:
                handler.close()
            except Exception:
                pass
        _logger = None


# --- Progress reporting -----------------------------------------------------

_progress_sink = None


def set_progress_sink( sink ):
    """
    Send every ProgressReporter's counts to sink( label, done, total,
    rate ) as well, at most once per min_interval each and once at
    finish; None stops it. Returns the previous sink. The engine's job
    runner sets one for the length of a file (job.progress events); with
    none set, which is the command line's case, nothing extra runs.

    sink is called with the reporter's lock held, from whichever thread
    reported (render workers included), so it must be quick and must not
    report progress itself.
    """
    global _progress_sink
    previous, _progress_sink = _progress_sink, sink
    return previous


class ProgressReporter:
    """
    Rate-limited progress output for a tight per-frame loop.

    The problem this solves: the earlier detection and render loops each
    called print(..., end='\\r') once per frame. On a tty that is a
    redraw; piped to a log file it is one more copy of the whole line,
    which is how a 90-second video produced a 16KB single-line log.

    Behaviour:
      - On a tty, repaints an in-place status line at most every
        `min_interval` seconds.
      - Off a tty, emits nothing to the console.
      - Either way, emits a real log record (at `level`, default DEBUG)
        at most every `log_interval` seconds, so the log has a readable
        progress trail with a bounded line count.

    Usage:
        with bu_log.ProgressReporter( "detect 1280", total=4200 ) as progress:
            for i, frame in enumerate( frames ):
                ...
                progress.update( i+1 )
    """

    def __init__( self, label, total=None, min_interval=0.25,
                  log_interval=15.0, level=logging.DEBUG, logger=None ):
        self.label = label
        self.total = total
        self.min_interval = min_interval
        self.log_interval = log_interval
        self.level = level
        self.logger = logger or get_logger()
        self._start = time.monotonic()
        # The tty line paints on the first update (immediate feedback);
        # the first LOG record waits a full interval, so a short job
        # produces exactly one summary line rather than a start line
        # plus a summary.
        self._last_paint = 0.0
        self._last_log = self._start
        self._current = 0
        self._painted = False
        self._lock = threading.Lock()
        self._isatty = bool( getattr( sys.stdout, 'isatty', lambda: False )() )
        self._phase = phase_of( label ) if self._isatty and color_enabled( sys.stdout ) else None
        # For the progress sink: the first count seen and when, so a stage
        # resumed from a checkpoint reports the rate of this run's work.
        self._last_notify = 0.0
        self._first = None

    def _format( self, current ):
        elapsed = max( time.monotonic() - self._start, 1e-6 )
        rate = current / elapsed
        if self.total:
            pct = 100.0 * current / max( self.total, 1 )
            remaining = ( self.total - current ) / rate if rate > 0 else 0
            return "%s: %d/%d (%.1f%%) %.1f/s eta %s"%(
                self.label, current, self.total, pct, rate, format_duration( remaining ) )
        return "%s: %d %.1f/s"%(self.label, current, rate)

    def advance( self, delta=1 ):
        """
        Record `delta` more units of progress.

        The thread-safe counterpart to update(): parallel render workers
        each know how many frames THEY wrote, not the global total.
        """
        now = time.monotonic()
        # The read, the add and the write are ONE lock hold. They used to be
        # two: advance() read the count under the lock, released it, and
        # update() wrote it back, so two workers could read the same count
        # and both write count+1, and the total came up short (177 of 400
        # across four threads), which also made the "done, N" summary wrong.
        with self._lock:
            self._current += delta
            self._report_locked( now, self._current )

    def update( self, current ):
        """Record progress. Cheap enough to call once per frame."""
        now = time.monotonic()
        with self._lock:
            self._current = current
            self._report_locked( now, current )

    def _report_locked( self, now, current ):
        """Paint, log and notify the sink if their intervals are up. The caller holds the lock."""
        if self._first is None:
            self._first = ( current, now )
        sink = _progress_sink
        if sink is not None and ( now - self._last_notify ) >= self.min_interval:
            self._last_notify = now
            self._notify( sink, now, current )
        if self._isatty and ( now - self._last_paint ) >= self.min_interval:
            self._last_paint = now
            line = self._format( current )
            if self._phase:
                line = _paint( self._phase, line )
            sys.stdout.write( "\r\033[K" + line )
            sys.stdout.flush()
            self._painted = True
        if ( now - self._last_log ) >= self.log_interval:
            self._last_log = now
            self.logger.log( self.level, self._format( current ) )

    def _notify( self, sink, now, current ):
        first_count, first_time = self._first if self._first is not None else ( current, now )
        elapsed = now - first_time
        rate = ( current - first_count ) / elapsed if elapsed > 0 else 0.0
        sink( self.label, current, self.total, rate )

    def finish( self, note=None ):
        """Clear the in-place line, tell the sink the last count, and emit one summary record."""
        with self._lock:
            sink = _progress_sink
            if sink is not None:
                self._notify( sink, time.monotonic(), self._current )
            if self._painted:
                sys.stdout.write( "\r\033[K" )
                sys.stdout.flush()
                self._painted = False
            elapsed = time.monotonic() - self._start
            summary = "%s: done, %d in %s"%(
                self.label, self._current, format_duration( elapsed ) )
            if note:
                summary += " (%s)"%(note)
            self.logger.info( summary )

    def __enter__( self ):
        return self

    def __exit__( self, exc_type, exc, tb ):
        self.finish()
        return False


def format_duration( seconds ):
    """Render a duration as the shortest readable h/m/s string."""
    seconds = max( 0.0, float( seconds ) )
    if seconds < 60:
        return "%.1fs"%(seconds)
    if seconds < 3600:
        return "%dm%02ds"%(int(seconds//60), int(seconds%60))
    return "%dh%02dm"%(int(seconds//3600), int((seconds%3600)//60))


# --- Structured run stats ---------------------------------------------------

def prepare_stats( logger ):
    """Apply retention on startup, even if the session records no stats."""
    if not getattr( betaconfig, 'stats_enabled', False ):
        return
    path = configured_stats_path()
    for stream in ( path, failures_path_for( path ) ):
        try:
            _write_bounded( Path( stream ).absolute(), b'', jsonl=True )
        except OSError as error:
            logger.warning( "failed to prepare stats retention: %s", error )


def _write_bounded( path, line, *, jsonl=False, create=False ):
    """Retry once after giving up the reserve, while keeping rotation serialized."""
    with_reserve = False
    for attempt in range( 2 ):
        try:
            path.parent.mkdir( parents=True, exist_ok=True )
            with retention.directory_lock( path.parent ):
                retention.prepare( path, jsonl=jsonl, incoming=len( line ), startup=not line )
                if line or create:
                    _append_whole( path, line, _write if jsonl else os.write )
            return with_reserve
        except OSError as error:
            if attempt or error.errno != errno.ENOSPC or not release_reserve():
                raise
            with_reserve = True


def write_stats( record ):
    """
    Append one JSON-Lines record to betaconfig.stats_path.

    Stats are a nice-to-have: a failure here is logged and swallowed,
    never allowed to abort a censoring run.

    Args:
        record: A JSON-serialisable dict. A 'timestamp' key is added if
            absent. The caller's dict is never mutated.
    """
    if not getattr( betaconfig, 'stats_enabled', False ):
        return
    _append_record( configured_stats_path(), record, 'stats record' )


def failures_path_for( stats_path ):
    """
    The failures file that sits beside a stats file:
    betasuite_stats.jsonl -> betasuite_stats.failures.jsonl.

    Derived rather than configured, so a tool pointed at any stats file
    (summarize_run --stats-path) finds that run's failures with it.
    """
    stem, extension = os.path.splitext( stats_path )
    return stem + '.failures' + ( extension or '.jsonl' )


def write_failure( record ):
    """
    Append one JSON-Lines record for a file that failed to process.

    A separate file, not a row in the stats file: five tools read every
    stats row as a finished render (timings, label counts, encode
    estimates), and a failure row among them would quietly skew all of
    them. Before this existed a failed file left no trace outside
    betasuite.log, so summarize_run showed it as simply absent: two render
    failures once read as "missing from the run".

    Same switch and same swallow-and-log behaviour as write_stats.
    """
    if not getattr( betaconfig, 'stats_enabled', False ):
        return
    _append_record( failures_path_for( configured_stats_path() ), record, 'failure record' )


def _append_record( path, record, what ):
    """
    Append record as one JSON line to path; log and swallow any failure.

    A line is never left torn. It goes in one append; when the disk is
    full part way (ENOSPC, or a short write), the file is cut back to
    where it was, the space reserve is given up (ensure_reserve) and the
    line is written again. A full disk once cut the failures file off
    mid-record and left holes in the log, exactly when the record of
    what failed mattered most.
    """
    payload = dict( record )
    payload.setdefault( 'timestamp', time.time() )
    try:
        line = ( json.dumps( payload, default=str ) + "\n" ).encode( 'UTF-8' )
        oversized = len( line ) > retention.FILE_BYTES
        if _write_bounded( Path( path ).absolute(), b'' if oversized else line, jsonl=True ):
            get_logger().warning( "the disk is full: gave up the space reserve to record a %s"%( what, ) )
        if oversized:
            get_logger().warning( "%s dropped: exceeds 10 MiB", what )
    except Exception as err:
        get_logger().warning( "failed to write %s: %s"%( what, err ) )


# The structured record write; tests simulate a failure independently of the text log.
_write = os.write


def _append_whole( path, line, write ):
    """Append line in full, or leave the file as it was and raise OSError."""
    fd = os.open( path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr( os, 'O_BINARY', 0 ), 0o644 )
    try:
        start = os.fstat( fd ).st_size
        written = 0
        try:
            while written < len( line ):
                count = write( fd, line[written:] )
                if count <= 0:
                    raise OSError( errno.ENOSPC, os.strerror( errno.ENOSPC ) )
                written += count
        except OSError:
            if written:
                try:
                    os.ftruncate( fd, start )
                except OSError:
                    pass
            raise
    finally:
        os.close( fd )


# --- Space reserve ----------------------------------------------------------------

RESERVE_NAME = '.space-reserve'
RESERVE_BYTES = 4 * 1024 * 1024


def reserve_path():
    """The reserve file, in the folder the stats and failures files are in."""
    return os.path.join( os.path.dirname( os.path.abspath( configured_stats_path() ) ), RESERVE_NAME )


def ensure_reserve( size=RESERVE_BYTES ):
    """
    Keep a few MiB of disk set aside beside the stats file, so a disk
    that fills during a run still has room for the failure record and
    the log lines after it. Made at the start of each job; given up by
    release_reserve when a write finds the disk full. Never fatal.
    """
    path = reserve_path()
    try:
        if os.path.exists( path ) and os.path.getsize( path ) >= size:
            return True
        os.makedirs( os.path.dirname( path ), exist_ok=True )
        fd = os.open( path, os.O_WRONLY | os.O_CREAT, 0o644 )
        try:
            if hasattr( os, 'posix_fallocate' ):
                os.posix_fallocate( fd, 0, size )
            else:
                os.ftruncate( fd, 0 )
                block = b'\0' * ( 1 << 20 )
                for _ in range( size // len( block ) ):
                    os.write( fd, block )
        finally:
            os.close( fd )
        return True
    except OSError:
        try:
            os.remove( path )
        except OSError:
            pass
        return False


def release_reserve():
    """Delete the space reserve. True if there was one to give up."""
    try:
        os.remove( reserve_path() )
        return True
    except OSError:
        return False


# --- Unfinished-run detection -------------------------------------------------

def run_marker_path_for( stats_path ):
    """The run marker that sits beside a stats file: betasuite_stats.jsonl -> betasuite_stats.running.json."""
    stem, _extension = os.path.splitext( stats_path )
    return stem + '.running.json'


def current_boot_id( path='/proc/sys/kernel/random/boot_id' ):
    """This boot's id on Linux, so a marker from before a reboot is never mistaken for a live run."""
    try:
        with open( path, 'r', encoding='ascii' ) as handle:
            return handle.read().strip() or None
    except OSError:
        return None


def betatv_process_running( pid, proc_root='/proc' ):
    """
    True if pid is a running betatv, False if it is not, None where this
    platform cannot tell.

    os.kill( pid, 0 ) only asks whether a pid exists, on POSIX. On
    Windows os.kill with any other signal TERMINATES the process, so it
    is never called there. A pid that exists but whose command line has
    no 'betatv' in it was reused by something else after the run died.
    """
    if os.name != 'posix' or not isinstance( pid, int ) or pid <= 0:
        return None
    try:
        os.kill( pid, 0 )
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return None
    try:
        with open( os.path.join( proc_root, str( pid ), 'cmdline' ), 'rb' ) as handle:
            command_line = handle.read()
    except OSError:
        return True
    return b'betatv' in command_line


class RunMarker:
    """
    A small file that exists exactly while a betatv run is running,
    naming the file it is on.

    WHY. A process killed with SIGKILL (the kernel's out-of-memory
    killer, systemd-oomd), a native crash inside a library, or a power
    loss ends the run without a single line in betasuite.log: no
    "failed", no "run finished", nothing the failures file or
    summarize_run could ever show. Two runs once died that way
    on a 4K file and the only trace was the shell printing "Killed". The
    marker is removed by every ending the run can still act on (finish,
    Ctrl-C, an exception), so one found at startup means the last run
    ended in a way it could not report, and this run says so and records
    the file it was on as a failure.

    Args:
        path: run_marker_path_for( stats_path ).
        logger: The shared logger.
        clock: Returns epoch seconds; injected for tests.
        pid: This process's id.
        boot_id: current_boot_id(), or None where unknown.
        is_running: pid -> True/False/None, see betatv_process_running.
    """

    def __init__( self, path, logger, clock=time.time, pid=None, boot_id=None,
                  is_running=betatv_process_running ):
        self.path = path
        self.logger = logger
        self.clock = clock
        self.pid = os.getpid() if pid is None else pid
        self.boot_id = boot_id
        self.is_running = is_running
        self.record = None

    def read( self ):
        """The marker on disk, or None if there is none or it cannot be read."""
        try:
            with open( self.path, 'r', encoding='UTF-8' ) as handle:
                record = json.load( handle )
        except FileNotFoundError:
            return None
        except ( OSError, ValueError ) as err:
            self.logger.debug( "unreadable run marker %s ignored: %s"%( self.path, err ) )
            return None
        return record if isinstance( record, dict ) else None

    def previous_run_state( self, previous ):
        """
        'running', 'ended' or 'unknown' for a marker found at startup.
        A different boot id settles it before asking about the pid,
        because pids are reused across reboots.
        """
        if previous.get( 'boot_id' ) and self.boot_id and previous['boot_id'] != self.boot_id:
            return 'ended'
        running = self.is_running( previous.get( 'pid' ) )
        if running is None:
            return 'unknown'
        return 'running' if running else 'ended'

    def report_previous( self ):
        """
        Say what a leftover marker means and, when the earlier run died
        on a file, record that file as failed so summarize_run lists it.

        Returns:
            'none', 'running', 'ended' or 'unknown'.
        """
        previous = self.read()
        if previous is None:
            return 'none'
        state = self.previous_run_state( previous )
        started = _clock_text( previous.get( 'started_at' ) )
        if state == 'running':
            self.logger.warning( "another betatv run (pid %s, started %s) is still running; two runs "
                                 "over the same folders write the same outputs"%(
                                     previous.get( 'pid' ), started ) )
            return state
        fname = previous.get( 'file' )
        where = ( "while processing %s (since %s)"%( fname, _clock_text( previous.get( 'file_started_at' ) ) )
                  if fname else "between files" )
        caveat = ( " (this platform cannot check whether it is still running)"
                   if state == 'unknown' else "" )
        self.logger.warning(
            "the previous run (pid %s, started %s) ended without finishing %s%s. A run that is killed "
            "(out of memory), crashes inside a library or loses power cannot log why; on Linux "
            "`journalctl -k | grep -i oom` around that time shows an out-of-memory kill"%(
                previous.get( 'pid' ), started, where, caveat ) )
        if fname:
            write_failure( {
                'file': fname,
                'error': "the run ended while processing this file without logging why: killed "
                         "(out of memory), crashed, or lost power",
                'preview_mode': bool( previous.get( 'preview_mode' ) ),
                'timestamp': previous.get( 'file_started_at' ) or previous.get( 'started_at' ),
                'unfinished_run_pid': previous.get( 'pid' ),
            } )
        return state

    def start( self ):
        """Write this run's marker."""
        self.record = { 'pid': self.pid, 'boot_id': self.boot_id, 'started_at': self.clock(),
                        'file': None, 'file_started_at': None, 'preview_mode': None }
        self._write()

    def now_processing( self, fname, preview_mode ):
        """Name the file the run is about to work on."""
        if self.record is None:
            return
        self.record.update( { 'file': fname, 'file_started_at': self.clock(),
                              'preview_mode': bool( preview_mode ) } )
        self._write()

    def finish( self ):
        """Remove the marker, but only this run's: never another run's that replaced it."""
        if self.record is None:
            return
        self.record = None
        on_disk = self.read()
        if on_disk is not None and on_disk.get( 'pid' ) != self.pid:
            return
        try:
            os.remove( self.path )
        except FileNotFoundError:
            pass
        except OSError as err:
            self.logger.warning( "could not remove the run marker %s: %s"%( self.path, err ) )

    def _write( self ):
        # Written whole and renamed into place, so a run killed mid-write
        # leaves the previous marker rather than half a JSON file.
        temporary = self.path + '.tmp'
        try:
            directory = os.path.dirname( self.path )
            if directory:
                os.makedirs( directory, exist_ok=True )
            with open( temporary, 'w', encoding='UTF-8' ) as handle:
                json.dump( self.record, handle )
            os.replace( temporary, self.path )
        except OSError as err:
            self.logger.warning( "could not write the run marker %s: %s"%( self.path, err ) )


def _clock_text( epoch_seconds ):
    """Local time for a marker timestamp, or 'an unknown time'."""
    if not isinstance( epoch_seconds, (int, float) ):
        return "an unknown time"
    return time.strftime( '%Y-%m-%d %H:%M:%S', time.localtime( epoch_seconds ) )


# Historical name, kept so older tooling keeps resolving.
_format_duration = format_duration
