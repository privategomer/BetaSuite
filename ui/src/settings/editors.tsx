// One editor per kind of value (model.ts EDITOR_FOR_KIND). Each shows a
// value and reports an edited one; nothing is checked or written here. The
// row runs the change past the engine first and shows what it costs.
import { useState, type ComponentType } from 'react';
import { t } from '../i18n/format';
import { typeName } from '../library/names';
import { friendlyName } from './guidance';
import { labelName } from '../i18n/labels';
import { placeholderValues, type EditorId, type Schema, type SettingSchema } from './model';
import { GeometryActionEditor, ProfileMapEditor, PromotionEditor, RefusedPairsEditor, StyleSlot, SuppressionEditor } from './structured';
import { IconPicker } from './IconPicker';
import { noneMeaning, settingLabel } from './text';

// What an editor may need beyond its own value: the setting paths the
// config holds (to list profiles) and any setting's current value.
export interface EditorContext {
  readonly baseline?: object;
  readonly labels?: ReadonlyMap<string, import( './api' ).LabelView>;
  readonly labelsResolved?: boolean;
  readonly paths: readonly string[];
  readonly overrides?: Readonly<Record<string, unknown>>;
  readonly resets?: readonly string[];
  readonly valueOf: ( path: string ) => unknown;
}

export interface EditorProps {
  readonly entry: SettingSchema;
  readonly schema: Schema;
  readonly context: EditorContext;
  readonly value: unknown;
  readonly invalid?: unknown;
  readonly onInvalid?: ( input: unknown ) => void;
  // The concrete path being edited (a pattern's chosen instance), when known.
  readonly path?: string;
  readonly onChange: ( value: unknown ) => void;
  readonly inputId: string;
  readonly descriptionId?: string;
  readonly disabled: boolean;
}

function same( a: unknown, b: unknown ): boolean {
  return JSON.stringify( a ) === JSON.stringify( b );
}

function display( value: unknown ): string {
  if ( value === null || value === undefined ) {
    return '';
  }
  return typeof value === 'string' ? value : JSON.stringify( value );
}

// None is a value only where the setting allows it. Anywhere else a null
// is a value not set yet: the editor shows empty, ready for one.
function showsNone( props: EditorProps ): boolean {
  return props.value === null && props.entry.nullable === true;
}

// Text being typed, which may not parse yet, kept until the value it
// stands for changes from outside (a reset, another instance).
function useDraftText( value: unknown, format: ( value: unknown ) => string ): [ string, ( text: string ) => void ] {
  const [ seen, setSeen ] = useState( value );
  const [ text, setText ] = useState( () => format( value ) );
  if ( !same( seen, value ) ) {
    setSeen( value );
    setText( format( value ) );
  }
  return [ text, setText ];
}

// A nullable setting: a "None" switch beside its editor, worded by what
// None means for it.
function NoneSwitch( { entry, value, onChange, disabled, fallback }: EditorProps & { fallback: unknown } ) {
  const meaning = noneMeaning( entry );
  if ( entry.nullable !== true ) {
    return null;
  }
  return (
    <label className="editor-none">
      <input
        type="checkbox"
        checked={value === null}
        disabled={disabled}
        onChange={( event ) => { onChange( event.target.checked ? null : fallback ); }}
      />
      {meaning ?? t( 'settings.editor.none' )}
    </label>
  );
}

function Toggle( { value, onChange, inputId, descriptionId, disabled }: EditorProps ) {
  return (
    <input
      id={inputId}
      type="checkbox"
      className="editor-toggle"
      aria-describedby={descriptionId}
      checked={Boolean( value )}
      disabled={disabled}
      onChange={( event ) => { onChange( event.target.checked ); }}
    />
  );
}

function NumberEditor( props: EditorProps ) {
  const { entry, value, onChange, inputId, descriptionId, disabled } = props;
  const [ text, setText ] = useDraftText( props.invalid ?? value, ( current ) => ( typeof current === 'string' ? current : typeof current === 'number' ? String( current ) : '' ) );
  const isNone = showsNone( props );
  return (
    <span className="editor-number">
      {!isNone && (
        <input
          id={inputId}
          type="number"
          inputMode={entry.kind === 'int' ? 'numeric' : 'decimal'}
          // catalog-ignore: the HTML step token for any decimal, not text a user sees
          step={entry.kind === 'int' ? 1 : 'any'}
          min={entry.minimum}
          max={entry.maximum}
          value={text}
          aria-describedby={descriptionId}
          disabled={disabled}
          onChange={( event ) => {
            setText( event.target.value );
            const parsed = Number( event.target.value );
            if ( event.target.value.trim() !== '' && Number.isFinite( parsed ) && ( entry.kind !== 'int' || Number.isInteger( parsed ) ) ) {
              onChange( parsed );
            } else {
              props.onInvalid?.( event.target.value );
            }
          }}
        />
      )}
      <NoneSwitch {...props} fallback={entry.minimum ?? 0} />
    </span>
  );
}

// Choices of 0 and 1 (gpu_enabled) read as a switch.
function isBinary( choices: readonly unknown[] ): boolean {
  return choices.length === 2 && choices.includes( 0 ) && choices.includes( 1 );
}

function ChoiceEditor( props: EditorProps ) {
  const { entry, value, onChange, inputId, descriptionId, disabled } = props;
  const choices = entry.choices ?? [];
  if ( isBinary( choices ) ) {
    return <Toggle {...props} value={value === 1 || value === true} onChange={( on ) => { onChange( on === true ? 1 : 0 ); }} />;
  }
  const index = choices.findIndex( ( choice ) => same( choice, value ) );
  return (
    <span className="editor-choice">
      {!showsNone( props ) && (
        <select
          id={inputId}
          value={index}
          aria-describedby={descriptionId}
          disabled={disabled}
          onChange={( event ) => { onChange( choices[ Number( event.target.value ) ] ); }}
        >
          {index < 0 && <option value={-1}>{display( value )}</option>}
          {choices.map( ( choice, position ) => (
            <option key={display( choice )} value={position}>{typeof choice === 'string' ? friendlyName( choice ) : display( choice )}</option>
          ) )}
        </select>
      )}
      <NoneSwitch {...props} fallback={choices[ 0 ] ?? ''} />
    </span>
  );
}

export function registeredProfiles( context: EditorContext, schema: Schema, backend: unknown = context.valueOf( 'detector_backend.selected' ) ): string[] {
  return typeof backend === 'string'
    ? placeholderValues( schema, context.paths, [ 'detector_backend', backend, 'profiles', 'variants' ], '<profile>' )
    : [];
}

function VideoTypeEditor( { value, onChange, inputId, descriptionId, disabled, entry, context, schema, path }: EditorProps ) {
  const current = typeof value === 'string' ? value : '';
  const backend = path?.endsWith( '.profiles.default' ) === true ? path.split( '.' )[ 1 ] : undefined;
  const profiles = registeredProfiles( context, schema, backend );
  const blankLabel = entry.nullable === true ? typeName( null ) : t( 'settings.rules.pick' );
  return (
    <select id={inputId} aria-describedby={descriptionId} value={current} disabled={disabled}
      onChange={( event ) => { onChange( event.target.value === '' ? null : event.target.value ); }}>
      {( entry.nullable === true || current === '' ) && <option value="" disabled={entry.nullable !== true}>{blankLabel}</option>}
      {current !== '' && !profiles.includes( current ) && <option value={current} disabled>{typeName( current )}</option>}
      {profiles.map( ( profile ) => <option key={profile} value={profile}>{typeName( profile )}</option> )}
    </select>
  );
}

function TextEditor( props: EditorProps ) {
  const { value, onChange, inputId, descriptionId, disabled } = props;
  return (
    <span className="editor-text">
      {!showsNone( props ) && (
        <input
          id={inputId}
          type="text"
          spellCheck={false}
          aria-describedby={descriptionId}
          value={display( value )}
          disabled={disabled}
          onChange={( event ) => { onChange( event.target.value ); }}
        />
      )}
      <NoneSwitch {...props} fallback="" />
    </span>
  );
}

function PathsEditor( props: EditorProps ) {
  const { value, onChange, inputId, descriptionId, disabled } = props;
  const [ text, setText ] = useDraftText( value, current => Array.isArray( current ) ? current.map( display ).join( '\n' ) : '' );
  const lines = text.split( '\n' );
  return (
    <span className="editor-paths">
      {!showsNone( props ) && (
        <textarea
          id={inputId}
          aria-describedby={descriptionId}
          rows={Math.max( 2, lines.length + 1 )}
          spellCheck={false}
          value={text}
          disabled={disabled}
          onChange={( event ) => { setText( event.target.value ); onChange( event.target.value.split( '\n' ).map( ( line ) => line.trim() ).filter( ( line ) => line !== '' ) ); }}
        />
      )}
      <NoneSwitch {...props} fallback={[]} />
    </span>
  );
}

function SizesEditor( props: EditorProps ) {
  const { value, onChange, inputId, descriptionId, disabled } = props;
  const [ text, setText ] = useDraftText( props.invalid ?? value, ( current ) => ( typeof current === 'string' ? current : Array.isArray( current ) ? current.join( ', ' ) : '' ) );
  return (
    <span className="editor-sizes">
      {!showsNone( props ) && (
        <input
          id={inputId}
          type="text"
          inputMode="numeric"
          value={text}
          disabled={disabled}
          aria-describedby={descriptionId}
          onChange={( event ) => {
            setText( event.target.value );
            const parts = event.target.value.split( /[\s,]+/ ).filter( ( part ) => part !== '' );
            const sizes = parts.map( Number );
            if ( sizes.every( ( size ) => Number.isInteger( size ) ) ) {
              onChange( sizes );
            } else {
              props.onInvalid?.( event.target.value );
            }
          }}
        />
      )}
      <NoneSwitch {...props} fallback={[]} />
    </span>
  );
}

function LabelsEditor( props: EditorProps ) {
  const { entry, schema, value, onChange, disabled } = props;
  const all = ( entry.choices ?? schema.placeholders[ '<label>' ] ?? [] ).map( display );
  const chosen = new Set( Array.isArray( value ) ? value.map( display ) : [] );
  return (
    <span className="editor-labels">
      {!showsNone( props ) && (
        <span role="group" aria-labelledby={`${props.inputId}-label`} aria-describedby={props.descriptionId} className="label-chips">
          {all.map( ( label ) => (
            <label key={label} className="label-chip">
              <input
                type="checkbox"
                checked={chosen.has( label )}
                disabled={disabled}
                onChange={( event ) => {
                  const next = new Set( chosen );
                  if ( event.target.checked ) {
                    next.add( label );
                  } else {
                    next.delete( label );
                  }
                  onChange( all.filter( ( item ) => next.has( item ) ) );
                }}
              />
              <span>{labelName( label )}</span>
            </label>
          ) )}
        </span>
      )}
      <NoneSwitch {...props} fallback={[]} />
    </span>
  );
}

function ColorEditor( { value, onChange, inputId, descriptionId, disabled, invalid, onInvalid }: EditorProps ) {
  const raw = invalid ?? value;
  const parts = Array.isArray( raw ) && raw.length === 3 ? raw.map( String ) : [ '0', '0', '0' ];
  return (
    <span className="editor-color" role="group" aria-labelledby={`${inputId}-label`} aria-describedby={descriptionId}>
      {parts.map( ( part, index ) => (
        <input
          // A color is three fixed positions, so the position is its identity.
          key={`part-${String( index )}`}
          id={index === 0 ? inputId : undefined}
          type="number"
          min={0}
          max={255}
          step={1}
          value={part}
          disabled={disabled}
          aria-label={t( 'settings.editor.color_part', { position: index + 1 } )}
          onChange={( event ) => {
            const next = [ ...parts ];
            next[ index ] = event.target.value;
            if ( next.some( field => field === '' || !Number.isInteger( Number( field ) ) ) ) { onInvalid?.( next ); }
            else { onChange( next.map( Number ) ); }
          }}
        />
      ) )}
    </span>
  );
}

// The saved fields move back to their own editors together on reactivation.
// SettingRow provides the reset action for the entire remembered entry.
function InactiveCensor( { value, inputId, schema }: EditorProps ) {
  const fields = value && typeof value === 'object' ? Object.keys( value ) : [];
  const names = fields.map( field => {
    const row = schema.settings.find( entry => entry.path === `reverse.censor.overrides.<label>.${field}` );
    return row ? settingLabel( row ) : field;
  } );
  return <output id={inputId}>{new Intl.ListFormat( document.documentElement.lang ).format( names )}</output>;
}

export const EDITORS: Readonly<Record<EditorId, ComponentType<EditorProps>>> = {
  toggle: Toggle,
  number: NumberEditor,
  choice: ChoiceEditor,
  text: TextEditor,
  path: TextEditor,
  paths: PathsEditor,
  labels: LabelsEditor,
  color: ColorEditor,
  sizes: SizesEditor,
  inactive_censor: InactiveCensor,
  style_slot: StyleSlot,
  geometry_action: GeometryActionEditor,
  suppression_rules: SuppressionEditor,
  promotion_rules: PromotionEditor,
  refused_pairs: RefusedPairsEditor,
  profile_map: ProfileMapEditor,
  icon_choice: IconPicker,
  video_type: VideoTypeEditor,
};
