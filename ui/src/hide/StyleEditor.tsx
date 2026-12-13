// The visual editor for a censor style, reverse mode's frame style and a
// reverse window's style, in the settings' style slot (settings/structured.tsx).
// Its fields come from the engine's style schema (config.schema styles), so
// a new style type or field needs no change
// here. Above it, the value is drawn by the engine onto the label's tile
// (preview.look, the value sent as a per-run override), so what is seen is
// what a run renders.
import { useId, useMemo } from 'react';
import { t } from '../i18n/format';
import { fieldStartingPoint, friendlyName, validValues } from '../settings/guidance';
import { settingLabel, settingTip } from '../settings/text';
import type { EditorProps } from '../settings/editors';
import type { FieldSchema } from '../settings/model';
import type { PreviewRequest } from './api';
import { ART_STYLE_PATH, DEFAULT_ART_STYLE, figureItem } from './model';
import { usePreviews } from './usePreviews';

type Style = Readonly<Record<string, unknown>>;

const NEW_STYLE: Style = { type: 'blur', method: 'triple_box', strength: 65 };
// Keys the editor shows on every style, after its type's own.
const COMMON_ORDER = [ 'shape', 'feather', 'merge', 'width_area_safety', 'height_area_safety' ];

function isStyle( value: unknown ): value is Style {
  return typeof value === 'object' && value !== null && !Array.isArray( value );
}

function stylesOf( value: unknown ): Style[] {
  if ( Array.isArray( value ) ) {
    return value.filter( isStyle );
  }
  return isStyle( value ) ? [ value ] : [ NEW_STYLE ];
}

function hex( value: unknown ): string {
  const rgb = Array.isArray( value ) && value.length === 3 ? value.map( Number ) : [ 0, 0, 0 ];
  return `#${rgb.map( ( part ) => Math.max( 0, Math.min( 255, part ) ).toString( 16 ).padStart( 2, '0' ) ).join( '' )}`;
}

function rgb( text: string ): number[] {
  return [ 1, 3, 5 ].map( ( start ) => parseInt( text.slice( start, start + 2 ), 16 ) );
}

interface FieldProps {
  readonly styleType: string;
  readonly field: FieldSchema;
  readonly value: unknown;
  readonly disabled: boolean;
  readonly onChange: ( value: unknown ) => void;
}

function Field( { styleType, field, value, disabled, onChange }: FieldProps ) {
  const id = useId();
  const hint = `${id}-hint`;
  let input;
  switch ( field.kind ) {
    case 'choice':
      input = (
        <select id={id} aria-describedby={hint} value={typeof value === 'string' ? value : ''} disabled={disabled}
          onChange={( event ) => { onChange( event.target.value === '' ? undefined : event.target.value ); }}>
          <option value="">{t( 'hide.editor.default' )}</option>
          {( field.choices ?? [] ).map( ( choice ) => <option key={String( choice )} value={String( choice )}>{friendlyName( String( choice ) )}</option> )}
        </select>
      );
      break;
    case 'color':
      input = <input id={id} aria-describedby={hint} type="color" value={hex( value )} disabled={disabled} onChange={( event ) => { onChange( rgb( event.target.value ) ); }} />;
      break;
    case 'int':
    case 'number':
      input = (
        <input id={id} aria-describedby={hint} type="number" disabled={disabled}
          step={field.kind === 'int' ? 1 : 'any'} // catalog-ignore: the HTML step token for any decimal, not text a user sees
          min={field.minimum} max={field.maximum}
          value={typeof value === 'number' ? value : ''}
          onChange={( event ) => { onChange( event.target.value === '' ? undefined : Number( event.target.value ) ); }} />
      );
      break;
    case 'paths':
      input = (
        <input id={id} aria-describedby={hint} type="text" disabled={disabled} value={Array.isArray( value ) ? value.join( ', ' ) : ''}
          onChange={( event ) => {
            const parts = event.target.value.split( ',' ).map( ( part ) => part.trim() ).filter( ( part ) => part !== '' );
            onChange( parts.length === 0 ? undefined : parts );
          }} />
      );
      break;
    default:
      input = (
        <input id={id} aria-describedby={hint} type="text" disabled={disabled} value={typeof value === 'string' ? value : ''}
          onChange={( event ) => { onChange( event.target.value === '' ? undefined : event.target.value ); }} />
      );
  }
  return (
    <div className="style-field">
      <label htmlFor={id}>{settingLabel( field )}</label>
      {input}
      <p id={hint} className="editor-hint">{settingTip( field )} {validValues( field )} {fieldStartingPoint( field, styleType )}</p>
    </div>
  );
}

// What a kind of style may be: its types, the fields after its type's own,
// whether it can be a weighted list, and what a new one starts as. A
// censor look is any type; reverse mode's frame style is one of the frame
// types plus how much it darkens; a window always shows the original
// pixels, so it has only the keys a window takes. From the engine's schema.
interface Variant {
  readonly types: readonly string[];
  readonly typeFields: ( type: string ) => Readonly<Record<string, FieldSchema>>;
  readonly common: readonly string[];
  readonly list: boolean;
  readonly fresh: Style;
}

function variantOf( kind: string, schema: EditorProps[ 'schema' ] ): Variant {
  const styles = schema.styles;
  if ( kind === 'frame_style' ) {
    return {
      types: styles.frame_types ?? Object.keys( styles.types ),
      typeFields: ( type ) => ( { ...( styles.types[ type ] ?? {} ), ...styles.frame_extra } ),
      common: [],
      list: false,
      fresh: { type: 'blur', method: 'triple_box', strength: 7, dim: 0.4 },
    };
  }
  if ( kind === 'window_style' ) {
    const keys = styles.window_keys ?? [ 'type' ];
    return {
      types: [ 'show' ],
      typeFields: () => ( {} ),
      common: COMMON_ORDER.filter( ( name ) => keys.includes( name ) ),
      list: false,
      fresh: { type: 'show' },
    };
  }
  return { types: Object.keys( styles.types ), typeFields: ( type ) => styles.types[ type ] ?? {}, common: COMMON_ORDER, list: true, fresh: NEW_STYLE };
}

// The preview a value is drawn into: a label's look on its tile, a window
// on its tile inside an obscured frame, a frame style on the front figure.
function previewOf( kind: string, path: string | undefined, artStyle: string ): PreviewRequest {
  const parts = path?.split( '.' ) ?? [];
  const front = { style: artStyle, item: figureItem( 'female', 'front', 'unclothed' ) };
  if ( kind === 'frame_style' ) {
    return { art: front, mode: 'reverse', frame: 'on' };
  }
  if ( kind === 'window_style' && parts[ 2 ] !== undefined ) {
    return { art: { style: artStyle, item: `tile.${parts[ 2 ]}.female` }, mode: 'reverse', frame: 'on' };
  }
  const label = parts[ 0 ] === 'item_overrides' ? parts[ 1 ] : undefined;
  return label === undefined ? { art: front } : { art: { style: artStyle, item: `tile.${label}.female` }, labels: [ label ] };
}

export function StyleEditor( props: EditorProps ) {
  const { schema, value, onChange, disabled, context, path, entry } = props;
  const variant = variantOf( entry.kind, schema );
  const styles = value === undefined || value === null ? [ variant.fresh ] : stylesOf( value );
  const many = Array.isArray( value ) || styles.length > 1;
  const common = schema.styles.common;

  const emit = ( next: Style[] ) => {
    onChange( next.length === 1 && !many ? next[ 0 ] : next );
  };
  const setField = ( index: number, name: string, fieldValue: unknown ) => {
    emit( styles.map( ( style, at ) => {
      if ( at !== index ) {
        return style;
      }
      const rest = Object.fromEntries( Object.entries( style ).filter( ( [ key ] ) => key !== name ) );
      return fieldValue === undefined ? rest : { ...rest, [ name ]: fieldValue };
    } ) );
  };
  const setType = ( index: number, type: string ) => {
    // A new type keeps only the keys every type shares (and a frame's dim).
    const kept = ( key: string ) => key in common || key in schema.styles.frame_extra && entry.kind === 'frame_style';
    emit( styles.map( ( style, at ) => ( at === index
      ? { ...Object.fromEntries( Object.entries( style ).filter( ( [ key ] ) => kept( key ) ) ), type }
      : style ) ) );
  };

  // The value as a run would draw it. A list draws one of its looks.
  const styleValue = context.valueOf( ART_STYLE_PATH );
  const artStyle = typeof styleValue === 'string' ? styleValue : DEFAULT_ART_STYLE;
  const requests = useMemo( () => new Map<string, PreviewRequest>( [ [ 'preview', previewOf( entry.kind, path, artStyle ) ] ] ),
    [ entry.kind, path, artStyle ] );
  const previews = usePreviews( requests, path === undefined ? {} : { [ path ]: value ?? variant.fresh }, path !== undefined );
  const drawn = previews.drawn.get( 'preview' );

  return (
    <div className="style-editor" id={props.inputId}>
      {drawn !== undefined && (
        <figure className="style-preview">
          <img src={drawn.url} alt={t( 'hide.editor.preview' )} />
          <figcaption>{many ? t( 'hide.editor.preview_list' ) : t( 'hide.editor.preview_one' )}</figcaption>
        </figure>
      )}
      {styles.map( ( style, index ) => {
        const type = typeof style[ 'type' ] === 'string' ? style[ 'type' ] : variant.types[ 0 ] ?? 'blur';
        const own = variant.typeFields( type );
        return (
          <fieldset key={index} className="style-card">
            <legend>{t( 'hide.editor.style', { number: index + 1 } )}</legend>
            {variant.types.length > 1 && (
              <div className="style-field">
                <label htmlFor={`${props.inputId}-type-${String( index )}`}>{t( 'hide.editor.type' )}</label>
                <select id={`${props.inputId}-type-${String( index )}`} value={type} disabled={disabled} onChange={( event ) => { setType( index, event.target.value ); }}>
                  {variant.types.map( ( choice ) => <option key={choice} value={choice}>{friendlyName( choice )}</option> )}
                </select>
              </div>
            )}
            {Object.entries( own ).map( ( [ name, field ] ) => (
              <Field key={name} styleType={type} field={field} value={style[ name ]} disabled={disabled} onChange={( next ) => { setField( index, name, next ); }} />
            ) )}
            {[ ...variant.common, ...( many ? [ 'weight' ] : [] ) ].map( ( name ) => {
              const field = common[ name ];
              return field === undefined ? null
                : <Field key={name} styleType={type} field={field} value={style[ name ]} disabled={disabled} onChange={( next ) => { setField( index, name, next ); }} />;
            } )}
            {styles.length > 1 && (
              <button type="button" disabled={disabled} onClick={() => { emit( styles.filter( ( _style, at ) => at !== index ) ); }}>
                {t( 'hide.editor.remove' )}
              </button>
            )}
          </fieldset>
        );
      } )}
      {variant.list && (
        <button type="button" disabled={disabled} onClick={() => { onChange( [ ...styles.map( ( style ) => ( { weight: 1, ...style } ) ), { ...variant.fresh, weight: 1 } ] ); }}>
          {t( 'hide.editor.add' )}
        </button>
      )}
    </div>
  );
}
