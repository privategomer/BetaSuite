"""
betautils_serve.py - The engine's serve mode: betautils_protocol over
stdin and stdout, for the desktop UI.

    run()             isolate stdio, build the logger, serve, exit code
    Server            the read, dispatch, reply loop over two streams
    register()        add a command; every command beyond the built-ins
                      registers here

KEEPING STDOUT PROTOCOL-ONLY
    In serve mode stdout is the wire, and one stray byte on it breaks
    the client's parser. Rebinding sys.stdout is not enough on its own:
    the logger's console handler, ProgressReporter, C libraries and every
    child process that inherits stdout (render's ffmpeg does) write to
    file descriptor 1 directly, and ffmpeg also reads its inherited
    stdin, which here would be the command stream. So isolate_stdio(),
    the first thing run() does, works at the descriptor level:

      1. copies fds 0 and 1 to private descriptors. Python makes those
         non-inheritable, so no child ever receives them, and only the
         protocol reader and writer use them.
      2. points fd 1 at stderr. Anything written to fd 1 from here on,
         by this process or a child, lands on stderr.
      3. points fd 0 at the null device, so a child reads end of input
         instead of commands, and input() returns at once.
      4. replaces sys.stdout with StrayOutput, which turns each printed
         line into a warning in the log, and sys.stdin with the null
         device.

    The logger is then built on the real stderr and the log file. The
    client must keep reading stderr (protocol/README.md says why).

ENDINGS
    shutdown, or end of input (the client closed stdin or died), exit 0.
    SIGINT exits 130 and SIGTERM 143, through the same clean-up. A
    failure before serving starts (a config that does not import)
    prints a traceback to stderr and exits 2.

Imports at the top are the standard library and betautils_protocol
only; the engine modules are imported in run(), after isolate_stdio().
"""

import faulthandler
import io
import json
import os
import platform
import signal
import sys
import threading
import traceback

import betautils_protocol as bu_proto

EXIT_OK = 0
EXIT_STARTUP_FAILED = 2
EXIT_INTERRUPTED = 130
EXIT_TERMINATED = 143

# Allowed before hello.
ALWAYS_ALLOWED = ( 'hello', 'shutdown' )

# Events the engine can send.
EVENTS = ( bu_proto.REJECTED_EVENT, 'job.state', 'job.file', 'job.progress', 'job.decision', 'job.error', 'job.probed',
           'catalog.changed', 'catalog.rescan_finished', 'catalog.strip_ready', 'models.state', 'models.progress',
           'resource.sample',
           'governor.change', 'perf.optimize_progress', 'config.applied', 'config.pending_failed',
           'job.queue_state' )

# The longest piece of a message the trace log shows.
_PREVIEW_BYTES = 2048

# Results whose fields never reach the log, whatever its level: an
# image of a source (a revealed thumbnail) must not be written anywhere,
# and the trace of every message would otherwise put its first bytes in
# the engine's log file.
_NOT_LOGGED = { 'catalog.thumbnail': ( 'data', ) }

_COMMANDS = {}


def register( name, handler ):
    """
    Add a command. handler( server, data ) gets the command's data
    object and returns the result's data object (None means {}).

    A handler reports a bad request by raising bu_proto.ProtocolError
    (usually 'command.bad_params'); the server fills in the id and name.
    Any other exception becomes 'engine.internal', with the traceback in
    the log, and the server keeps serving.
    """
    _COMMANDS[name] = handler
    return handler


def registered_commands():
    """A copy of the command table."""
    return dict( _COMMANDS )


# --- Stdio isolation ----------------------------------------------------------

class StrayOutput( io.TextIOBase ):
    """
    sys.stdout in serve mode: each line written becomes a warning in the
    log ("stray stdout: ..."), because in serve mode a print is a bug.

    Until attach() hands it the logger, and whenever the logger itself
    ends up writing here, lines go to stderr instead, so nothing is lost
    and nothing recurses. isatty() is False, which keeps ProgressReporter
    from painting its terminal line. fileno() is 1, which by then points
    at stderr.
    """

    _MAX_PENDING = 64*1024

    def __init__( self ):
        super().__init__()
        self._logger = None
        self._pending = ''
        self._lock = threading.Lock()
        self._local = threading.local()

    def attach( self, logger ):
        self._logger = logger

    @property
    def encoding( self ):
        return 'utf-8'

    def writable( self ):
        return True

    def isatty( self ):
        return False

    def fileno( self ):
        return 1

    def write( self, text ):
        if not isinstance( text, str ):
            raise TypeError( "write() argument must be str, not %s"%( type( text ).__name__, ) )
        with self._lock:
            self._pending += text
            lines = self._pending.split( '\n' )
            self._pending = lines.pop()
            if len( self._pending ) > self._MAX_PENDING:
                lines.append( self._pending )
                self._pending = ''
        for line in lines:
            self._emit( line )
        return len( text )

    def flush( self ):
        with self._lock:
            line, self._pending = self._pending, ''
        if line:
            self._emit( line )

    def _emit( self, line ):
        line = line.rstrip( '\r' )
        if not line.strip():
            return
        if self._logger is None or getattr( self._local, 'busy', False ):
            os.write( 2, ( 'stray stdout: %s\n'%( line, ) ).encode( 'utf-8', 'backslashreplace' ) )
            return
        self._local.busy = True
        try:
            self._logger.warning( "stray stdout: %s", line )
        finally:
            self._local.busy = False


def _binary( fd ):
    if os.name == 'nt':
        import msvcrt
        msvcrt.setmode( fd, os.O_BINARY )
    return fd


def _point_windows_std_handles():
    """
    Make the Windows standard handles match fds 0 and 1 after the dup2s.

    Child processes started without explicit handles inherit the
    process's standard handles, not its C runtime fds. The C runtime
    updates those handles on dup2 only in a console program (python.exe),
    not in pythonw.exe, so this sets them itself either way.
    """
    import ctypes
    import msvcrt
    kernel32 = ctypes.windll.kernel32
    for std_handle, fd in ( ( -10, 0 ), ( -11, 1 ) ):   # STD_INPUT_HANDLE, STD_OUTPUT_HANDLE
        kernel32.SetStdHandle( ctypes.c_uint32( std_handle & 0xFFFFFFFF ),
                               ctypes.c_void_p( msvcrt.get_osfhandle( fd ) ) )


def isolate_stdio():
    """
    Take stdin and stdout for the protocol; see the module docstring.

    Returns:
        ( proto_in, proto_out, stray ): buffered binary streams on the
        private copies of fds 0 and 1, and the StrayOutput now installed
        as sys.stdout.
    """
    if sys.stdin is None:
        raise OSError( 'The engine requires an open standard input stream' )
    for stream in ( sys.stdout, sys.stderr ):
        try:
            stream.flush()
        except Exception:
            pass
    proto_in_fd = _binary( os.dup( 0 ) )
    proto_out_fd = _binary( os.dup( 1 ) )
    os.dup2( 2, 1 )
    null_fd = os.open( os.devnull, os.O_RDONLY )
    try:
        os.dup2( null_fd, 0 )
    finally:
        os.close( null_fd )
    if os.name == 'nt':
        _point_windows_std_handles()
    proto_in = os.fdopen( proto_in_fd, 'rb', buffering=64*1024 )
    proto_out = os.fdopen( proto_out_fd, 'wb', buffering=64*1024 )
    sys.stdin = open( os.devnull, 'r', encoding='utf-8' )
    stray = StrayOutput()
    sys.stdout = stray
    return proto_in, proto_out, stray


# --- The loop -----------------------------------------------------------------

def _preview( line ):
    text = line[:_PREVIEW_BYTES].decode( 'utf-8', 'backslashreplace' )
    if len( line ) > _PREVIEW_BYTES:
        text += ' ... (%d bytes)'%( len( line ), )
    return text


def _loggable( message, line ):
    """The line as the log may see it: _NOT_LOGGED fields replaced by their length."""
    hidden = _NOT_LOGGED.get( message.get( 'name' ) ) if isinstance( message, dict ) else None
    data = message.get( 'data' ) if hidden else None
    if not isinstance( data, dict ) or not any( field in data for field in hidden ):
        return line
    shown = dict( message, data={ key: ( '<%d characters not logged>'%( len( value ), )
                                         if key in hidden and isinstance( value, str ) else value )
                                  for key, value in data.items() } )
    return json.dumps( shown ).encode( 'utf-8' )


def _traces( logger ):
    import betautils_log as bu_log
    levels = [ handler.level for handler in logger.handlers ]
    return bool( levels ) and min( levels ) <= bu_log.TRACE


class Server:
    """
    Reads commands from proto_in and writes results to proto_out until
    shutdown or end of input. Never raises for anything the client sends.
    """

    def __init__( self, proto_in, proto_out, logger, commands=None, limit=bu_proto.MAX_LINE_BYTES ):
        self._reader = bu_proto.LineReader( proto_in, limit )
        self._writer = bu_proto.MessageWriter( proto_out )
        self._logger = logger
        self._commands = registered_commands() if commands is None else dict( commands )
        self._log_messages = _traces( logger )
        self.limit = limit
        self.protocol = None
        self.stopping = False
        self.jobs = None              # betautils_serve_job.JobQueue, made by the first job command
        self.catalog = None           # betautils_serve_catalog.ServedCatalog, opened by the first catalog command
        self.models = None            # betautils_serve_models.Installer, made by the first models.install
        self.resources = None         # betautils_serve_resources.Resources, made by the first user of the sampler
        self.governor = None          # betautils_governor_run.Runtime, made by the first job or governor command
        self.optimizer = None         # betautils_optimize.Optimizer, made by the first perf.optimize
        self.pending = None           # betautils_serve_changes.Pending, made when first needed
        self._after_reply = []

    @property
    def command_names( self ):
        return sorted( self._commands )

    def after_reply( self, callback ):
        """Run callback() once the result of the command being handled has been sent."""
        self._after_reply.append( callback )

    def send_event( self, name, data ):
        """Send one event. Thread-safe."""
        self._send( bu_proto.event( name, data ) )

    def stop_jobs( self ):
        """Stop the job queue, if one was made: on shutdown, end of input or a signal."""
        if self.jobs is not None:
            self.jobs.stop()

    def stop_models( self ):
        """Stop the model installer, if one was made; a download in progress keeps its partial file."""
        if self.models is not None:
            self.models.stop()

    def stop_optimizer( self ):
        """Stop an optimization in progress: its measurements are thrown away, nothing is applied."""
        if self.optimizer is not None and self.optimizer.cancel():
            self.optimizer.wait( 10 )

    def stop_resources( self ):
        """Stop the resource sampler, if it runs."""
        if self.resources is not None:
            self.resources.stop()

    def stop_catalog( self ):
        """Close the catalog, if one was opened, after the job queue has stopped."""
        if self.catalog is not None:
            catalog, self.catalog = self.catalog, None
            catalog.close()

    def serve( self ):
        """Serve until shutdown, end of input, or a client that went away. Returns 0."""
        while not self.stopping:
            try:
                line = self._reader.read_line()
            except bu_proto.LineTooLong as too_long:
                self._logger.warning( "discarded a %d-byte line (limit %d)"%(
                    too_long.line_bytes, too_long.limit_bytes ) )
                self._reply_error( too_long.as_protocol_error() )
                continue
            if line is None:
                self._logger.info( "command stream closed, stopping" )
                break
            self.handle_line( line )
        return EXIT_OK

    def handle_line( self, line ):
        """Answer one line."""
        if self._log_messages:
            self._logger.trace( "recv %s", _preview( line ) )
        try:
            command = bu_proto.parse_command( line )
        except bu_proto.ProtocolError as err:
            self._logger.debug( "rejected a line: %s %s", err.code, err.error['params'] )
            self._reply_error( err )
            return
        self._dispatch( command )

    def _dispatch( self, command ):
        if self.protocol is None and command.name not in ALWAYS_ALLOWED:
            self._reply_error( bu_proto.ProtocolError(
                'protocol.hello_required', { 'name': command.name }, command.id, command.name ) )
            return
        handler = self._commands.get( command.name )
        if handler is None:
            self._reply_error( bu_proto.ProtocolError(
                'command.unknown', { 'name': command.name }, command.id, command.name ) )
            return
        self._after_reply = []
        try:
            data = handler( self, command.data )
        except bu_proto.ProtocolError as err:
            err.request_id, err.request_name = command.id, command.name
            self._reply_error( err )
            return
        except Exception as err:
            self._logger.error( "command %s failed"%( command.name, ), exc_info=True )
            self._reply_internal( command.id, command.name, err )
            return
        self._send_result( bu_proto.ok_result( command.id, command.name, {} if data is None else data ) )
        callbacks, self._after_reply = self._after_reply, []
        for callback in callbacks:
            callback()

    def _reply_error( self, err ):
        # No readable id: nothing to answer, so say which line was refused.
        if err.request_id is None:
            self._send( bu_proto.rejected( self._reader.line_number, err.error ) )
            return
        self._send_result( bu_proto.error_result( err.request_id, err.request_name, err.error ) )

    def _reply_internal( self, request_id, name, err ):
        self._send( bu_proto.error_result( request_id, name, bu_proto.error(
            'engine.internal', exception_type=type( err ).__name__ ) ) )

    def _send_result( self, message ):
        # A result whose data is not JSON (NaN, a set) becomes an internal
        # error rather than a crash or a line the client cannot parse.
        try:
            self._send( message )
        except ( ValueError, TypeError ) as err:
            self._logger.error( "result for %s could not be encoded"%( message.get( 'name' ), ), exc_info=True )
            self._reply_internal( message.get( 'id' ), message.get( 'name' ), err )

    def _send( self, message ):
        try:
            line = self._writer.send( message )
        except OSError:
            if not self.stopping:
                self._logger.warning( "the client stopped reading; stopping" )
            self.stopping = True
            return
        if self._log_messages:
            self._logger.trace( "send %s", _preview( _loggable( message, line[:-1] ) ) )


# --- Built-in commands --------------------------------------------------------

def _engine_info():
    import betautils_version as bu_version
    return { 'version': bu_version.get_version(), 'python': platform.python_version(),
             'platform': sys.platform }


def negotiate_hello( data ):
    offered = data.get( 'protocol' )
    if offered is None:
        raise bu_proto.ProtocolError( 'command.bad_params', { 'field': 'protocol', 'reason': 'missing' } )
    if not isinstance( offered, list ):
        raise bu_proto.ProtocolError( 'command.bad_params', { 'field': 'protocol', 'reason': 'type' } )
    client = data.get( 'client', {} )
    if not isinstance( client, dict ):
        raise bu_proto.ProtocolError( 'command.bad_params', { 'field': 'client', 'reason': 'type' } )
    version = bu_proto.choose_version( offered )
    if version is None:
        raise bu_proto.ProtocolError( 'protocol.unsupported_version',
                                      { 'got': offered, 'supported': list( bu_proto.SUPPORTED_VERSIONS ) } )
    return version, client, _engine_info()


def require_matching_hello( shell_version, protocol ):
    selected, _, engine = negotiate_hello( {
        'protocol': [protocol], 'client': {'name': 'betasuite-ui', 'version': shell_version},
    } )
    target = engine['version']
    if target == '0.0.0' or target != shell_version or selected != protocol:
        raise ValueError( f'Shell {shell_version} protocol {protocol} disagrees with engine {target} protocol {selected}' )
    return engine


def _hello( server, data ):
    version, client, info = negotiate_hello( data )
    server.protocol = version
    # Settings changes an earlier engine left waiting for its jobs: written
    # once this answer is out, with nothing running yet.
    def apply_left_waiting():
        try:
            import betautils_serve_changes as bu_changes
            bu_changes.apply_at_start( server )
        except Exception:
            server._logger.error( "the settings changes left waiting could not be written", exc_info=True )
    server.after_reply( apply_left_waiting )
    server._logger.info( "hello from %s %s, protocol %d"%(
        str( client.get( 'name', '?' ) )[:64], str( client.get( 'version', '?' ) )[:64], version ) )
    return {
        'protocol': version,
        'engine': info,
        'pid': os.getpid(),
        'commands': server.command_names,
        'events': list( EVENTS ),
        'limits': { 'max_line_bytes': server.limit },
    }


def _ping( _server, _data ):
    return {}


def _shutdown( server, _data ):
    server._logger.info( "shutdown requested" )
    server.stopping = True
    return {}


register( 'hello', _hello )
register( 'ping', _ping )
register( 'shutdown', _shutdown )

# config.schema, config.get, config.set, config.reset
from betautils_serve_config import HANDLERS as _CONFIG_HANDLERS   # noqa: E402  (after register)
for _name, _handler in _CONFIG_HANDLERS.items():
    register( _name, _handler )

# job.submit, job.pause, job.resume, job.cancel; and config.get, set and
# reset again, wrapped so they respect a busy job queue.
from betautils_serve_job import HANDLERS as _JOB_HANDLERS   # noqa: E402
for _name, _handler in _JOB_HANDLERS.items():
    register( _name, _handler )

# preview.look
from betautils_serve_preview import HANDLERS as _PREVIEW_HANDLERS   # noqa: E402
for _name, _handler in _PREVIEW_HANDLERS.items():
    register( _name, _handler )

# catalog.list, get, folders, add_folder, remove_folder, add_files, rescan, forget, pin_type, thumbnail
from betautils_serve_catalog import HANDLERS as _CATALOG_HANDLERS   # noqa: E402
for _name, _handler in _CATALOG_HANDLERS.items():
    register( _name, _handler )

# job.estimate
from betautils_serve_estimate import HANDLERS as _ESTIMATE_HANDLERS   # noqa: E402
for _name, _handler in _ESTIMATE_HANDLERS.items():
    register( _name, _handler )

# catalog.strip
from betautils_serve_strip import HANDLERS as _STRIP_HANDLERS   # noqa: E402
for _name, _handler in _STRIP_HANDLERS.items():
    register( _name, _handler )

# models.list, install, cancel, import, remove, use
from betautils_serve_models import HANDLERS as _MODELS_HANDLERS   # noqa: E402
for _name, _handler in _MODELS_HANDLERS.items():
    register( _name, _handler )

# hw.detect, resources.watch, governor.get, override, override_clear, enable
from betautils_serve_resources import HANDLERS as _RESOURCE_HANDLERS   # noqa: E402
for _name, _handler in _RESOURCE_HANDLERS.items():
    register( _name, _handler )

# config.pending, config.pending_discard, job.restart_with_changes
from betautils_serve_changes import HANDLERS as _CHANGES_HANDLERS   # noqa: E402
for _name, _handler in _CHANGES_HANDLERS.items():
    register( _name, _handler )

# perf.evidence, perf.rebuild, perf.optimize, perf.optimize_cancel, perf.optimize_apply
from betautils_serve_perf import HANDLERS as _PERF_HANDLERS   # noqa: E402
for _name, _handler in _PERF_HANDLERS.items():
    register( _name, _handler )

# feedback.list, add, remove
from betautils_serve_feedback import HANDLERS as _FEEDBACK_HANDLERS   # noqa: E402
for _name, _handler in _FEEDBACK_HANDLERS.items():
    register( _name, _handler )

from betautils_serve_stickers import HANDLERS as _STICKER_HANDLERS   # noqa: E402
for _name, _handler in _STICKER_HANDLERS.items():
    register( _name, _handler )


# storage.usage, storage.clean, storage.history, storage.clear_history
from betautils_serve_storage import HANDLERS as _STORAGE_HANDLERS   # noqa: E402
for _name, _handler in _STORAGE_HANDLERS.items():
    register( _name, _handler )


# --- Entry --------------------------------------------------------------------

class Terminated( BaseException ):
    """SIGTERM, raised in the main thread. Not an Exception, so no handler swallows it."""


def _on_sigterm( _signum, _frame ):
    raise Terminated()


def run( log_path=None, log_level=None, console_level=None, commands=None ):
    """
    Serve on this process's stdin and stdout. Returns the exit code.

    Args:
        log_path: The log file. Default: betaconfig.log_path, else
            betautils_log.DEFAULT_LOG_PATH, in the layout in use
            (betautils_log.configured_log_path). Serve
            mode always writes one,
            whatever logging_enabled says, since nothing else records it.
        log_level, console_level: Level names for the file and stderr.
            Default: betaconfig's log_level and console_level.
        commands: The command table, default every registered command.
    """
    try:
        proto_in, proto_out, stray = isolate_stdio()
    except Exception:
        traceback.print_exc( file=sys.stderr )
        return EXIT_STARTUP_FAILED
    # Reserve the protocol descriptors first. Opening a profile lock earlier
    # can reuse fd 0 if the caller neglected to provide an input stream.
    import betautils_runlock
    return betautils_runlock.run_profile_writer(
        lambda: _serve( proto_in, proto_out, stray, log_path, log_level, console_level, commands ),
        locked_exit=EXIT_STARTUP_FAILED )


def _serve( proto_in, proto_out, stray, log_path, log_level, console_level, commands ):
    try:
        faulthandler.enable( file=sys.stderr )
        import betaconfig
        import betautils_log as bu_log
        log_path = log_path or bu_log.configured_log_path()
        logger = bu_log.tool_logger(
            'betasuite', log_path=log_path,
            file_level=log_level or getattr( betaconfig, 'log_level', 'info' ),
            console_level=console_level or getattr( betaconfig, 'console_level', 'info' ),
            console_stream=sys.stderr, bounded=True )
        bu_log.prepare_stats( logger )
    except Exception:
        traceback.print_exc( file=sys.stderr )
        return EXIT_STARTUP_FAILED
    # get_logger() now returns this same logger: it finds the handlers in place.
    stray.attach( logger )
    if threading.current_thread() is threading.main_thread():
        signal.signal( signal.SIGTERM, _on_sigterm )

    server = Server( proto_in, proto_out, logger, commands )
    logger.info( "engine serving: pid %d, protocol %s, log %s"%(
        os.getpid(), '/'.join( str( v ) for v in bu_proto.SUPPORTED_VERSIONS ), log_path ) )
    bu_log.log_data_layout( logger )
    exit_code = EXIT_OK
    try:
        exit_code = server.serve()
    except KeyboardInterrupt:
        logger.warning( "interrupted, stopping" )
        exit_code = EXIT_INTERRUPTED
    except Terminated:
        logger.warning( "terminated, stopping" )
        exit_code = EXIT_TERMINATED
    finally:
        # A running job stops at its next safe point, keeping its
        # checkpoints, before the streams close.
        try:
            server.stop_jobs()
        except BaseException:
            logger.error( "the job queue did not stop cleanly", exc_info=True )
        try:
            server.stop_models()
        except BaseException:
            logger.error( "the model installer did not stop cleanly", exc_info=True )
        try:
            server.stop_optimizer()
        except BaseException:
            logger.error( "the optimization did not stop cleanly", exc_info=True )
        try:
            server.stop_resources()
        except BaseException:
            logger.error( "the resource sampler did not stop cleanly", exc_info=True )
        try:
            server.stop_catalog()
        except BaseException:
            logger.error( "the catalog did not close cleanly", exc_info=True )
        stray.flush()
        for stream in ( proto_out, proto_in ):
            try:
                stream.close()
            except OSError:
                pass
        logger.info( "engine stopped, exit code %d"%( exit_code, ) )
    return exit_code
