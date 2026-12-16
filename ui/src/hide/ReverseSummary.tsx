import { hasMessage, msgKey, t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import type { LabelView } from '../settings/api';
import type { Editing } from '../settings/draft';
import { FRAME_STYLE_PATH, PERSON_WINDOWS_PATH } from './model';

function part( row: LabelView ): string {
  const key = msgKey( 'hide.summary.parts.', row.label );
  return hasMessage( key ) ? t( key ) : labelName( row.label );
}

function kind( look: unknown ): string {
  if ( Array.isArray( look ) ) {
    const kinds = new Set( look.map( kind ) );
    return kinds.size === 1 ? kind( look[ 0 ] ) : 'mixed';
  }
  return look && typeof look === 'object' && 'type' in look && typeof look.type === 'string' ? look.type : '';
}

function censorLines( rows: LabelView[], independent: boolean, list: Intl.ListFormat ): string[] {
  const groups = new Map<string, string[]>();
  for ( const row of rows ) {
    const style = kind( row.fields[ 'censor_style' ]?.value );
    groups.set( style, [ ...( groups.get( style ) ?? [] ), part( row ) ] );
  }
  return Array.from( groups, ( [ style, parts ] ) =>
    t( 'hide.summary.censor', { style, parts: list.format( parts ), independent: String( independent ) } ) );
}

function explanation( data: Editing ): string {
  const value = ( path: string ) => data.values.get( path )?.value;
  const policy = value( 'reverse.empty_frame' );
  // A pending reset can invalidate every saved label. Never announce stale
  // choices or report a missing engine decision as zero triggers.
  const rows = [ ...data.labels.values() ];
  const waiting = data.draft.count > 0 && data.draft.effective === null;
  if ( waiting || !rows.length || ( policy !== 'passthrough' && policy !== 'obscure' ) || rows.some( row => row.available === undefined || row.triggers_effect === undefined
    || row.triggers_detection === undefined || row.triggers_retained === undefined ) ) {
    const status = data.draft.check.state === 'checking' ? t( 'hide.summary.checking' ) : t( 'hide.summary.unknown' );
    return [ status, t( 'hide.activation.empty', { policy: typeof policy === 'string' ? policy : '' } ) ].join( ' ' );
  }

  const available = rows.filter( row => row.available );
  const censors = available.filter( row => row.rendered && !row.window );
  const list = new Intl.ListFormat( document.documentElement.lang );
  const always = policy === 'obscure';
  if ( !always && !available.some( row => row.triggers_effect ) ) {
    return [ ...censorLines( censors, false, list ), t( 'hide.summary.none' ) ].join( ' ' );
  }

  const frame = value( FRAME_STYLE_PATH );
  const dim = frame && typeof frame === 'object' && 'dim' in frame && typeof frame.dim === 'number' ? frame.dim : 0;
  const effect = t( 'hide.summary.effect', { style: kind( frame ), dim } );
  const lines: string[] = [];
  if ( always ) {
    lines.push( t( 'hide.summary.always', { effect } ) );
  } else {
    const alternatives = new Intl.ListFormat( document.documentElement.lang, { type: 'disjunction' } );
    const names = ( selected: LabelView[] ) => alternatives.format( selected.map( part ) );
    const conditions: string[] = [];
    const detected = available.filter( row => row.triggers_detection );
    const retained = censors.filter( row => row.triggers_retained && !row.triggers_detection );
    const visible = available.filter( row => row.window && row.triggers_retained && !row.triggers_detection );
    if ( detected.length ) { conditions.push( t( 'hide.summary.detect', { parts: names( detected ) } ) ); }
    if ( retained.length ) { conditions.push( t( 'hide.summary.retain', { parts: names( retained ) } ) ); }
    if ( visible.length ) { conditions.push( t( 'hide.summary.visible', { parts: names( visible ) } ) ); }
    lines.push( t( 'hide.summary.when', { effect, conditions: alternatives.format( conditions ) } ) );
    const tracked = detected.filter( row => row.triggers_retained );
    if ( tracked.length ) {
      lines.push( tracked.length === detected.length ? t( 'hide.summary.tracked_all' )
        : t( 'hide.summary.tracked', { parts: names( tracked ) } ) );
    }
  }
  lines.push( ...censorLines( censors.filter( row => always || row.triggers_effect ), false, list ) );
  if ( !always ) { lines.push( ...censorLines( censors.filter( row => !row.triggers_effect ), true, list ) ); }
  const clear = available.filter( row => row.window ).map( part );
  if ( clear.length ) { lines.push( t( 'hide.summary.clear', { parts: list.format( clear ) } ) ); }
  if ( value( PERSON_WINDOWS_PATH ) === true ) { lines.push( t( 'hide.summary.person' ) ); }
  if ( !always ) {
    const hold = value( 'reverse.trigger.hold_seconds' );
    const fade = value( 'reverse.fade_seconds' );
    if ( typeof hold === 'number' && available.some( row => row.triggers_detection || row.window && row.triggers_retained ) ) {
      lines.push( t( 'hide.summary.hold', { hold } ) );
    }
    if ( typeof fade === 'number' ) { lines.push( t( 'hide.summary.fade', { fade } ) ); }
    lines.push( t( 'hide.activation.empty', { policy: typeof policy === 'string' ? policy : '' } ) );
  }
  return lines.join( ' ' );
}

export function ReverseSummary( { data }: { data: Editing } ) {
  return <p className="reverse-summary" role="status" aria-atomic="true">{explanation( data )}</p>;
}
