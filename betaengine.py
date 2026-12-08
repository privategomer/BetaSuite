"""
betaengine.py - The engine as a child process of the desktop UI.

    python betaengine.py serve [--log-file PATH] [--log-level LEVEL]
                               [--console-level LEVEL]

serve speaks the protocol described in protocol/README.md: JSON lines,
commands on stdin, results and events on stdout, logs on stderr and in
the log file. It runs until a shutdown command or the end of its input.
Exit codes: 0 for a clean stop, 2 for a usage error or a failure before
serving started, 130 for SIGINT, 143 for SIGTERM.

The command-line tools (betatv.py, betastare.py) do not go through
here and are unchanged by it.
"""

import argparse
import sys

LEVELS = ( 'trace', 'debug', 'info', 'warn', 'error' )


def build_parser():
    import betautils_version as bu_version
    parser = argparse.ArgumentParser( description="BetaSuite engine for the desktop UI" )
    parser.add_argument( '--version', action='version', version='BetaSuite %s'%( bu_version.get_version(), ) )
    commands = parser.add_subparsers( dest='command', required=True, metavar='COMMAND' )
    serve = commands.add_parser( 'serve', help="speak the engine protocol on stdin and stdout" )
    serve.add_argument( '--log-file', metavar='PATH',
                        help="log file (default: betaconfig's log_path)" )
    serve.add_argument( '--log-level', choices=LEVELS,
                        help="log file level (default: betaconfig's log_level)" )
    serve.add_argument( '--console-level', choices=LEVELS,
                        help="stderr level (default: betaconfig's console_level)" )
    serve.add_argument( '--desktop-version' )
    serve.add_argument( '--desktop-protocol', type=int )
    activate = commands.add_parser( 'activate', help='validate and activate an installed desktop update' )
    activate.add_argument( '--shell-version', required=True )
    activate.add_argument( '--protocol', required=True, type=int )
    activate.add_argument( '--package-set', required=True, choices=('cpu', 'gpu') )
    activate.add_argument( '--model', action='append', default=[] )
    return parser


def main( argv=None ):
    args = build_parser().parse_args( argv )
    if args.command == 'activate':
        import betautils_upgrade_activation
        return betautils_upgrade_activation.run( args )
    if args.command == 'serve':
        import betautils_upgrade_state
        if betautils_upgrade_state.blocks_writes():
            sys.stderr.write( 'BetaSuite has a pending upgrade. Finish installation or run offline recovery.\n' )
            return 2
        import betautils_serve
        if args.desktop_version is not None or args.desktop_protocol is not None:
            try:
                betautils_serve.require_matching_hello( args.desktop_version, args.desktop_protocol )
            except ( ValueError, betautils_serve.bu_proto.ProtocolError ) as error:
                sys.stderr.write( f'BetaSuite desktop and engine are incompatible: {error}\n' )
                return 2
        import betautils_runlock
        return betautils_runlock.run_profile_writer(
            lambda: betautils_serve.run( log_path=args.log_file, log_level=args.log_level,
                                        console_level=args.console_level ) )
    return 2


if __name__ == '__main__':
    raise SystemExit( main() )
