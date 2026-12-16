"""Run a busy queue's settings dry run in a separate Python interpreter."""

import json
import marshal
import os
import subprocess
import sys

import betautils_protocol as bu_proto

VALIDATION_TIMEOUT_SECONDS = 10


def check( current, text, updates, removals ):
    """Check the saved config with the same defaults the engine started with."""
    # Keep the original literal types, including tuples and numeric dict keys.
    # The baseline comes from the store, independently of any live job overrides.
    command = [ sys.executable, '-B' ]
    if sys.flags.ignore_environment:
        command.append( '-E' )
    command.append( os.path.abspath( __file__ ) )
    try:
        legacy_path = os.fspath( current.legacy_path ) if current.legacy_path is not None else None
        payload = marshal.dumps( ( os.fspath( current.path ), legacy_path, current.base,
                                   text, updates, removals ) )
        result = subprocess.run(
            command, input=payload,
            env=dict( os.environ, BETASUITE_LOCAL_CONFIG='none' ),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            timeout=VALIDATION_TIMEOUT_SECONDS, creationflags=getattr( subprocess, 'CREATE_NO_WINDOW', 0 ),
        )
        return _parse_reply( result.stdout )
    except ( OSError, subprocess.SubprocessError, ValueError, TypeError ) as error:
        # Subprocess exceptions can include captured output. The engine log
        # needs the failure type, without the config passed over the pipe.
        raise RuntimeError( 'Settings validation process failed (%s)' % type( error ).__name__ ) from None


def _parse_reply( raw ):
    from betautils_settings import CACHE_KEYS

    reply = json.loads( raw, parse_constant=bu_proto._reject_constant )
    if isinstance( reply, dict ) and set( reply ) == { 'result' }:
        data = reply['result']
        if ( isinstance( data, dict ) and set( data ) == { 'moves', 'may_move', 'written', 'dry_run' }
             and data['written'] is False and data['dry_run'] is True
             and all( isinstance( data[key], list ) and all( kind in CACHE_KEYS for kind in data[key] )
                      for key in ( 'moves', 'may_move' ) ) ):
            return data
    if isinstance( reply, dict ) and set( reply ) == { 'error' }:
        error = reply['error']
        if ( isinstance( error, dict ) and set( error ) == { 'code', 'params' }
             and error['code'] in ( 'config.invalid', 'config.local_unparsable', 'config.local_unwritable' )
             and isinstance( error['params'], dict ) ):
            if error['code'] == 'config.invalid':
                problems = error['params'].get( 'problems' )
                if not isinstance( problems, list ) or not problems:
                    raise ValueError( 'Invalid settings validation problems' )
                for problem in problems:
                    if ( not isinstance( problem, dict ) or set( problem ) != { 'code', 'params' }
                         or not isinstance( problem['code'], str ) or not isinstance( problem['params'], dict ) ):
                        raise ValueError( 'Invalid settings validation problem' )
                    bu_proto.error( problem['code'], **problem['params'] )
            raise bu_proto.ProtocolError( error['code'], error['params'] )
    raise ValueError( 'Invalid settings validation reply' )


def _reply( request_stream ):
    from betautils_config_store import ConfigStore
    from betautils_serve_config import _edit_at

    path, legacy_path, base, text, updates, removals = marshal.load( request_stream )
    current = ConfigStore( path=path, legacy_path=legacy_path )
    current.base = base
    try:
        return { 'result': _edit_at( current, { 'dry_run': True }, updates, removals, saved_text=text ) }
    except bu_proto.ProtocolError as error:
        return { 'error': error.error }


if __name__ == '__main__':
    from betautils_serve import isolate_stdio

    # Reuse the engine's binary pipes and Windows standard handle setup.
    request_stream, reply_stream, _stray = isolate_stdio()
    with request_stream, reply_stream:
        reply_stream.write( json.dumps( _reply( request_stream ), allow_nan=False ).encode( 'utf-8' ) )
