// What to hide: the figures (a live preview and a click target), a tile per
// label (the list form and the keyboard path), the art style, and a look
// per label. Both the figures and the tiles drive the same switches.
//
// Two modes. Normal mode hides the parts switched on. Reverse mode obscures
// the whole frame while something it censors is on screen, and each part
// is shown through a window, hidden inside with its own look, or ignored
// (left under the frame style). The figures and tiles are drawn in the
// mode shown, by the engine's own code (preview.look).
//
// A change is held as pending until applied: the pictures show it at once
// (preview.look with the pending values as per-run overrides, and removed
// settings as resets) and the bar says what applying it costs (a config.set
// dry run), as every setting does before it is written. The art style is
// applied straight away, since it costs nothing.
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { t, hasMessage, msgKey } from '../i18n/format';
import { errorText } from '../i18n/errors';
import { labelName, unavailableText } from '../i18n/labels';
import { describeError, log } from '../log';
import { setValues } from '../settings/api';
import type { EditorContext } from '../settings/editors';
import { CostNotice, refusal, type Check } from '../settings/SettingRow';
import { SettingsFold } from '../settings/SettingsFold';
import { useSettings, type Loaded } from '../settings/useSettings';
import { setGuard } from '../unsaved';
import type { PreviewRequest } from './api';
import {
  ART_STYLE_PATH, boxPercent, byPart, CENSORED_PATH, DEFAULT_ART_STYLE, dressFor, figureItem, FRAME_STYLE_PATH, heldResets, heldValues,
  ITEMS_PATH, matchingPreset, neighbour, presetsFor, nextRole, PERSON_WINDOWS_PATH, REVERSE_PATH, reverseState, roleOf, savedWindows, stylePath,
  tileItem, tileSex, windowLabel, withLabel, without, withRole,
  type Dress, type HeldChanges, type LabelInfo, type Preset, type Role, type Sex, type View,
} from './model';
import { PersonWindows } from './PersonWindows';
import { StyleEditor } from './StyleEditor';
import { usePreviews, type Drawn } from './usePreviews';

const DRY_RUN_DELAY_MS = 300;

// What the first run starts from and what its Skip writes: the two labels
// the shipped tuning covers. The shipped config censors nothing; the app
// asks on its first run instead.
export const FIRST_RUN_ITEMS: readonly string[] = [ 'exposed_vulva', 'exposed_breast' ];

// kept: the user already had a choice, so nothing was written.
export type FirstRunAnswer = 'chosen' | 'skipped' | 'kept';
const VIEWS: readonly View[] = [ 'front', 'back' ];
const CUSTOM = '';
type Mode = 'normal' | 'reverse';

function presetName( preset: Preset ): string {
  if ( preset.name !== undefined ) {
    return preset.name;
  }
  const key = msgKey( 'look.preset.', preset.id );
  return hasMessage( key ) ? t( key ) : preset.id;
}

function styleName( id: string ): string {
  const key = msgKey( 'art_style.', id );
  return hasMessage( key ) ? t( key ) : id;
}

function partName( part: string ): string {
  const key = msgKey( 'hide.part.', part );
  return hasMessage( key ) ? t( key ) : part;
}

function roleName( role: Role ): string {
  return t( msgKey( 'hide.role.', role ) );
}

// The labels the engine describes; from an older engine, just their ids.
function labelsOf( data: Loaded ): LabelInfo[] {
  if ( data.schema.labels !== undefined ) {
    return [ ...data.schema.labels ];
  }
  return ( data.schema.placeholders[ '<label>' ] ?? [] ).map( ( id ) => ( { id, part: 'other', state: 'none', sex: 'any', view: 'front' } ) );
}

function stringList( value: unknown ): string[] {
  return Array.isArray( value ) ? value.filter( ( item ): item is string => typeof item === 'string' ) : [];
}

interface Toggle<T extends string> {
  readonly legend: string;
  readonly value: T;
  readonly options: readonly { readonly id: T; readonly label: string }[];
  readonly onChange: ( value: T ) => void;
}

function Segmented<T extends string>( { legend, value, options, onChange }: Toggle<T> ) {
  const name = useId();
  return (
    <fieldset className="segmented">
      <legend>{legend}</legend>
      {options.map( ( option ) => (
        <label key={option.id} className={option.id === value ? 'selected' : undefined}>
          <input type="radio" name={name} value={option.id} checked={option.id === value} onChange={() => { onChange( option.id ); }} />
          {option.label}
        </label>
      ) )}
    </fieldset>
  );
}

interface FigureProps {
  readonly view: View;
  readonly drawn: Drawn | undefined;
  readonly alt: string;
  // A label's state on the figure: on (hidden) or off in normal mode, its role in reverse mode.
  readonly stateOf: ( label: string ) => { readonly on: boolean; readonly role?: Role };
  readonly available: ( label: string ) => boolean;
  readonly focused: string | null;
  readonly onToggle: ( label: string ) => void;
}

function Figure( { view, drawn, alt, stateOf, available, focused, onToggle }: FigureProps ) {
  return (
    <figure className="hide-figure" data-view={view}>
      <div className="hide-figure-frame">
        {drawn === undefined ? <div className="hide-figure-placeholder" /> : <img src={drawn.url} alt={alt} />}
        {drawn?.result.boxes.map( ( box ) => {
          const state = stateOf( box.label );
          return (
            // The tiles are the keyboard path; these spots are for the pointer.
            <button
              key={`${box.label}-${String( box.x )}-${String( box.y )}`}
              type="button"
              tabIndex={-1}
              className={`hotspot${state.on ? ' on' : ''}${state.role !== undefined ? ` role-${state.role}` : ''}${focused === box.label ? ' focused' : ''}`}
              style={boxPercent( box, drawn.result.width, drawn.result.height )}
              disabled={!available( box.label )}
              aria-pressed={state.role === undefined ? state.on : undefined}
              aria-label={state.role === undefined ? t( 'hide.figure.spot', { label: labelName( box.label ) } )
                : t( 'hide.figure.spot_role', { label: labelName( box.label ), role: roleName( state.role ) } )}
              onClick={() => { onToggle( box.label ); }}
            />
          );
        } )}
      </div>
      <figcaption>{view === 'front' ? t( 'hide.figure.front' ) : t( 'hide.figure.back' )}</figcaption>
    </figure>
  );
}

interface TileProps {
  readonly label: LabelInfo;
  readonly index: number;
  readonly active: boolean;
  readonly drawn: Drawn | undefined;
  readonly missing: boolean;
  readonly on: boolean;
  // Set in reverse mode: the tile shows the label's role instead of on and off.
  readonly role: Role | undefined;
  readonly style: unknown;
  readonly presets: readonly Preset[];
  readonly unavailable: { code: string; params: Readonly<Record<string, unknown>> } | undefined;
  readonly onToggle: () => void;
  readonly onPreset: ( preset: Preset ) => void;
  readonly onFocusTile: ( index: number ) => void;
  readonly onKey: ( event: KeyboardEvent<HTMLElement> ) => void;
}

function Tile( { label, index, active, drawn, missing, on, role, style, presets, unavailable, onToggle, onPreset, onFocusTile, onKey }: TileProps ) {
  const id = useId();
  const name = labelName( label.id );
  const preset = matchingPreset( style, presets );
  const why = unavailable !== undefined ? `${id}-why` : undefined;
  // In reverse mode a look applies only to a part hidden inside.
  const showLook = role === undefined || role === 'hide';
  const stateClass = role === undefined ? ( on ? ' on' : '' ) : ` role-${role}`;
  return (
    <div className={`hide-tile${stateClass}${unavailable !== undefined ? ' unavailable' : ''}`} data-label={label.id}>
      <div className="hide-tile-art">
        {drawn !== undefined && !missing
          ? <img src={drawn.url} alt={t( 'hide.tile.alt', { label: name } )} />
          : <div className="hide-tile-placeholder">{missing ? t( 'hide.tile.no_art' ) : null}</div>}
      </div>
      {role === undefined
        ? (
          <label className="hide-tile-switch">
            <input
              type="checkbox"
              data-tile-index={index}
              tabIndex={active ? 0 : -1}
              checked={on}
              // Not disabled: a disabled control cannot take focus, and the
              // keyboard path must reach the tile to hear why it is off.
              aria-disabled={unavailable !== undefined}
              aria-describedby={why}
              aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Home End"
              onChange={onToggle}
              onFocus={() => { onFocusTile( index ); }}
              onKeyDown={onKey}
            />
            <span>{name}</span>
          </label>
        )
        : (
          <div className="hide-tile-role">
            <span>{name}</span>
            {/* One control per tile, as the checkbox is: each press moves to the next role. */}
            <button
              type="button"
              data-tile-index={index}
              tabIndex={active ? 0 : -1}
              aria-disabled={unavailable !== undefined}
              aria-describedby={why}
              aria-label={t( 'hide.tile.role_label', { label: name, role: roleName( role ) } )}
              aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Home End"
              onClick={onToggle}
              onFocus={() => { onFocusTile( index ); }}
              onKeyDown={onKey}
            >
              {roleName( role )}
            </button>
          </div>
        )}
      {showLook && (
        <label className="hide-tile-look">
          <span>{t( 'hide.tile.look' )}</span>
          <select
            tabIndex={active ? 0 : -1}
            value={preset?.id ?? CUSTOM}
            aria-disabled={unavailable !== undefined}
            aria-describedby={why}
            onFocus={() => { onFocusTile( index ); }}
            onChange={( event ) => {
              if ( unavailable !== undefined ) {
                return;
              }
              const chosen = presets.find( ( item ) => item.id === event.target.value );
              if ( chosen !== undefined ) {
                onPreset( chosen );
              }
            }}
          >
            {presets.map( ( item ) => <option key={item.id} value={item.id}>{presetName( item )}</option> )}
            {preset === null && <option value={CUSTOM} disabled>{t( 'hide.look.custom' )}</option>}
          </select>
        </label>
      )}
      {unavailable !== undefined && <p id={why} className="hide-tile-note">{unavailableText( unavailable )}</p>}
    </div>
  );
}

interface ScreenProps {
  readonly data: Loaded;
  readonly onHelp: ( anchor: string ) => void;
  readonly reload: () => void;
  // The first run's version: no unsaved-changes guard, no mode switch, no
  // "More" fold, and Done and Skip instead of Apply. onDone runs once the
  // answer is written.
  readonly firstRun?: { readonly onDone: ( answer: FirstRunAnswer ) => void };
}

// Paths the reverse panel shows itself, left out of its settings fold.
const REVERSE_SHOWN = [ REVERSE_PATH, CENSORED_PATH, FRAME_STYLE_PATH, PERSON_WINDOWS_PATH ];

function Screen( { data, onHelp, reload, firstRun }: ScreenProps ) {
  const labels = useMemo( () => labelsOf( data ), [ data ] );
  const presets = useMemo( () => [ ...( data.schema.presets ?? [] ) ], [ data ] );
  const groups = useMemo( () => byPart( labels ), [ labels ] );
  // Tiles in the order they are shown, which the arrow keys follow.
  const ordered = useMemo( () => groups.flatMap( ( group ) => group.labels ), [ groups ] );
  const position = useMemo( () => new Map( ordered.map( ( label, at ) => [ label.id, at ] ) ), [ ordered ] );
  const styleChoices = useMemo( () => {
    const entry = data.schema.settings.find( ( setting ) => setting.path === ART_STYLE_PATH );
    return stringList( entry?.choices );
  }, [ data ] );
  const windowsSaved = useMemo( () => savedWindows( data.values.keys() ), [ data ] );
  const saved = data.values.get( ART_STYLE_PATH )?.value;
  const [ artStyle, setArtStyle ] = useState( typeof saved === 'string' ? saved : DEFAULT_ART_STYLE );
  const [ sex, setSex ] = useState<Sex>( 'female' );
  const [ dress, setDress ] = useState<Dress>( 'unclothed' );
  const [ pending, setPending ] = useState<HeldChanges>( (): HeldChanges => (
    firstRun !== undefined && stringList( data.values.get( ITEMS_PATH )?.value ).length === 0
      ? { [ ITEMS_PATH ]: { set: [ ...FIRST_RUN_ITEMS ] } } : {} ) );
  const [ firstRunError, setFirstRunError ] = useState<readonly string[] | null>( null );
  const [ active, setActive ] = useState( 0 );
  const [ focused, setFocused ] = useState<string | null>( null );
  const [ answer, setAnswer ] = useState<{ readonly to: HeldChanges; readonly check: Check } | null>( null );
  const [ applying, setApplying ] = useState( false );
  const grid = useRef<HTMLDivElement>( null );
  const frameEditorId = useId();

  const values = useMemo( () => heldValues( pending ), [ pending ] );
  const resets = useMemo( () => heldResets( pending ), [ pending ] );
  // A setting as it would be once the pending changes are applied.
  const current = useCallback( ( path: string ): unknown => {
    const held = pending[ path ];
    return held !== undefined && 'set' in held ? held.set : data.values.get( path )?.value;
  }, [ pending, data ] );

  const items = stringList( current( ITEMS_PATH ) );
  const hidden = useMemo( () => new Set( items ), [ items ] );
  const mode: Mode = current( REVERSE_PATH ) === true ? 'reverse' : 'normal';
  const censoredSaved = data.values.get( CENSORED_PATH )?.value ?? null;
  const reverse = useMemo( () => reverseState( windowsSaved, censoredSaved, items, pending ), [ windowsSaved, censoredSaved, items, pending ] );
  const roleFor = ( label: string ): Role | undefined => ( mode === 'reverse' ? roleOf( label, reverse ) : undefined );
  const view = ( label: string ) => data.labels.get( label );
  const available = useCallback( ( label: string ) => data.labels.get( label )?.available !== false, [ data ] );
  const styleOf = ( label: string ) => {
    const held = pending[ stylePath( label ) ];
    return held !== undefined && 'set' in held ? held.set : view( label )?.fields[ 'censor_style' ]?.value;
  };

  const requests = useMemo( () => {
    const out = new Map<string, PreviewRequest>();
    const reverseDrawn = mode === 'reverse' ? { mode: 'reverse' as const } : {};
    for ( const side of VIEWS ) {
      out.set( `figure.${side}`, { art: { style: artStyle, item: figureItem( sex, side, dress ) }, ...reverseDrawn } );
    }
    for ( const label of labels ) {
      // In reverse mode a tile shows its part inside an obscured frame, as
      // its role leaves it: clear, in its look, or under the frame style.
      out.set( `tile.${label.id}`, mode === 'reverse'
        ? { art: { style: artStyle, item: tileItem( label, sex ) }, mode: 'reverse', frame: 'on' }
        : { art: { style: artStyle, item: tileItem( label, sex ) }, labels: [ label.id ] } );
    }
    for ( const choice of styleChoices ) {
      out.set( `style.${choice}`, { art: { style: choice, item: figureItem( sex, 'front', dress ) } } );
    }
    return out;
  }, [ artStyle, sex, dress, labels, styleChoices, mode ] );
  const previews = usePreviews( requests, values, true, resets );

  // What applying the pending changes would cost, asked as a dry run.
  useEffect( () => {
    if ( Object.keys( pending ).length === 0 ) {
      return undefined;
    }
    let live = true;
    const timer = window.setTimeout( () => {
      setValues( values, true, resets ).then(
        ( change ) => { if ( live ) { setAnswer( { to: pending, check: { state: 'ok', change } } ); } },
        ( error: unknown ) => { if ( live ) { setAnswer( { to: pending, check: refusal( error ) } ); } },
      );
    }, DRY_RUN_DELAY_MS );
    return () => { live = false; window.clearTimeout( timer ); };
  }, [ pending, values, resets ] );
  // Counted in parts: each label switched or given another role, and each
  // other setting changed.
  const savedItems = new Set( stringList( data.values.get( ITEMS_PATH )?.value ) );
  const savedReverse = reverseState( windowsSaved, censoredSaved, [ ...savedItems ], {} );
  const roleChanges = Object.keys( pending ).some( ( path ) => path === CENSORED_PATH || windowLabel( path ) !== null )
    ? labels.filter( ( label ) => roleOf( label.id, reverse ) !== roleOf( label.id, savedReverse ) ).length : 0;
  const pendingCount = Object.keys( pending ).filter( ( path ) => path !== ITEMS_PATH && path !== CENSORED_PATH && windowLabel( path ) === null ).length
    + ( ITEMS_PATH in pending ? [ ...new Set( [ ...savedItems, ...items ] ) ].filter( ( label ) => savedItems.has( label ) !== hidden.has( label ) ).length : 0 )
    + roleChanges;
  const check: Check = useMemo( () => ( Object.keys( pending ).length === 0 ? { state: 'idle' }
    : answer?.to === pending ? answer.check : { state: 'checking' } ), [ answer, pending ] );

  const change = ( path: string, value: unknown ) => {
    setPending( ( previous ) => {
      const held = path.startsWith( 'item_overrides.' ) ? view( path.split( '.' )[ 1 ] ?? '' )?.fields[ 'censor_style' ]?.value
        : data.values.get( path )?.value;
      // Back to what is saved: nothing pending for this path.
      return JSON.stringify( held ) === JSON.stringify( value ) ? without( previous, path ) : { ...previous, [ path ]: { set: value } };
    } );
  };
  const toggle = ( label: string ) => {
    if ( !available( label ) ) {
      return;
    }
    if ( mode === 'reverse' ) {
      const role = nextRole( roleOf( label, reverse ) );
      log.info( `what to hide: ${label} ${role} in reverse mode (pending)` );
      setPending( ( previous ) => withRole( previous, label, role, windowsSaved, censoredSaved, items ) );
      return;
    }
    log.info( `what to hide: ${label} ${hidden.has( label ) ? 'off' : 'on'} (pending)` );
    change( ITEMS_PATH, withLabel( items, label, !hidden.has( label ) ) );
  };
  const pickPreset = ( label: string, preset: Preset ) => {
    log.info( `what to hide: ${label} look ${preset.id} (pending)` );
    change( stylePath( label ), preset.style );
  };
  const chooseMode = ( next: Mode ) => {
    log.info( `what to hide: ${next} mode (pending)` );
    change( REVERSE_PATH, next === 'reverse' );
  };
  // Resolves true once written; false when the engine refused it.
  const apply = useCallback( (): Promise<boolean> => {
    setApplying( true );
    log.info( `what to hide: applying ${Object.keys( pending ).join( ', ' )}` );
    return setValues( values, false, resets ).then(
      () => { setPending( {} ); reload(); return true; },
      ( error: unknown ) => { setAnswer( { to: pending, check: refusal( error ) } ); return false; },
    ).finally( () => { setApplying( false ); } );
  }, [ pending, values, resets, reload ] );
  const discard = useCallback( () => { setPending( {} ); }, [] );

  // While changes are pending, leaving the screen or closing the window
  // asks first (App, unsaved.ts).
  useEffect( () => {
    if ( firstRun === undefined ) {
      setGuard( pendingCount > 0 ? { count: pendingCount, check, apply, discard } : null );
    }
  }, [ firstRun, pendingCount, check, apply, discard ] );
  useEffect( () => () => { setGuard( null ); }, [] );
  // The first run's two ways out. Skip writes the default parts with the
  // shipped looks, whatever was changed on screen; Done writes the screen.
  const answerFirstRun = ( reply: FirstRunAnswer ) => {
    if ( firstRun === undefined ) {
      return;
    }
    // Skip never replaces a choice already in the user's settings (a first
    // run shown again, say after a damaged setup record): it keeps it.
    const kept = reply === 'skipped' && savedItems.size > 0;
    const written: Readonly<Record<string, unknown>> = kept ? {}
      : reply === 'skipped' ? { [ ITEMS_PATH ]: [ ...FIRST_RUN_ITEMS ] } : values;
    const removed = reply === 'chosen' ? resets : [];
    log.info( `first run, what to hide: ${reply} (${stringList( written[ ITEMS_PATH ] ?? items ).join( ', ' )})` );
    setApplying( true );
    setFirstRunError( null );
    const write = Object.keys( written ).length === 0 && removed.length === 0 ? Promise.resolve( null ) : setValues( written, false, removed );
    write.then(
      () => { firstRun.onDone( kept ? 'kept' : reply ); },
      ( error: unknown ) => {
        log.warn( `first run, what to hide not saved: ${describeError( error )}` );
        const refused = refusal( error );
        setFirstRunError( refused.state === 'refused' ? refused.lines : [ t( 'settings.request_failed' ) ] );
        setApplying( false );
      },
    );
  };
  const chooseStyle = ( choice: string ) => {
    setArtStyle( choice );
    log.info( `art style: ${choice}` );
    // Costs nothing (no cache key), so it is written straight away.
    setValues( { [ ART_STYLE_PATH ]: choice }, false ).catch( ( error: unknown ) => {
      log.warn( `art style not saved: ${describeError( error )}` );
    } );
  };

  // Focusing a tile shows the figure that has its part and marks the part.
  const focusTile = ( index: number ) => {
    const label = ordered[ index ];
    if ( label === undefined ) {
      return;
    }
    setActive( index );
    setFocused( label.id );
    setDress( ( currentDress ) => dressFor( label, currentDress ) );
    setSex( ( currentSex ) => tileSex( label, currentSex ) );
  };
  const moveTo = ( index: number ) => {
    const target = grid.current?.querySelector<HTMLElement>( `[data-tile-index="${String( index )}"]` );
    target?.focus();
  };
  const onTileKey = ( event: KeyboardEvent<HTMLElement> ) => {
    const from = Number( event.currentTarget.dataset[ 'tileIndex' ] );
    const last = ordered.length - 1;
    let to: number;
    switch ( event.key ) {
      case 'ArrowRight': to = Math.min( from + 1, last ); break;
      case 'ArrowLeft': to = Math.max( from - 1, 0 ); break;
      case 'Home': to = 0; break;
      case 'End': to = last; break;
      case 'ArrowDown':
      case 'ArrowUp': {
        const rects = [ ...( grid.current?.querySelectorAll<HTMLElement>( '.hide-tile' ) ?? [] ) ].map( ( tile ) => tile.getBoundingClientRect() );
        to = neighbour( rects, from, event.key === 'ArrowDown' ? 'down' : 'up' );
        break;
      }
      default: return;
    }
    event.preventDefault();
    moveTo( to );
  };

  const busy = previews.error !== null && previews.error !== 'unknown' && previews.error.code === 'config.busy';
  const figureAlt = ( side: View ) => ( mode === 'reverse' ? t( 'hide.figure.alt_reverse', { sex, view: side, dress } )
    : t( 'hide.figure.alt', { sex, view: side, dress } ) );
  const frameEntry = data.schema.settings.find( ( setting ) => setting.path === FRAME_STYLE_PATH );
  const editorContext: EditorContext = { paths: [ ...data.values.keys() ], valueOf: current };
  const figureState = ( label: string ) => {
    const role = roleFor( label );
    return role === undefined ? { on: hidden.has( label ) } : { on: role !== 'ignore', role };
  };

  return (
    <div className="hide-screen">
      <p className="view-intro">{firstRun === undefined ? t( 'hide.intro' ) : t( 'firstrun.hide.intro' )}</p>

      {firstRun === undefined && <div className="hide-mode">
        <Segmented legend={t( 'hide.mode.legend' )} value={mode} onChange={chooseMode}
          options={[ { id: 'normal', label: t( 'hide.mode.normal' ) }, { id: 'reverse', label: t( 'hide.mode.reverse' ) } ]} />
        <p className="hide-hint">{mode === 'reverse' ? t( 'hide.mode.reverse_about' ) : t( 'hide.mode.normal_about' )}</p>
      </div>}

      <fieldset className="art-styles">
        <legend>{t( 'hide.style.legend' )}</legend>
        {styleChoices.map( ( choice ) => {
          const thumb = previews.drawn.get( `style.${choice}` );
          return (
            <label key={choice} className={`art-style${choice === artStyle ? ' selected' : ''}`}>
              <input type="radio" name="art-style" value={choice} checked={choice === artStyle} onChange={() => { chooseStyle( choice ); }} />
              {thumb !== undefined ? <img src={thumb.url} alt="" /> : <span className="art-style-placeholder" />}
              <span>{styleName( choice )}</span>
            </label>
          );
        } )}
      </fieldset>

      {( busy || previews.error !== null ) && (
        <p className="hide-notice" role="status">
          {busy ? t( 'hide.preview.busy' ) : previews.error === 'unknown' ? t( 'hide.preview.failed' ) : errorText( previews.error )}
        </p>
      )}

      <div className="hide-layout">
        <section className="hide-figures" aria-labelledby="hide-figures-title">
          <h3 id="hide-figures-title" className="visually-hidden">{t( 'hide.figure.title' )}</h3>
          <div className="hide-figure-controls">
            <Segmented legend={t( 'hide.figure.sex' )} value={sex} onChange={setSex}
              options={[ { id: 'female', label: t( 'hide.figure.female' ) }, { id: 'male', label: t( 'hide.figure.male' ) } ]} />
            <Segmented legend={t( 'hide.figure.dress' )} value={dress} onChange={setDress}
              options={[ { id: 'unclothed', label: t( 'hide.figure.unclothed' ) }, { id: 'clothed', label: t( 'hide.figure.clothed' ) } ]} />
          </div>
          <div className="hide-figure-pair" aria-busy={previews.busy}>
            {VIEWS.map( ( side ) => (
              <Figure key={side} view={side} drawn={previews.drawn.get( `figure.${side}` )} alt={figureAlt( side )}
                stateOf={figureState} available={available} focused={focused} onToggle={toggle} />
            ) )}
          </div>
          <p className="hide-hint">{mode === 'reverse' ? t( 'hide.keyboard_hint_reverse' ) : t( 'hide.keyboard_hint' )}</p>
        </section>

        <section className="hide-tiles" aria-labelledby="hide-tiles-title">
          <h3 id="hide-tiles-title">{t( 'hide.tiles.title' )}</h3>
          {mode === 'reverse' && <p className="hide-hint">{t( 'hide.role.about' )}</p>}
          <div ref={grid}>
            {groups.map( ( group ) => (
              <div key={group.part} className="hide-group" role="group" aria-label={partName( group.part )}>
                <h4>{partName( group.part )}</h4>
                <div className="hide-grid">
                  {group.labels.map( ( label ) => {
                    const index = position.get( label.id ) ?? 0;
                    const labelView = view( label.id );
                    return (
                      <Tile
                        key={label.id}
                        label={label}
                        index={index}
                        active={index === active}
                        drawn={previews.drawn.get( `tile.${label.id}` )}
                        missing={previews.missing.has( `tile.${label.id}` )}
                        on={hidden.has( label.id )}
                        role={roleFor( label.id )}
                        style={styleOf( label.id )}
                        presets={presetsFor( presets, label.id )}
                        unavailable={labelView?.available === false ? labelView.unavailable ?? { code: 'other', params: {} } : undefined}
                        onToggle={() => { toggle( label.id ); }}
                        onPreset={( preset ) => { pickPreset( label.id, preset ); }}
                        onFocusTile={focusTile}
                        onKey={onTileKey}
                      />
                    );
                  } )}
                </div>
              </div>
            ) )}
          </div>
        </section>
      </div>

      {mode === 'reverse' && (
        <section className="hide-reverse" aria-labelledby="hide-reverse-title">
          <h3 id="hide-reverse-title">{t( 'hide.reverse.title' )}</h3>
          <PersonWindows on={current( PERSON_WINDOWS_PATH ) === true} disabled={applying}
            onChange={( on ) => { log.info( `what to hide: person windows ${on ? 'on' : 'off'} (pending)` ); change( PERSON_WINDOWS_PATH, on ); }} />
          {frameEntry !== undefined && (
            <div className="hide-frame">
              <h4 id={`${frameEditorId}-title`}>{t( 'hide.reverse.frame' )}</h4>
              <p className="hide-hint">{t( 'hide.reverse.frame_about' )}</p>
              <StyleEditor entry={frameEntry} schema={data.schema} context={editorContext} value={current( FRAME_STYLE_PATH )}
                path={FRAME_STYLE_PATH} inputId={frameEditorId} disabled={applying}
                onChange={( value ) => { change( FRAME_STYLE_PATH, value ); }} />
            </div>
          )}
          <SettingsFold screen="reverse" data={data} onHelp={onHelp} onChanged={reload} omit={REVERSE_SHOWN} folded />
        </section>
      )}

      {firstRun !== undefined && (
        <div className="hide-pending firstrun-hide-actions" role="region" aria-label={t( 'firstrun.hide.region' )}>
          <span>{hidden.size === 0 ? t( 'firstrun.hide.none' ) : t( 'firstrun.hide.count', { count: hidden.size } )}</span>
          {firstRunError !== null && <span className="firstrun-error" role="alert">{firstRunError.join( ' ' )}</span>}
          <button type="button" className="primary" disabled={applying || hidden.size === 0} onClick={() => { answerFirstRun( 'chosen' ); }}>
            {t( 'firstrun.hide.done' )}
          </button>
          <button type="button" disabled={applying} onClick={() => { answerFirstRun( 'skipped' ); }}>{t( 'firstrun.hide.skip' )}</button>
        </div>
      )}

      {firstRun === undefined && pendingCount > 0 && (
        <div className="hide-pending" role="region" aria-label={t( 'hide.pending.region' )}>
          <span>{t( 'hide.pending.count', { count: pendingCount } )}</span>
          <CostNotice check={check} change={{ values, resets }} onBusyDone={() => { setPending( {} ); reload(); }} />
          <button type="button" className="primary" disabled={applying || check.state !== 'ok'} onClick={() => { void apply(); }}>{t( 'hide.pending.apply' )}</button>
          <button type="button" disabled={applying} onClick={discard}>{t( 'hide.pending.discard' )}</button>
        </div>
      )}

      {firstRun === undefined && (
        <section className="hide-more" aria-labelledby="hide-more-title">
          <h3 id="hide-more-title">{t( 'hide.more.title' )}</h3>
          <SettingsFold screen="what_to_hide" data={data} onHelp={onHelp} onChanged={reload} />
        </section>
      )}
    </div>
  );
}

export function WhatToHide( { onHelp }: { onHelp: ( anchor: string ) => void } ) {
  const { settings, reload } = useSettings();
  const data = settings.state === 'ready' ? settings.data : settings.state === 'loading' ? settings.last : null;
  return (
    <section className="view hide-view" aria-labelledby="hide-title">
      <h2 id="hide-title" className="hide-title">{t( 'hide.title' )}</h2>
      {data === null
        ? (
          <p className="settings-wait" role="status">
            {settings.state === 'failed' ? ( settings.error === null ? t( 'settings.request_failed' ) : errorText( settings.error ) )
              : t( 'settings.loading' )}
          </p>
        )
        : <Screen data={data} onHelp={onHelp} reload={reload} />}
    </section>
  );
}

// The first run's what-to-hide step: the same screen, answered once.
export function FirstRunHide( { onDone }: { onDone: ( answer: FirstRunAnswer ) => void } ) {
  const { settings, reload } = useSettings();
  const data = settings.state === 'ready' ? settings.data : settings.state === 'loading' ? settings.last : null;
  const firstRun = useMemo( () => ( { onDone } ), [ onDone ] );
  return (
    <section className="hide-view" aria-labelledby="firstrun-hide-title">
      <h2 id="firstrun-hide-title" className="hide-title">{t( 'firstrun.hide.title' )}</h2>
      {data === null
        ? (
          <p className="settings-wait" role="status">
            {settings.state === 'failed' ? ( settings.error === null ? t( 'settings.request_failed' ) : errorText( settings.error ) )
              : t( 'settings.loading' )}
          </p>
        )
        : <Screen data={data} onHelp={() => undefined} reload={reload} firstRun={firstRun} />}
    </section>
  );
}
