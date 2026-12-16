// The visual editor for a censor style, reverse mode's frame style and a
// reverse window's style, in the settings' style slot (settings/structured.tsx).
// Its fields come from the engine's style schema (config.schema styles), so
// a new field appears without changing the form. What to hide shares
// its existing tile render. Standalone editors request their own sample.
import { useContext, useId, useState } from 'react';
import { t } from '../i18n/format';
import { fieldStartingPoint, friendlyName, numericLimits, validValues } from '../settings/guidance';
import { settingLabel, settingTip } from '../settings/text';
import { labelName } from '../i18n/labels';
import type { EditorProps } from '../settings/editors';
import type { FieldSchema } from '../settings/model';
import type { PreviewRequest } from './api';
import { ART_STYLE_PATH, DEFAULT_ART_STYLE, figureItem, tileItem } from './model';
import { Comparison, type Sample } from './Comparison';
import { StickerSources } from './StickerSources';
import { hasExplicitSources, ManageStickerButton, StickerChooser } from './TaggedStickers';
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
  readonly name: string;
  readonly inherited?: string;
  readonly frame: boolean;
  readonly styleType: string;
  readonly field: FieldSchema;
  readonly value: unknown;
  readonly disabled: boolean;
  readonly onChange: ( value: unknown ) => void;
}

function Field( { name, inherited, frame, styleType, field, value, disabled, onChange }: FieldProps ) {
  const id = useId();
  const hint = `${id}-hint`;
  const percent = frame && name === 'dim';
  const frameChoice = frame && ( name === 'method' || name === 'pattern' );
  // The editor already names the field. Show a single registry range
  // and a practical starting point instead of repeating the same limits.
  const numeric = field.kind === 'int' || field.kind === 'number';
  const limits = !numeric ? '' : name === 'strength' ? validValues( field ) : numericLimits( field );
  const start = frameChoice ? t( 'hide.editor.frame_choices' )
    : frame && name === 'strength' ? t( 'hide.editor.frame_strength' ) : fieldStartingPoint( field, styleType );
  let tip = [ 'thickness', 'scale', 'weight', 'color' ].includes( name ) || !start ? settingTip( field ) : '';
  if ( styleType === 'sticker' && name === 'shape' ) { tip = t( 'hide.sticker.shape' ); }
  if ( styleType === 'sticker' && name === 'feather' ) { tip = t( 'hide.sticker.feather' ); }
  let input;
  switch ( field.kind ) {
    case 'choice':
      input = (
        <select id={id} aria-describedby={hint} value={typeof value === 'string' ? value : ''} disabled={disabled}
          onChange={( event ) => { onChange( event.target.value === '' ? undefined : event.target.value ); }}>
          <option value="">{t( 'hide.editor.default' )}</option>
          {( field.choices ?? [] ).map( ( choice ) => <option key={String( choice )} value={String( choice )}
            disabled={frameChoice && ( choice === 'gaussian' || choice === 'hex' )}>{friendlyName( String( choice ) )}</option> )}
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
          min={field.minimum} max={percent ? 100 : field.maximum}
          value={typeof value === 'number' ? ( percent ? Number( ( value * 100 ).toPrecision( 15 ) ) : value ) : ''}
          onChange={( event ) => { onChange( event.target.value === '' ? undefined : Number( event.target.value ) / ( percent ? 100 : 1 ) ); }} />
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
      <label htmlFor={id}>{percent ? t( 'hide.editor.dim' ) : name === 'width_area_safety' ? t( 'hide.editor.horizontal' )
        : name === 'height_area_safety' ? t( 'hide.editor.vertical' ) : settingLabel( field )}</label>
      {input}
      {percent ? <p id={hint} className="editor-hint">{t( 'hide.editor.dim_hint' )}</p> : <p id={hint} className="editor-hint">
        {tip} {limits} {value === undefined && inherited !== undefined && field.kind === 'choice' ? inherited : start}
        {value === undefined && numeric && inherited !== undefined && <> {inherited}</>}
      </p>}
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

// The settings reference also hosts these editors. Sample a part that
// actually inherits the global look, even if its switch is currently off.
function EditorPreview( { entry, path, context, schema }: EditorProps ) {
  const style = context.valueOf( ART_STYLE_PATH );
  const artStyle = typeof style === 'string' ? style : DEFAULT_ART_STYLE;
  const reverse = path?.startsWith( 'reverse.' ) === true;
  const frame = entry.kind === 'frame_style';
  const global = path === 'default_censor_style';
  const label = schema.labels?.find( part => global
    ? context.labels?.get( part.id )?.fields[ 'censor_style' ]?.source === path
    : path?.split( '.' ).includes( part.id ) );
  const item = label ? tileItem( label, 'female' ) : figureItem( 'female', 'front', 'clothed' );
  const request: PreviewRequest = { art: { style: artStyle, item }, seed: 0,
    ...( reverse ? { mode: 'reverse', frame: 'on' } : label ? { labels: [ label.id ] } : {} ) };
  const enabled = path !== undefined && ( frame || label !== undefined );
  const proposed = usePreviews( new Map( [ [ 'preview', request ] ] ), context.overrides ?? {}, enabled, context.resets, context.baseline );
  if ( !enabled ) { return <p className="hide-hint">{t( 'hide.preview.no_sample' )}</p>; }
  return (
    <>
      {global && label && <p className="hide-hint">{t( 'hide.preview.example', { label: labelName( label.id ) } )}</p>}
      <Comparison sample={{ request, proposed, id: 'preview', baseline: context.baseline }} alt={t( 'hide.editor.preview' )} />
    </>
  );
}

const ADVANCED = new Set( [ 'method', 'merge', 'width_area_safety', 'height_area_safety', 'weight', 'scale', 'span_extend' ] );

function inheritedValue( name: string, type: string, props: EditorProps ): string | undefined {
  const { path, context } = props;
  const part = path?.split( '.' ).at( -2 );
  const fields = part === undefined ? undefined : context.labels?.get( part )?.fields;
  const typeValue = name === 'shape' ? context.valueOf( `type_default_shapes.${type}` )
    : name === 'merge' ? context.valueOf( `censor_overlap_strategy.${type}` ) : undefined;
  if ( typeof typeValue === 'string' ) {
    return t( 'hide.editor.type_default', { type: friendlyName( type ), value: friendlyName( typeValue ) } );
  }
  const field = fields?.[ name === 'shape' ? 'censor_shape' : name ];
  if ( field === undefined || !( name === 'shape' || name.endsWith( '_area_safety' ) ) ) { return undefined; }
  const value = typeof field.value === 'number' ? new Intl.NumberFormat( document.documentElement.lang ).format( field.value )
    : friendlyName( String( field.value ) );
  const scope = field.source.startsWith( 'default_' ) ? 'global' : field.source.startsWith( 'reverse.' ) ? 'reverse'
    : field.source.startsWith( 'detector_backend.' ) ? 'detector' : 'part';
  return t( 'hide.editor.inherits', { value, scope } );
}

export function StyleEditor( props: EditorProps & { readonly sample?: Sample; readonly stickerLabel?: string } ) {
  const { schema, value, onChange, disabled, entry } = props;
  const variant = variantOf( entry.kind, schema );
  const styles = value === undefined || value === null ? [ variant.fresh ] : stylesOf( value );
  const many = Array.isArray( value ) || styles.length > 1;
  const common = schema.styles.common;
  const chooser = useContext( StickerChooser );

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

  // Some shipped parts have dozens of weighted variants. Edit one at a
  // time without obscuring the sample, the picker or the Add action.
  const [ selected, select ] = useState( 0 );
  const index = Math.min( selected, styles.length - 1 );
  const style = styles[ index ] ?? variant.fresh;
  const type = typeof style[ 'type' ] === 'string' ? style[ 'type' ] : variant.types[ 0 ] ?? 'blur';
  const own = variant.typeFields( type );
  const folderField = own[ 'dir' ];
  const imagesField = own[ 'images' ];
  const stickerSources = type === 'sticker' && folderField?.kind === 'path' && imagesField?.kind === 'paths';
  const explicit = stickerSources && hasExplicitSources( style );
  const convert = () => {
    emit( styles.map( ( item, at ) => at === index
      ? Object.fromEntries( Object.entries( item ).filter( ( [ key ] ) => key !== 'dir' && key !== 'images' ) )
      : item ) );
  };
  const fields = Object.keys( own ).filter( name => !stickerSources || ( name !== 'dir' && name !== 'images' ) );
  const names = [ ...fields, ...variant.common, ...( many ? [ 'weight' ] : [] ) ];
  const advanced = names.filter( name => ADVANCED.has( name ) );
  const control = ( name: string ) => {
    const field = own[ name ] ?? common[ name ];
    return field === undefined ? null : (
      <Field key={name} name={name} styleType={type} field={field} frame={entry.kind === 'frame_style'}
        inherited={inheritedValue( name, type, props )} value={style[ name ]} disabled={disabled}
        onChange={next => { setField( index, name, next ); }} />
    );
  };
  const add = () => {
    onChange( [ ...styles.map( item => ( { weight: 1, ...item } ) ), { ...variant.fresh, weight: 1 } ] );
    select( styles.length );
  };
  return (
    <div className="style-editor" id={props.inputId}>
      <div className="look-actions">
        {many && (
          <label>{t( 'hide.editor.pick' )}{' '}
            <select value={index} disabled={disabled} onChange={event => { select( Number( event.target.value ) ); }}>
              {styles.map( ( item, at ) => (
                <option key={at} value={at}>{t( 'hide.editor.option', { number: at + 1, kind: friendlyName( String( item[ 'type' ] ) ) } )}</option>
              ) )}
            </select>
          </label>
        )}
        {variant.list && <button className="primary" type="button" disabled={disabled} onClick={add}>{t( 'hide.editor.add' )}</button>}
        {styles.length > 1 && (
          <button type="button" disabled={disabled} onClick={() => {
            emit( styles.filter( ( _style, at ) => at !== index ) );
            select( Math.min( index, styles.length - 2 ) );
          }}>{t( 'hide.editor.remove' )}</button>
        )}
      </div>
      <p className="hide-hint">{many ? t( 'hide.editor.preview_list' ) : t( 'hide.editor.preview_one' )}</p>
      <div className="look-workspace">
        <div className="look-sample">
          {props.sample ? <Comparison sample={props.sample} alt={t( 'hide.editor.preview' )} /> : <EditorPreview {...props} />}
        </div>
        <fieldset className="style-card">
          <legend>{t( 'hide.editor.style', { number: index + 1 } )}</legend>
          {variant.types.length > 1 && (
            <div className="style-field">
              <label htmlFor={`${props.inputId}-type`}>{t( 'hide.editor.type' )}</label>
              <select id={`${props.inputId}-type`} value={type} disabled={disabled} onChange={event => { setType( index, event.target.value ); }}>
                {variant.types.map( choice => <option key={choice} value={choice}>{friendlyName( choice )}</option> )}
              </select>
            </div>
          )}
          {stickerSources && chooser === null && (
            <StickerSources key={`${props.path ?? entry.path}:${index}`} folderField={folderField} imagesField={imagesField}
              directory={style[ 'dir' ]} images={style[ 'images' ]} disabled={disabled} baseline={props.context.baseline}
              revision={JSON.stringify( [ value, props.context.overrides, props.context.resets ] )}
              onFolder={next => { setField( index, 'dir', next ); }} onImages={next => { setField( index, 'images', next ); }} />
          )}
          {stickerSources && chooser !== null && (
            <div className="style-field">
              <p className="hide-hint">{explicit ? t( 'hide.sticker.explicit' ) : t( 'hide.sticker.uses_tags' )}</p>
              {explicit && props.stickerLabel !== undefined && <button type="button" disabled={disabled} onClick={convert}>
                {t( 'hide.sticker.convert' )}
              </button>}
              {props.stickerLabel !== undefined && chooser.manage !== undefined && (
                <ManageStickerButton label={props.stickerLabel} manage={chooser.manage} disabled={disabled} />
              )}
            </div>
          )}
          {names.filter( name => !ADVANCED.has( name ) ).map( control )}
          {advanced.length > 0 && (
            <details className="look-advanced">
              <summary>{t( 'hide.editor.advanced' )}{' '}{new Intl.ListFormat( document.documentElement.lang, { type: 'unit' } ).format(
                advanced.flatMap( name => {
                  const field = own[ name ] ?? common[ name ];
                  return field === undefined || name === 'height_area_safety' ? [] : [ settingLabel( field ) ];
                } ) )}</summary>
              <div className="look-fields">{advanced.map( control )}</div>
            </details>
          )}
        </fieldset>
      </div>
    </div>
  );
}
