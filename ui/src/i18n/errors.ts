// Words an error code from the engine or the shell: error.<code> in the
// catalog, with the error's parameters as the message's values. A code the
// catalog does not know (a newer engine, say) falls back to error.unknown.
import type { EngineError } from '../engine/client';
import { hasMessage, msgKey, t, type MessageValues } from './format';

function values( params: EngineError[ 'params' ] ): MessageValues {
  const out: Record<string, string | number> = {};
  for ( const [ name, value ] of Object.entries( params ) ) {
    out[ name ] = typeof value === 'number' || typeof value === 'string' ? value : JSON.stringify( value );
  }
  return out;
}

function singleError( error: EngineError ): string {
  const key = msgKey( 'error.', error.code );
  const index = error.params[ 'index' ];
  const params = error.code === 'job.no_such_file' && typeof index === 'number'
    ? { ...error.params, index: index + 1 }
    : error.params;
  const text = hasMessage( key ) ? t( key, { code: error.code, ...values( params ) } ) : key;
  return text === key ? t( 'error.unknown', { code: error.code } ) : text;
}

// One problem from config.invalid: a rule by its own wording, anything
// else through the error catalog.
export function problemText( problem: EngineError ): string {
  if ( problem.code === 'config.rule' ) {
    const rule = problem.params[ 'rule' ];
    if ( typeof rule === 'string' && hasMessage( msgKey( 'rule.', rule ) ) ) {
      return t( msgKey( 'rule.', rule ), values( problem.params ) );
    }
  }
  return singleError( problem );
}

// The problems a failed config.set or config.reset carries, one per line.
export function failureLines( error: EngineError ): string[] {
  if ( error.code === 'config.invalid' ) {
    const problems = error.params[ 'problems' ];
    if ( Array.isArray( problems ) && problems.length > 0 && problems.every( isError ) ) {
      return problems.map( problemText );
    }
  }
  return [ error.code === 'config.rule' && typeof error.params[ 'comparison_value' ] === 'number'
    ? problemText( error ) : singleError( error ) ];
}

function isError( value: unknown ): value is EngineError {
  return typeof value === 'object' && value !== null && 'code' in value && typeof value.code === 'string'
    && 'params' in value && typeof value.params === 'object' && value.params !== null;
}

export function errorText( error: EngineError ): string {
  return failureLines( error ).join( '\n' );
}
