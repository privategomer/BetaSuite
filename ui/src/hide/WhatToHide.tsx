// What to hide: the figures (a live preview and a click target), a tile per
// label (the list form and the keyboard path), the art style, and a look
// per label. Both the figures and the tiles drive the same switches.
//
// Reverse figures use the engine's activation rules on illustrated boxes.
// Tiles force the background on to demonstrate the selected role.
//
// Figures, tiles, reverse controls and registry rows share one draft.
import { useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import type { OpenHelp } from '../help/location';
import { t, hasMessage, msgKey } from '../i18n/format';
import { DraftBar } from '../settings/DraftBar';
import { Comparison, PreviewError } from './Comparison';
import { Advanced, Customize, lookPath, SettingActions } from './Customize';
import { labelName, unavailableText } from '../i18n/labels';
import { describeError, log } from '../log';
import { setValues } from '../settings/api';
import type { EditorContext } from '../settings/editors';
import { refusal, type Editing, type Loaded } from '../settings/draft';
import { SettingsFold } from '../settings/SettingsFold';
import { useSettings } from '../settings/useSettings';
import type { PreviewRequest, PreviewResult } from './api';
import {
  activatesBackground, activationPath, ART_STYLE_PATH, boxPercent, byPart, CENSORED_PATH, DEFAULT_ART_STYLE, dressFor,
  figureItem, FRAME_STYLE_PATH, heldResets, heldValues,
  ITEMS_PATH, matchingPreset, neighbour, presetsFor, triggerPath, PERSON_WINDOWS_PATH, REVERSE_PATH, reverseState, roleOf, savedWindows, stylePath,
  SHOW_STYLE, tileItem, tileSex, unavailableReason, withLabel, withRole,
  type Dress, type LabelInfo, type Preset, type Role, type Sex, type View,
} from './model';
import { PersonWindows } from './PersonWindows';
import { ReverseSummary } from './ReverseSummary';
import { StyleEditor } from './StyleEditor';
import { hasExplicitSources, ManageStickerButton, StickerChooser, stickerStyles, TaggedStickers, useStickerSets, type ManageStickers } from './TaggedStickers';
import { usePreviews, type Drawn } from './usePreviews';

// kept: the user already had a choice, so nothing was written.
export type FirstRunAnswer = 'chosen' | 'skipped' | 'kept';
const VIEWS: readonly View[] = [ 'front', 'back' ];
const CUSTOM = '';
const STICKERS = 'stickers';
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

function confidence( data: Editing, path: string ): string | undefined {
  const score = data.values.get( path )?.value;
  if ( data.draft.invalid.has( path ) || typeof score !== 'number' || !Number.isFinite( score ) ) { return undefined; }
  return new Intl.NumberFormat( document.documentElement.lang, { minimumFractionDigits: 2, maximumFractionDigits: 20 } ).format( score );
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
  readonly geometry?: PreviewResult;
  readonly drawn: Drawn | undefined;
  readonly alt: string;
  // A label's state on the figure: on (hidden) or off in normal mode, its role in reverse mode.
  readonly stateOf: ( label: string ) => { readonly on: boolean; readonly role?: Role };
  readonly available: ( label: string ) => boolean;
  readonly focused: string | null;
  readonly onToggle: ( label: string ) => void;
}

function Figure( { view, drawn, geometry, alt, stateOf, available, focused, onToggle }: FigureProps ) {
  return (
    <figure className="hide-figure" data-view={view}>
      <div className="hide-figure-frame">
        {drawn === undefined ? <div className="hide-figure-placeholder" /> : <img src={drawn.url} alt={alt} />}
        {geometry?.boxes.map( ( box ) => {
          const state = stateOf( box.label );
          return (
            // The tiles are the keyboard path; these spots are for the pointer.
            <button
              key={`${box.label}-${String( box.x )}-${String( box.y )}`}
              type="button"
              tabIndex={-1}
              className={`hotspot${state.on ? ' on' : ''}${state.role !== undefined ? ` role-${state.role}` : ''}${focused === box.label ? ' focused' : ''}`}
              style={boxPercent( box, geometry.width, geometry.height )}
              disabled={!available( box.label )}
              aria-pressed={state.on}
              aria-label={state.role === undefined ? t( 'hide.figure.spot', { label: labelName( box.label ) } )
                : t( 'hide.figure.censor', { label: labelName( box.label ) } )}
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
  readonly triggers: boolean;
  readonly onTrigger: ( checked: boolean ) => void;
  readonly onClear: () => void;
  readonly style: unknown;
  readonly presets: readonly Preset[];
  readonly unavailable: { code: string; params: Readonly<Record<string, unknown>> } | undefined;
  readonly onToggle: () => void;
  readonly onPreset: ( preset: Preset ) => void;
  readonly customize?: () => void;
  readonly onFocusTile: ( index: number ) => void;
  readonly onKey: ( event: KeyboardEvent<HTMLElement>, index: number ) => void;
}

function Tile( { label, index, active, drawn, missing, on, role, triggers, onTrigger, onClear, style, presets, unavailable, onToggle, onPreset, customize, onFocusTile, onKey }: TileProps ) {
  const id = useId();
  const name = labelName( label.id );
  const stickers = stickerStyles( style );
  const explicit = stickers.some( hasExplicitSources );
  const tagged = stickers.some( item => !hasExplicitSources( item ) );
  const chooser = useContext( StickerChooser );
  const sets = chooser?.sets;
  const hasEligible = chooser?.manage === undefined || ( sets != null && sets !== 'failed' && sets.has( label.id ) );
  const choices = presets.filter( item => item.id !== STICKERS || ( !explicit && hasEligible ) );
  const preset = matchingPreset( style, choices );
  const taggedLook = tagged && !Array.isArray( style );
  const currentLook = taggedLook ? STICKERS : preset?.id ?? CUSTOM;
  const why = unavailable !== undefined ? `${id}-why` : undefined;
  // Only censored parts use their own look.
  const choice = ( key: 'trigger' | 'censor' | 'clear', checked: boolean, update: ( checked: boolean ) => void ) => {
    const title = t( msgKey( 'hide.tile.', key ) );
    return (
      <label className="hide-tile-switch">
        <input type="checkbox" name={key} checked={checked} tabIndex={active ? 0 : -1}
          data-tile-index={key === 'trigger' ? index : undefined}
          aria-disabled={unavailable !== undefined} aria-describedby={why}
          aria-label={t( 'hide.tile.choice', { label: name, choice: title } )}
          aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Home End"
          onChange={event => { if ( !unavailable ) { update( event.target.checked ); } }}
          onFocus={() => { onFocusTile( index ); }} onKeyDown={event => { onKey( event, index ); }} />
        <span>{title}</span>
      </label>
    );
  };
  const showLook = role === undefined || role === 'hide';
  const selectedCensor = role === undefined ? on : role === 'hide';
  const stateClass = role === undefined ? ( on ? ' on' : '' ) : ` role-${role}`;
  const statusId = tagged && chooser !== null ? `${id}-stickers` : undefined;
  const manage = showLook && chooser?.manage !== undefined && ( selectedCensor || stickers.length > 0 ) && unavailable === undefined
    ? <ManageStickerButton label={label.id} manage={chooser.manage} tabIndex={active ? 0 : -1}
        onFocus={() => { onFocusTile( index ); }} countId={statusId} />
    : null;
  return (
    <div className={`hide-tile${stateClass}${unavailable !== undefined ? ' unavailable' : ''}`} data-label={label.id}>
      {role !== undefined && <strong>{name}</strong>}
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
              onKeyDown={event => { onKey( event, index ); }}
            />
            <span>{name}</span>
          </label>
        )
        : (
          <>
            {choice( 'trigger', triggers, onTrigger )}
            {choice( 'censor', role === 'hide', onToggle )}
            {role !== 'hide' && choice( 'clear', role === 'show', onClear )}
          </>
        )}
      {showLook && (
        <label className="hide-tile-look">
          <span>{t( 'hide.tile.look' )}</span>
          <select
            tabIndex={active ? 0 : -1}
            value={currentLook}
            aria-disabled={unavailable !== undefined}
            aria-describedby={why}
            data-sticker-count={statusId}
            onFocus={() => { onFocusTile( index ); }}
            onChange={( event ) => {
              if ( unavailable !== undefined ) {
                return;
              }
              const chosen = choices.find( ( item ) => item.id === event.target.value );
              if ( chosen !== undefined ) {
                onPreset( chosen );
              }
            }}
          >
            {choices.map( ( item ) => <option key={item.id} value={item.id}>{presetName( item )}</option> )}
            {taggedLook && !choices.some( item => item.id === STICKERS ) &&
              <option value={STICKERS} disabled>{t( 'look.preset.stickers' )}</option>}
            {currentLook === CUSTOM && <option value={CUSTOM} disabled>{t( 'hide.look.custom' )}</option>}
          </select>
        </label>
      )}
      {showLook && chooser !== null && tagged
        ? <TaggedStickers sets={chooser.sets} label={label.id} retry={chooser.retry} statusId={statusId}>{manage}</TaggedStickers>
        : manage}
      {selectedCensor && active && !tagged && chooser?.manage !== undefined && sets === 'failed' &&
        <TaggedStickers sets={sets} label={label.id} retry={chooser.retry} />}
      {customize && unavailable === undefined && (
        <button type="button" className="link tile-customize" tabIndex={active ? 0 : -1}
          aria-label={t( 'hide.customize.go', { label: name } )} onClick={customize}>{t( 'hide.customize.appearance' )}</button>
      )}
      {unavailable !== undefined && <p id={why} className="hide-tile-note">{unavailableText( unavailable )}</p>}
    </div>
  );
}

interface ScreenProps {
  readonly data: Editing;
  readonly onHelp: OpenHelp;
  readonly visible?: boolean;
  readonly stickerRefresh?: string;
  // The first run's version: no unsaved-changes guard, no mode switch, no
  // "More" fold, and Done and Skip instead of Apply. onDone runs once the
  // answer is written.
  readonly firstRun?: { readonly onDone: ( answer: FirstRunAnswer ) => void; readonly models: ReactNode };
}

// Paths the reverse panel shows itself, left out of its settings fold.
const REVERSE_SHOWN = [ REVERSE_PATH, CENSORED_PATH, FRAME_STYLE_PATH, PERSON_WINDOWS_PATH, activationPath( '<label>' ),
  ...[ 'show', 'hide' ].flatMap( role => {
    const path = lookPath( '<label>', role as Role );
    return [ path, path.replace( '.censor_style', '.censor_shape' ) ];
  } ) ];

function revealField( field: HTMLElement ) {
  const bounds = field.getBoundingClientRect();
  const port = field.closest( '.hide-scroll' )?.getBoundingClientRect();
  if ( port && ( bounds.top < port.top || bounds.bottom > port.bottom ) ) {
    field.scrollIntoView( { block: 'center', inline: 'nearest' } );
  }
}

function revealTileControl( field: HTMLElement ) {
  const target = field.closest( 'label' ) ?? field;
  const count = document.getElementById( field.dataset[ 'stickerCount' ] ?? '' );
  const scroll = target.closest<HTMLElement>( '.hide-scroll' );
  if ( scroll && count?.classList.contains( 'tagged-sticker-count' ) ) {
    const port = scroll.getBoundingClientRect();
    const fieldBounds = target.getBoundingClientRect();
    const countBounds = count.getBoundingClientRect();
    const top = Math.min( fieldBounds.top, countBounds.top );
    const bottom = Math.max( fieldBounds.bottom, countBounds.bottom );
    // Keep the count and focus together when both fit in the scrollport.
    if ( bottom - top <= port.height ) {
      scroll.scrollTop += Math.min( 0, top - port.top ) + Math.max( 0, bottom - port.bottom );
      return;
    }
  }
  revealField( target );
}

function Screen( { data, onHelp, firstRun, visible = true, stickerRefresh }: ScreenProps ) {
  const { draft } = data;
  const pending = draft.reviewed;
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
  const base = draft.saved;
  const windowsSaved = useMemo( () => savedWindows( base?.values.keys() ?? [], base?.labels.values() ), [ base ] );
  const saved = data.values.get( ART_STYLE_PATH )?.value;
  const artStyle = typeof saved === 'string' ? saved : DEFAULT_ART_STYLE;
  const [ sex, setSex ] = useState<Sex>( 'female' );
  const [ dress, setDress ] = useState<Dress>( 'unclothed' );
  const [ firstRunError, setFirstRunError ] = useState<readonly string[] | null>( null );
  const [ active, setActive ] = useState( 0 );
  const [ focused, setFocused ] = useState<string | null>( null );
  const [ finishing, setApplying ] = useState( false );
  const applying = draft.locked || finishing;
  const grid = useRef<HTMLDivElement>( null );
  const frameEditorId = useId();
  const frame = useRef<HTMLDivElement>( null );
  const picker = useRef<HTMLSelectElement>( null );
  const selected = ordered[ active ]?.id;
  const [ side, setSide ] = useState<View>( 'front' );

  const revealReverseControl = ( field: HTMLElement ) => {
    const target = field.closest( 'label' ) ?? field;
    revealField( target );
    // WebKit can finish positioning native focus after the focus event.
    requestAnimationFrame( () => {
      if ( document.activeElement === field ) { revealField( target ); }
    } );
  };
  // Tab can reach a tile as the review bar appears. WebKit places
  // native focus after the focus event, so reveal the label on layout.
  useLayoutEffect( () => {
    const field = document.activeElement;
    if ( field instanceof HTMLElement && grid.current?.contains( field ) ) {
      revealTileControl( field );
    }
  }, [ pending, draft.effective, focused, stickerRefresh ] );
  // Only reveal the frame field on the edit itself, never on a later dry run.
  const frameEdit = pending[ FRAME_STYLE_PATH ];
  useLayoutEffect( () => {
    const field = document.activeElement;
    if ( field instanceof HTMLInputElement && frame.current?.contains( field ) ) {
      field.scrollIntoView( { block: 'nearest', inline: 'nearest' } );
    }
  }, [ frameEdit ] );

  const values = useMemo( () => heldValues( pending ), [ pending ] );
  const resets = useMemo( () => heldResets( pending ), [ pending ] );
  const current = ( path: string ) => data.values.get( path )?.value;
  const items = stringList( current( ITEMS_PATH ) );
  const hidden = useMemo( () => new Set( items ), [ items ] );
  const mode: Mode = current( REVERSE_PATH ) === true ? 'reverse' : 'normal';
  const trigger = confidence( data, 'reverse.trigger.min_prob' );
  const censoredSaved = data.values.get( CENSORED_PATH )?.value ?? null;
  const reverse = draft.effective === null
    ? reverseState( windowsSaved, censoredSaved, items, pending )
    : reverseState( savedWindows( data.values.keys(), data.labels.values() ), censoredSaved, items, {} );
  const view = ( label: string ) => data.labels.get( label );
  const resolved = draft.count === 0 || draft.effective !== null;
  const roleFor = ( label: string ): Role | undefined => {
    if ( mode !== 'reverse' ) { return undefined; }
    const row = view( label );
    if ( resolved && row?.triggers_effect !== undefined ) {
      return row.window ? 'show' : row.rendered ? 'hide' : 'ignore';
    }
    return roleOf( label, reverse );
  };
  // Reflect direct edits during the dry run so a second click can opt out
  // immediately. The returned label view owns the effective decision.
  const triggerFor = ( label: string, role?: Role ) => {
    const decision = view( label )?.triggers_effect;
    if ( resolved && decision !== undefined ) { return decision; }
    const explicit = current( triggerPath( label ) );
    if ( typeof explicit === 'boolean' ) { return explicit; }
    const listed = current( 'reverse.trigger.labels' );
    return role === 'hide' || ( role === 'show' && activatesBackground( data, label, pending ) )
      || ( Array.isArray( listed ) && listed.includes( label ) );
  };
  const available = useCallback( ( label: string ) => unavailableReason( data, label ) === undefined, [ data ] );
  const styleOf = ( label: string ) => {
    const role = roleFor( label );
    const path = lookPath( label, role );
    const resolved = view( label )?.fields[ 'censor_style' ];
    if ( resolved && ( draft.count === 0 || draft.effective !== null ) ) { return resolved.value; }
    // Until the engine responds, read the overlaid values. The saved
    // resolution can still contain a look that was just reset.
    if ( role === 'show' ) { return current( path ) ?? SHOW_STYLE; }
    return current( path ) ?? current( stylePath( label ) ) ?? current( 'default_censor_style' );
  };

  const requests = useMemo( () => {
    const out = new Map<string, PreviewRequest>();
    const reverseDrawn = { mode };
    for ( const side of VIEWS ) {
      out.set( `figure.${side}`, { seed: 0, art: { style: artStyle, item: figureItem( sex, side, dress ) }, ...reverseDrawn } );
    }
    for ( const label of labels ) {
      // In reverse mode a tile shows its part inside an obscured frame, as
      // its role leaves it: clear, in its look, or under the frame style.
      out.set( `tile.${label.id}`, mode === 'reverse'
        ? { seed: 0, art: { style: artStyle, item: tileItem( label, sex ) }, mode: 'reverse', frame: 'on' }
        : { seed: 0, art: { style: artStyle, item: tileItem( label, sex ) }, labels: [ label.id ] } );
    }
    for ( const choice of styleChoices ) {
      out.set( `style.${choice}`, { art: { style: choice, item: figureItem( sex, 'front', dress ) }, ...reverseDrawn } );
    }
    return out;
  }, [ artStyle, sex, dress, labels, styleChoices, mode ] );
  const baseline = draft.saved ?? undefined;
  const previews = usePreviews( requests, values, visible, resets, baseline, stickerRefresh );
  const sample = ( id: string ) => ( { id, request: requests.get( id ) as PreviewRequest, proposed: previews, baseline, refresh: stickerRefresh } );

  // With labels and frame omitted, the engine decides what is visible
  // from each side's own switches and trigger rules, including empty lists.
  const figure = sample( `figure.${side}` );
  const savedMode: Mode = baseline?.values.get( REVERSE_PATH )?.value === true ? 'reverse' : 'normal';
  const savedRequest = { ...figure.request, mode: savedMode };

  const change = ( path: string, value: unknown ) => { draft.edit( path, { set: value } ); };
  const chooseRole = ( label: string, role: Role ) => {
    if ( base === null || !available( label ) ) { return; }
    focusTile( position.get( label ) ?? active );
    log.info( `what to hide: ${label} ${role} in reverse mode (pending)` );
    draft.replace( withRole( pending, label, role, windowsSaved, base.values.get( CENSORED_PATH )?.value, items ) );
  };
  const toggle = ( label: string ) => {
    if ( !available( label ) ) {
      return;
    }
    if ( mode === 'reverse' ) {
      chooseRole( label, roleFor( label ) === 'hide' ? 'ignore' : 'hide' );
      return;
    }
    focusTile( position.get( label ) ?? active );
    log.info( `what to hide: ${label} ${hidden.has( label ) ? 'off' : 'on'} (pending)` );
    change( ITEMS_PATH, withLabel( items, label, !hidden.has( label ) ) );
  };
  const pickPreset = ( label: string, preset: Preset ) => {
    log.info( `what to hide: ${label} look ${preset.id} (pending)` );
    focusTile( position.get( label ) ?? active );
    change( lookPath( label, roleFor( label ) ), preset.style );
  };
  const chooseMode = ( next: Mode ) => {
    log.info( `what to hide: ${next} mode (pending)` );
    change( REVERSE_PATH, next === 'reverse' );
  };
  // The first run's two ways out. Skip writes the default parts with the
  // shipped looks, whatever was changed on screen; Done writes the screen.
  const answerFirstRun = ( reply: FirstRunAnswer ) => {
    if ( firstRun === undefined ) {
      return;
    }
    const written: Readonly<Record<string, unknown>> = reply === 'skipped'
      ? { [ ITEMS_PATH ]: [ ...( data.schema.first_run_items ?? [] ) ] }
      : { ...values, [ ITEMS_PATH ]: items };
    const removed = reply === 'chosen' ? resets : [];
    log.info( `first run, what to hide: ${reply} (${stringList( written[ ITEMS_PATH ] ?? items ).join( ', ' )})` );
    setApplying( true );
    setFirstRunError( null );
    const write = Object.keys( written ).length === 0 && removed.length === 0 ? Promise.resolve( null ) : setValues( written, false, removed );
    write.then(
      () => { firstRun.onDone( reply ); },
      ( error: unknown ) => {
        log.warn( `first run, what to hide not saved: ${describeError( error )}` );
        const refused = refusal( error );
        setFirstRunError( refused.lines );
        setApplying( false );
      },
    );
  };
  const chooseStyle = ( choice: string ) => {
    change( ART_STYLE_PATH, choice );
  };

  // Focusing a tile shows the figure that has its part and marks the part.
  const focusTile = ( index: number ) => {
    const label = ordered[ index ];
    if ( label === undefined ) {
      return;
    }
    setActive( index );
    setFocused( label.id );
    setSide( label.view === 'back' ? 'back' : 'front' );
    setDress( ( currentDress ) => dressFor( label, currentDress ) );
    setSex( ( currentSex ) => tileSex( label, currentSex ) );
  };
  const moveTo = ( index: number ) => {
    const target = grid.current?.querySelector<HTMLElement>( `[data-tile-index="${String( index )}"]` );
    target?.focus();
  };
  const onTileKey = ( event: KeyboardEvent<HTMLElement>, from: number ) => {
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

  const customize = ( index: number ) => {
    focusTile( index );
    picker.current?.focus( { preventScroll: true } );
    picker.current?.closest( 'section' )?.scrollIntoView( { block: 'start' } );
  };
  const figureAlt = ( side: View ) => ( mode === 'reverse' ? t( 'hide.figure.alt_reverse', { sex, view: side, dress } )
    : t( 'hide.figure.alt', { sex, view: side, dress } ) );
  const frameEntry = data.schema.settings.find( ( setting ) => setting.path === FRAME_STYLE_PATH );
  const editorContext: EditorContext = { baseline, labels: data.labels, paths: [ ...data.values.keys() ], valueOf: current, overrides: values, resets };
  const figureState = ( label: string ) => {
    const role = roleFor( label );
    return role === undefined ? { on: hidden.has( label ) } : { on: role === 'hide', role };
  };

  const choices = (
    <div className="hide-screen" inert={applying}>
      {firstRun === undefined && <div className="setting-head">
        <h3>{t( 'hide.choose' )}</h3>
        {selected && <button type="button" onClick={() => { customize( active ); }}>{t( 'hide.customize.go', { label: labelName( selected ) } )}</button>}
      </div>}
      <p className="view-intro">{firstRun === undefined ? t( 'hide.intro' ) : t( 'firstrun.hide.intro' )}</p>

      {firstRun === undefined && <div className="hide-mode">
        <Segmented legend={t( 'hide.mode.legend' )} value={mode} onChange={chooseMode}
          options={[ { id: 'normal', label: t( 'hide.mode.normal' ) }, { id: 'reverse', label: t( 'hide.mode.reverse' ) } ]} />
        <p className="hide-hint">{mode === 'reverse' ? t( 'hide.mode.reverse_about' ) : t( 'hide.mode.normal_about' )}</p>
        {mode === 'reverse' && <p className="hide-hint">
          {current( 'reverse.empty_frame' ) === 'obscure' ? t( 'hide.activation.continuous' )
            : t( 'hide.activation.rules', { threshold: trigger ?? t( 'hide.activation.confidence' ) } )}
        </p>}
        <SettingActions data={data} path={REVERSE_PATH} onHelp={onHelp} />
      </div>}

      {mode === 'reverse' && firstRun === undefined && (
        <section className="hide-reverse" aria-labelledby="hide-reverse-title">
          <h3 id="hide-reverse-title">{t( 'hide.reverse.title' )}</h3>
          {frameEntry !== undefined && (
            <div className="hide-frame" ref={frame} onFocusCapture={event => { revealReverseControl( event.target ); }}>
              <h4 id={`${frameEditorId}-title`}>{t( 'hide.reverse.frame' )}</h4>
              <p className="hide-hint">{t( 'hide.reverse.frame_about' )}</p>
              <StyleEditor entry={frameEntry} schema={data.schema} context={editorContext} value={current( FRAME_STYLE_PATH )}
                path={FRAME_STYLE_PATH} inputId={frameEditorId} disabled={applying}
                onChange={( value ) => { change( FRAME_STYLE_PATH, value ); }} />
              <SettingActions data={data} path={FRAME_STYLE_PATH} onHelp={onHelp} />
            </div>
          )}
          <PersonWindows on={current( PERSON_WINDOWS_PATH ) === true} disabled={applying}
            evidence={confidence( data, 'reverse.person_windows.evidence_min_prob' )}
            onFocus={revealReverseControl}
            onChange={( on ) => { log.info( `what to hide: person windows ${on ? 'on' : 'off'} (pending)` ); change( PERSON_WINDOWS_PATH, on ); }} />
          <SettingActions data={data} path={PERSON_WINDOWS_PATH} onHelp={onHelp} />
          <SettingsFold screen="reverse" data={data} onHelp={onHelp} omit={REVERSE_SHOWN} folded />
        </section>
      )}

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
        {firstRun === undefined && <SettingActions data={data} path={ART_STYLE_PATH} onHelp={onHelp} />}
      </fieldset>

      <PreviewError previews={previews} />

      <div className="hide-layout">
        <section className="hide-figures" aria-labelledby="hide-figures-title">
          <h3 id="hide-figures-title" className="visually-hidden">{t( 'hide.figure.title' )}</h3>
          {mode === 'reverse' && <ReverseSummary data={data} />}
          <div className="hide-figure-controls">
            <Segmented legend={t( 'hide.figure.sex' )} value={sex} onChange={setSex}
              options={[ { id: 'female', label: t( 'hide.figure.female' ) }, { id: 'male', label: t( 'hide.figure.male' ) } ]} />
            <Segmented legend={t( 'hide.figure.dress' )} value={dress} onChange={setDress}
              options={[ { id: 'unclothed', label: t( 'hide.figure.unclothed' ) }, { id: 'clothed', label: t( 'hide.figure.clothed' ) } ]} />
          </div>
          {selected && <button className="hide-go-tiles" type="button" onClick={() => { moveTo( active ); }}>
            {t( 'hide.figure.tiles' )}
          </button>}
          <div className="hide-figure-pair" aria-busy={previews.busy}>
            {VIEWS.map( ( side ) => (
              <Figure key={side} view={side} geometry={previews.geometry( `figure.${side}` )} drawn={previews.drawn.get( `figure.${side}` )} alt={figureAlt( side )}
                stateOf={figureState} available={available} focused={focused} onToggle={toggle} />
            ) )}
          </div>
          {firstRun === undefined && <>
            <div className="figure-compare">
              <Segmented legend={t( 'hide.preview.side' )} value={side} onChange={setSide}
                options={[ { id: 'front', label: t( 'hide.figure.front' ) }, { id: 'back', label: t( 'hide.figure.back' ) } ]} />
              <Comparison compact sample={{ ...figure, savedRequest }} alt={t( 'hide.preview.figure', { sex, side, dress } )} />
            </div>
          </>}
        </section>

        <section className="hide-tiles" aria-labelledby="hide-tiles-title">
          <div className="setting-head">
            <h3 id="hide-tiles-title">{t( 'hide.tiles.title' )}</h3>
            {firstRun === undefined && <SettingActions data={data} path={mode === 'reverse' ? CENSORED_PATH : ITEMS_PATH} onHelp={onHelp} />}
          </div>
          {mode === 'reverse' && <p className="hide-hint">{t( 'hide.role.about' )}</p>}
          <p className="hide-hint">{mode === 'reverse' ? t( 'hide.keyboard_hint_reverse' ) : t( 'hide.keyboard_hint' )}</p>
          <div ref={grid} onFocusCapture={event => {
            const field = event.target;
            requestAnimationFrame( () => {
              if ( document.activeElement === field ) { revealTileControl( field ); }
            } );
          }}>
            {groups.map( ( group ) => (
              <div key={group.part} className="hide-group" role="group" aria-label={partName( group.part )}>
                <h4>{partName( group.part )}</h4>
                <div className="hide-grid">
                  {group.labels.map( ( label ) => {
                    const index = position.get( label.id ) ?? 0;
                    const role = roleFor( label.id );
                    return (
                      <Tile
                        key={label.id}
                        label={label}
                        index={index}
                        active={index === active}
                        drawn={previews.drawn.get( `tile.${label.id}` )}
                        missing={previews.missing.has( `tile.${label.id}` )}
                        on={hidden.has( label.id )}
                        role={role}
                        triggers={triggerFor( label.id, role )}
                        onTrigger={checked => {
                          focusTile( index );
                          log.info( `what to hide: ${label.id} trigger ${String( checked )} (pending)` );
                          change( triggerPath( label.id ), checked );
                        }}
                        onClear={() => { chooseRole( label.id, role === 'show' ? 'ignore' : 'show' ); }}
                        style={styleOf( label.id )}
                        presets={presetsFor( presets, label.id )}
                        unavailable={unavailableReason( data, label.id )}
                        onToggle={() => { toggle( label.id ); }}
                        onPreset={( preset ) => { pickPreset( label.id, preset ); }}
                        customize={firstRun === undefined ? () => { customize( index ); } : undefined}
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

      {firstRun === undefined && selected && (
        <Customize data={data} labels={ordered} label={selected} role={roleFor( selected )} hidden={hidden.has( selected )}
          savedWindow={windowsSaved.has( selected )} context={editorContext} sample={sample( `tile.${selected}` )} value={styleOf( selected )} onHelp={onHelp}
          select={focusTile} picker={picker} back={() => { moveTo( active ); }} />
      )}

      {firstRun === undefined && selected && <Advanced data={data} label={selected} role={roleFor( selected )} onHelp={onHelp} />}
    </div>
  );

  return firstRun === undefined ? choices : (
    <>
      <FirstRunChoices draft={draft} models={firstRun.models}>{choices}</FirstRunChoices>
      <div className="hide-pending firstrun-hide-actions" role="region" aria-label={t( 'firstrun.hide.region' )} inert={applying}>
        <span>{hidden.size === 0 ? t( 'firstrun.hide.none' ) : t( 'firstrun.hide.count', { count: hidden.size } )}</span>
        {firstRunError !== null && <span className="firstrun-error" role="alert">{firstRunError.join( ' ' )}</span>}
        <button type="button" className="primary" disabled={applying || draft.saving || draft.failed.size > 0} onClick={() => { answerFirstRun( 'chosen' ); }}>
          {t( 'firstrun.hide.done' )}
        </button>
        <button type="button" disabled={applying || draft.saving || draft.failed.size > 0} onClick={() => { answerFirstRun( 'skipped' ); }}>{t( 'firstrun.hide.skip' )}</button>
      </div>
    </>
  );
}

export function WhatToHide( { onHelp, active = true, visit = 0, onManageStickers }: {
  onHelp: OpenHelp; active?: boolean; visit?: number; onManageStickers?: ManageStickers;
} ) {
  const { data, draft } = useSettings();
  const stickers = useStickerSets( active && onManageStickers !== undefined, visit );
  const previousVisit = useRef( visit );
  useEffect( () => {
    if ( previousVisit.current !== visit ) {
      previousVisit.current = visit;
      // Migration can write saved styles. Reload through the existing draft so
      // the new baseline keeps every pending edit and the current part.
      void draft.reload();
    }
  }, [ draft, visit ] );
  const sets = stickers.sets;
  const refresh = JSON.stringify( [ visit, sets === null || sets === 'failed'
    ? sets : [ ...sets ].map( ( [ label, rows ] ) => [ label, rows.map( row => row.hash ) ] ) ] );
  return (
    <section className="view hide-view" aria-labelledby="hide-title" hidden={!active} inert={!active}>
      <div className="hide-scroll">
        <h2 id="hide-title" className="hide-title">{t( 'hide.title' )}</h2>
        {data === null
          ? (
            draft.loadError === null && <p className="settings-wait" role="status">{t( 'settings.loading' )}</p>
          )
          : <StickerChooser.Provider value={{ ...stickers, manage: onManageStickers }}>
              <Screen data={data} onHelp={onHelp} visible={active} stickerRefresh={refresh} />
            </StickerChooser.Provider>}
      </div>
      <DraftBar draft={draft} />
    </section>
  );
}

function FirstRunChoices( { draft, models, children }: { draft: Editing['draft']; models: ReactNode; children: ReactNode } ) {
  return (
    // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex -- WebKit needs a tab stop for keyboard scrolling
    <div className="firstrun-hide-scroll" role="region" aria-labelledby="firstrun-hide-title" tabIndex={0}>
      <h2 id="firstrun-hide-title" className="hide-title">{t( 'firstrun.hide.title' )}</h2>
      {models}
      {children}
      <DraftBar draft={draft} firstRun />
    </div>
  );
}

// The first run's what-to-hide step: the same screen, answered once.
export function FirstRunHide( { onDone, children }: { onDone: ( answer: FirstRunAnswer ) => void; children?: ReactNode } ) {
  const { data, draft } = useSettings( true );
  const hasSelection = data?.values.get( ITEMS_PATH )?.source === 'local';
  useEffect( () => {
    if ( hasSelection ) {
      onDone( 'kept' );
    }
  }, [ hasSelection, onDone ] );
  if ( hasSelection ) {
    return null;
  }
  return (
    <section className="firstrun-hide">
      {data === null
        ? (
          <FirstRunChoices draft={draft} models={children}>
            {draft.loadError === null && <p className="settings-wait" role="status">{t( 'settings.loading' )}</p>}
          </FirstRunChoices>
        )
        : <Screen data={data} onHelp={() => undefined} firstRun={{ onDone, models: children }} />}
    </section>
  );
}
