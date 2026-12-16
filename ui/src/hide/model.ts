// The what-to-hide screen's model. Everything about labels, models, presets
// and art styles comes from the engine as data (config.schema and
// config.get), so a newer model's labels, a new preset or a new art style
// shows up here with no code change. Pure functions only.

import type { LabelView } from '../settings/api';
import type { Loaded } from '../settings/draft';

// Some older engines omit label views while busy. The saved backend row
// can differ from the effective backend when the engine has an override.
export function unavailableReason( data: Loaded, label: string ): LabelView['unavailable'] {
  const view = data.labels.get( label );
  if ( view?.available === true ) { return undefined; }
  if ( view?.available === false ) { return view.unavailable ?? { code: 'other', params: {} }; }
  if ( Object.values( data.schema.backends ?? {} ).some( backend => !backend.labels.includes( label ) ) ) {
    return { code: 'unknown_availability', params: {} };
  }
  return undefined;
}

export type Sex = 'female' | 'male';
export type View = 'front' | 'back';
export type Dress = 'unclothed' | 'clothed';

export interface LabelInfo {
  readonly id: string;
  readonly part: string;
  readonly state: string;
  readonly sex: string;
  readonly view: string;
}

export interface Preset {
  readonly id: string;
  readonly version: number;
  readonly name_key?: string;
  readonly name?: string;
  readonly style: unknown;
  // Offered only for these labels (stickers tagged for them); absent: every label.
  readonly labels?: readonly string[];
}

export function presetsFor( presets: readonly Preset[], label: string ): Preset[] {
  return presets.filter( ( preset ) => preset.labels === undefined || preset.labels.includes( label ) );
}

export const ITEMS_PATH = 'items_to_censor';
export const ART_STYLE_PATH = 'art_style';
export const DEFAULT_ART_STYLE = 'flat';

export function stylePath( label: string ): string {
  return `item_overrides.${label}.censor_style`;
}

// The figure sex a label's art is drawn on: its own when the model ties it
// to one, else whichever figure is showing. One switch either way.
export function tileSex( label: LabelInfo, figure: Sex ): Sex {
  return label.sex === 'female' || label.sex === 'male' ? label.sex : figure;
}

export function tileItem( label: LabelInfo, figure: Sex ): string {
  return `tile.${label.id}.${tileSex( label, figure )}`;
}

export function figureItem( sex: Sex, view: View, dress: Dress ): string {
  return `figure.${sex}.${view}.${dress}`;
}

// The figure that shows a label: covered labels on the clothed figure.
export function dressFor( label: LabelInfo, current: Dress ): Dress {
  if ( label.state === 'covered' ) {
    return 'clothed';
  }
  if ( label.state === 'exposed' ) {
    return 'unclothed';
  }
  return current;
}

// Labels grouped by body part, in the engine's display order.
export function byPart( labels: readonly LabelInfo[] ): { part: string; labels: LabelInfo[] }[] {
  const groups: { part: string; labels: LabelInfo[] }[] = [];
  for ( const label of labels ) {
    const last = groups.at( -1 );
    if ( last?.part === label.part ) {
      last.labels.push( label );
    } else {
      groups.push( { part: label.part, labels: [ label ] } );
    }
  }
  return groups;
}

// JSON with object keys in a fixed order, so two equal values compare
// equal whatever order their keys came in.
export function canonical( value: unknown ): string {
  if ( Array.isArray( value ) ) {
    return `[${value.map( canonical ).join( ',' )}]`;
  }
  if ( typeof value === 'object' && value !== null ) {
    const entries = Object.entries( value as Record<string, unknown> ).sort( ( [ a ], [ b ] ) => ( a < b ? -1 : a > b ? 1 : 0 ) );
    return `{${entries.map( ( [ key, item ] ) => `${JSON.stringify( key )}:${canonical( item )}` ).join( ',' )}}`;
  }
  return value === undefined ? 'null' : JSON.stringify( value );
}

export function matchingPreset( style: unknown, presets: readonly Preset[] ): Preset | null {
  const wanted = canonical( style );
  return presets.find( ( preset ) => canonical( preset.style ) === wanted ) ?? null;
}

export function withLabel( items: readonly string[], label: string, on: boolean ): string[] {
  const rest = items.filter( ( item ) => item !== label );
  return on ? [ ...rest, label ] : rest;
}

// A box as percentages of its image, for an overlay that scales with it.
export function boxPercent( box: { x: number; y: number; w: number; h: number }, width: number, height: number ) {
  return {
    insetInlineStart: `${String( ( box.x / width ) * 100 )}%`,
    insetBlockStart: `${String( ( box.y / height ) * 100 )}%`,
    inlineSize: `${String( ( box.w / width ) * 100 )}%`,
    blockSize: `${String( ( box.h / height ) * 100 )}%`,
  };
}

// --- reverse mode ------------------------------------------------------------
// The role controls how a part is drawn. Explicit triggers are independent
// of this choice, including when a window opts out of activation.

export type Role = 'show' | 'hide' | 'ignore';
export const ROLES: readonly Role[] = [ 'show', 'hide', 'ignore' ];
export const REVERSE_PATH = 'reverse.enabled';
export const CENSORED_PATH = 'reverse.censor.labels';
export const FRAME_STYLE_PATH = 'reverse.frame_style';
export const PERSON_WINDOWS_PATH = 'reverse.person_windows.enabled';
export const SHOW_STYLE = { type: 'show' } as const;

// Removing a window resets every field so the engine prunes the entry.
export function showPath( label: string ): string {
  return `reverse.windows.${label}.censor_style`;
}

export function activationPath( label: string ): string {
  return `reverse.windows.${label}.activates_background`;
}

export function activatesBackground( data: Loaded, label: string, pending: HeldChanges ): boolean {
  const explicit = data.values.get( triggerPath( label ) )?.value;
  if ( typeof explicit === 'boolean' ) { return explicit; }
  const path = activationPath( label );
  // During a dry run the label view can still describe the saved window.
  if ( pending[ path ] === undefined ) {
    const resolved = data.labels.get( label )?.activates_background;
    if ( resolved !== undefined ) { return resolved; }
  }
  return data.values.get( path )?.value === true;
}

export function windowLabel( path: string ): string | null {
  const match = /^reverse\.windows\.([^.]+)\./.exec( path );
  return match?.[ 1 ] ?? null;
}

export function nextRole( role: Role ): Role {
  return ROLES[ ( ROLES.indexOf( role ) + 1 ) % ROLES.length ] ?? 'show';
}

// A held change: a value to set, or a setting to remove from the local config.
export type Held = { readonly set: unknown; readonly origin?: 'initialTrigger' | 'censorTransfer' } | { readonly reset: true };
// Keep inactive edits on the reviewed draft, even when it has no active
// paths. A symbol survives draft spreads but stays out of Object.keys,
// Object.entries and JSON. Apply and Discard replace the whole draft.
const suspendedWindows = Symbol();
const inheritLabels = Symbol();
export type HeldChanges = Readonly<Record<string, Held>> & {
  readonly [suspendedWindows]?: ReadonlyMap<string, readonly [string, Held][]>;
  readonly [inheritLabels]?: true;
};

export function suspendedLabels( held: HeldChanges ): string[] {
  return Array.from( held[ suspendedWindows ]?.keys() ?? [] );
}

export function heldValues( held: HeldChanges ): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for ( const [ path, change ] of Object.entries( held ) ) {
    if ( 'set' in change ) {
      out[ path ] = change.set;
    }
  }
  return out;
}

export function heldResets( held: HeldChanges ): string[] {
  return Object.entries( held ).filter( ( [ , change ] ) => 'reset' in change ).map( ( [ path ] ) => path );
}

export interface ReverseState {
  readonly windows: ReadonlySet<string>;
  readonly censored: ReadonlySet<string>;
}

// Each saved window's label with the paths it is set by.
export type SavedWindows = ReadonlyMap<string, readonly string[]>;

export function savedWindows( paths: Iterable<string>, views: Iterable<LabelView> = [] ): Map<string, string[]> {
  const out = new Map<string, string[]>();
  for ( const path of paths ) {
    const label = windowLabel( path );
    if ( label !== null ) {
      out.set( label, [ ...( out.get( label ) ?? [] ), path ] );
    }
  }
  // An empty legacy window inherits every field and has no settings row.
  // Resetting its implicit style lets the engine prune the empty entry.
  for ( const view of views ) {
    if ( view.window && !out.has( view.label ) ) { out.set( view.label, [ showPath( view.label ) ] ); }
  }
  return out;
}

function labelSet( value: unknown, fallback: readonly string[] ): Set<string> {
  return new Set( Array.isArray( value ) ? value.filter( ( item ): item is string => typeof item === 'string' ) : fallback );
}

// The roles as they would be with the held changes applied. censoredSaved
// is reverse.censor.labels as saved (null: items_to_censor, given as items).
export function reverseState( saved: SavedWindows, censoredSaved: unknown, items: readonly string[], held: HeldChanges ): ReverseState {
  // A reset removes just one field. Other fields can still define a window.
  const paths = new Set( [ ...saved.values() ].flat() );
  for ( const [ path, change ] of Object.entries( held ) ) {
    if ( 'set' in change ) { paths.add( path ); } else { paths.delete( path ); }
  }
  const windows = new Set( savedWindows( paths ).keys() );
  const edit = held[ CENSORED_PATH ];
  const labels = edit === undefined ? censoredSaved : 'set' in edit ? edit.set : null;
  return { windows, censored: labelSet( labels, items ) };
}

export function roleOf( label: string, state: ReverseState ): Role {
  if ( state.windows.has( label ) ) {
    return 'show';
  }
  return state.censored.has( label ) ? 'hide' : 'ignore';
}

function sameSet( a: ReadonlySet<string>, b: ReadonlySet<string> ): boolean {
  return a.size === b.size && [ ...a ].every( ( item ) => b.has( item ) );
}

// Only string paths participate in validation, rendering and writes.
function changes( active: ReadonlyMap<string, Held>, windows: HeldChanges[ typeof suspendedWindows ], inherit: boolean ): HeldChanges {
  return {
    ...Object.fromEntries( active ),
    ...( windows?.size && { [suspendedWindows]: windows } ),
    ...( inherit && { [inheritLabels]: true as const } ),
  };
}

export function without( held: HeldChanges, ...paths: string[] ): HeldChanges {
  const active = new Map( Object.entries( held ) );
  for ( const path of paths ) { active.delete( path ); }
  return changes( active, held[ suspendedWindows ], held[ inheritLabels ] === true && !paths.includes( CENSORED_PATH ) );
}

export function triggerPath( label: string ): string {
  return `reverse.trigger.overrides.${label}`;
}

// Move the whole override in the same transaction as its selection. The
// saved side stays intact so undo can drop redundant sets and resets.
export function reconcileCensors( saved: Loaded, previous: HeldChanges, next: HeldChanges ): HeldChanges {
  if ( previous[ CENSORED_PATH ] === next[ CENSORED_PATH ] && previous[ ITEMS_PATH ] === next[ ITEMS_PATH ] ) {
    return next;
  }
  const value = ( edits: HeldChanges, path: string ) => {
    const change = edits[ path ];
    const row = saved.values.get( path );
    return change === undefined ? row?.value : 'set' in change ? change.set : row?.default;
  };
  const selection = ( edits: HeldChanges ) => labelSet( value( edits, CENSORED_PATH ) ?? value( edits, ITEMS_PATH ), [] );
  const before = selection( previous );
  const after = selection( next );
  const original = selection( {} );
  const edits = new Map( Object.entries( next ) );
  const update = ( path: string, wanted: unknown ) => {
    const row = saved.values.get( path );
    if ( wanted === undefined ) {
      if ( row?.source === 'local' ) { edits.set( path, { reset: true } ); }
      else { edits.delete( path ); }
    } else if ( row && canonical( row.value ) === canonical( wanted ) ) { edits.delete( path ); }
    else { edits.set( path, { set: wanted, origin: 'censorTransfer' } ); }
  };
  for ( const label of new Set( [ ...before, ...after ] ) ) {
    if ( before.has( label ) === after.has( label ) ) { continue; }
    const prefix = `reverse.censor.overrides.${label}.`;
    const inactive = `reverse.censor.inactive.${label}`;
    const flag = triggerPath( label );
    const choice = next[ flag ];
    if ( after.has( label ) ) {
      const remembered = value( next, inactive );
      if ( remembered && typeof remembered === 'object' ) {
        for ( const [ field, setting ] of Object.entries( remembered ) ) { update( prefix + field, setting ); }
        update( inactive, undefined );
      }
      // Inheritance already selects both unless a separate detection list excludes this part.
      const listed = value( next, 'reverse.trigger.labels' );
      const selectionEdit = next[ CENSORED_PATH ];
      const picked = selectionEdit && 'set' in selectionEdit && Array.isArray( selectionEdit.set );
      if ( picked && !original.has( label ) && !choice && !saved.values.has( flag )
        && Array.isArray( listed ) && !listed.includes( label ) ) {
        edits.set( flag, { set: true, origin: 'initialTrigger' } );
      }
    } else {
      const settings: Record<string, unknown> = {};
      for ( const path of new Set( [ ...saved.values.keys(), ...edits.keys() ] ) ) {
        if ( !path.startsWith( prefix ) ) { continue; }
        const current = value( next, path );
        if ( current !== undefined ) { settings[ path.slice( prefix.length ) ] = current; }
        update( path, undefined );
      }
      update( inactive, Object.keys( settings ).length ? settings : undefined );
      if ( choice && 'set' in choice && choice.origin === 'initialTrigger' ) { edits.delete( flag ); }
    }
  }
  return changes( edits, next[ suspendedWindows ], next[ inheritLabels ] === true );
}

// The held changes with one label given a role. A change that brings a
// setting back to what is saved is dropped rather than held.
export function withRole( held: HeldChanges, label: string, role: Role, saved: SavedWindows, censoredSaved: unknown,
  items: readonly string[] ): HeldChanges {
  const state = reverseState( saved, censoredSaved, items, held );
  const active = new Map( Object.entries( held ) );
  const suspended = new Map( held[ suspendedWindows ] );
  if ( ( role === 'show' ) !== state.windows.has( label ) ) {
    const edits = [ ...active ].filter( ( [ path ] ) => windowLabel( path ) === label );
    for ( const [ path ] of edits ) { active.delete( path ); }
    if ( role === 'show' ) {
      const restore = suspended.get( label );
      suspended.delete( label );
      if ( restore ) {
        for ( const [ path, change ] of restore ) { active.set( path, change ); }
      } else if ( !saved.has( label ) ) {
        active.set( showPath( label ), { set: SHOW_STYLE } );
        active.set( activationPath( label ), { set: true } );
      }
    } else {
      // Show recreates a plain new window. Only keep actual customizations,
      // including explicit resets, before generating the removal resets.
      const customized = saved.has( label ) || edits.some( ( [ path, edit ] ) => {
        if ( 'reset' in edit ) { return true; }
        if ( path === activationPath( label ) ) { return edit.set !== true; }
        return path !== showPath( label ) || canonical( edit.set ) !== canonical( SHOW_STYLE );
      } );
      if ( edits.length && customized ) { suspended.set( label, edits ); }
      for ( const path of saved.get( label ) ?? [] ) { active.set( path, { reset: true } ); }
    }
  }
  const censored = new Set( state.censored );
  if ( role === 'hide' ) {
    censored.add( label );
  } else {
    censored.delete( label );
  }
  // Temporarily censoring a part needs an explicit list. Returning to the
  // inherited selection must restore a pending reset.
  let inherit = held[ inheritLabels ] === true;
  if ( !sameSet( censored, state.censored ) ) {
    const previous = active.get( CENSORED_PATH );
    if ( previous && 'reset' in previous ) { inherit = true; }
    if ( inherit && sameSet( censored, new Set( items ) ) ) {
      active.set( CENSORED_PATH, { reset: true } );
      inherit = false;
    } else if ( sameSet( censored, labelSet( censoredSaved, items ) ) ) {
      active.delete( CENSORED_PATH );
    } else {
      active.set( CENSORED_PATH, { set: [ ...censored ].sort() } );
    }
  }
  return changes( active, suspended, inherit );
}

// The tile nearest in a direction, by where tiles sit on screen: the grid
// wraps and is split by part headings, so rows are not a fixed width.
export interface Rect { readonly left: number; readonly top: number; readonly width: number; readonly height: number }

export function neighbour( rects: readonly Rect[], from: number, direction: 'up' | 'down' ): number {
  const here = rects[ from ];
  if ( here === undefined ) {
    return from;
  }
  const centre = here.left + here.width / 2;
  let best = from;
  let bestScore = Infinity;
  rects.forEach( ( rect, index ) => {
    const dy = direction === 'down' ? rect.top - here.top : here.top - rect.top;
    if ( index === from || dy < here.height / 2 ) {
      return;
    }
    const score = dy * 1000 + Math.abs( rect.left + rect.width / 2 - centre );
    if ( score < bestScore ) {
      bestScore = score;
      best = index;
    }
  } );
  return best;
}
