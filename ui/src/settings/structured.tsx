// Editors for the values set as a whole: suppression and promotion rules,
// refused pairs, the path-pattern profile map, a geometry action, and the
// slot where a censor style's visual editor goes. Rule fields come from
// config.schema (rules), each with its own label and tip.
import { createElement, useContext, useId, type ComponentType } from 'react';
import { t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { lookName, typeName } from '../library/names';
import { registeredProfiles, type EditorProps } from './editors';
import { friendlyName, validValues } from './guidance';
import { matches, type FieldSchema } from './model';
import { SettingLink } from './settingLink';
import { settingLabel, settingTip } from './text';

type Rule = Readonly<Record<string, unknown>>;

function isRecord( value: unknown ): value is Readonly<Record<string, unknown>> {
  return typeof value === 'object' && value !== null && !Array.isArray( value );
}

function rulesOf( value: unknown ): Rule[] {
  return Array.isArray( value ) ? value.filter( isRecord ) : [];
}

function display( value: unknown ): string {
  return typeof value === 'string' ? value : JSON.stringify( value );
}

// --- one field of a rule ---------------------------------------------------

interface FieldProps {
  readonly name: string;
  readonly field: FieldSchema;
  readonly value: unknown;
  readonly onChange: ( value: unknown ) => void;
  readonly disabled: boolean;
  readonly checkbox?: boolean;
  readonly optionName?: ( value: string ) => string;
}

// An optional field left empty is left out of the rule: the engine's
// checks say when a rule needs it.
function FieldInput( { name, field, value, onChange, disabled, checkbox = false, optionName }: FieldProps ) {
  const id = useId();
  const label = settingLabel( field );
  const hintId = `${id}-hint`;
  const hint = validValues( field );
  const control = ( () => {
    if ( field.kind === 'bool' ) {
      if ( checkbox ) {
        return <input id={id} aria-describedby={hintId} type="checkbox" checked={value === true} disabled={disabled}
          onChange={event => { onChange( event.target.checked ); }} />;
      }
      return (
        <select id={id} aria-describedby={hintId} value={typeof value === 'boolean' ? String( value ) : ''} disabled={disabled}
          onChange={( event ) => { onChange( event.target.value === '' ? undefined : event.target.value === 'true' ); }}>
          <option value="">{t( 'settings.rules.unset' )}</option>
          <option value={String( true )}>{t( 'settings.rules.yes' )}</option>
          <option value={String( false )}>{t( 'settings.rules.no' )}</option>
        </select>
      );
    }
    if ( field.choices !== undefined ) {
      const index = field.choices.findIndex( ( choice ) => display( choice ) === display( value ) );
      return (
        <select id={id} aria-describedby={hintId} value={index} disabled={disabled}
          onChange={( event ) => { const at = Number( event.target.value ); onChange( at < 0 ? undefined : field.choices?.[ at ] ); }}>
          <option value={-1}>{t( 'settings.rules.unset' )}</option>
          {field.choices.map( ( choice, at ) => <option key={display( choice )} value={at}>{optionName?.( display( choice ) )
            ?? ( field.label.endsWith( 'rule_overlap.label' ) || field.label.endsWith( 'rule_requires_mode.label' ) ? friendlyName( display( choice ) ) : labelName( display( choice ) ) )}</option> )}
        </select>
      );
    }
    if ( field.kind === 'number' || field.kind === 'int' ) {
      return (
        <input id={id} aria-describedby={hintId} type="number" disabled={disabled} min={field.minimum} max={field.maximum}
          // catalog-ignore: the HTML step token for any decimal, not text a user sees
          step={field.kind === 'int' ? 1 : 'any'}
          value={typeof value === 'number' ? value : ''}
          onChange={( event ) => { onChange( event.target.value.trim() === '' ? undefined : Number( event.target.value ) ); }} />
      );
    }
    return (
      <input id={id} aria-describedby={hintId} type="text" disabled={disabled} value={value === undefined ? '' : display( value )}
        onChange={( event ) => { onChange( event.target.value === '' ? undefined : event.target.value ); }} />
    );
  } )();
  return (
    <span className="rule-field" data-field={name}>
      <label htmlFor={id}>{label}</label>
      {control}
      <span id={hintId} className="editor-hint">{settingTip( field )} {hint}</span>
    </span>
  );
}

function without( record: Readonly<Record<string, unknown>>, name: string ): Record<string, unknown> {
  return Object.fromEntries( Object.entries( record ).filter( ( [ key ] ) => key !== name ) );
}

function withField( rule: Rule, name: string, value: unknown ): Rule {
  return value === undefined ? without( rule, name ) : { ...rule, [ name ]: value };
}

// --- a list of rules -------------------------------------------------------

interface RuleListProps {
  readonly rules: readonly Rule[];
  readonly fields: Readonly<Record<string, FieldSchema>>;
  readonly onChange: ( rules: Rule[] ) => void;
  readonly disabled: boolean;
  // Fields shown by a nested editor rather than as an input.
  readonly nested?: ( rule: Rule, change: ( rule: Rule ) => void ) => React.ReactNode;
  readonly skip?: readonly string[];
  readonly addLabel: string;
}

function RuleList( { rules, fields, onChange, disabled, nested, skip = [], addLabel }: RuleListProps ) {
  const names = Object.keys( fields ).filter( ( name ) => !skip.includes( name ) );
  return (
    <div className="rule-list">
      {rules.map( ( rule, index ) => {
        const change = ( next: Rule ) => { onChange( rules.map( ( item, at ) => ( at === index ? next : item ) ) ); };
        return (
          // A rule has no identity of its own besides its place in the list.
          <div className="rule" key={`rule-${String( index )}`}>
            {names.map( ( name ) => {
              const field = fields[ name ];
              return field === undefined ? null : (
                <FieldInput key={name} name={name} field={field} value={rule[ name ]} disabled={disabled}
                  onChange={( value ) => { change( withField( rule, name, value ) ); }} />
              );
            } )}
            {nested?.( rule, change )}
            <button type="button" disabled={disabled} onClick={() => { onChange( rules.filter( ( _item, at ) => at !== index ) ); }}>
              {t( 'settings.rules.remove' )}
            </button>
          </div>
        );
      } )}
      <button type="button" disabled={disabled} onClick={() => { onChange( [ ...rules, {} ] ); }}>{addLabel}</button>
    </div>
  );
}

// --- rules keyed by label ---------------------------------------------------

interface ByLabelProps extends EditorProps {
  readonly renderRules: ( rules: readonly Rule[], change: ( rules: Rule[] ) => void ) => React.ReactNode;
}

// { label: [ rule, ... ] }: one section per label, and a picker to add one.
function RulesByLabel( { value, onChange, schema, disabled, renderRules }: ByLabelProps ) {
  const groups = isRecord( value ) ? value : {};
  const labels = schema.placeholders[ '<label>' ] ?? [];
  const unused = labels.filter( ( label ) => !( label in groups ) );
  const addId = useId();
  const set = ( label: string, rules: Rule[] | undefined ) => {
    onChange( rules === undefined || rules.length === 0 ? without( groups, label ) : { ...groups, [ label ]: rules } );
  };
  return (
    <div className="rules-by-label">
      {Object.entries( groups ).map( ( [ label, rules ] ) => (
        <fieldset key={label} className="rule-group">
          <legend>{t( 'settings.rules.for_label', { label: labelName( label ) } )}</legend>
          {renderRules( rulesOf( rules ), ( next ) => { set( label, next ); } )}
        </fieldset>
      ) )}
      {unused.length > 0 && (
        <span className="rule-add-label">
          <label htmlFor={addId}>{t( 'settings.rules.add_label' )}</label>
          <select id={addId} value="" disabled={disabled}
            onChange={( event ) => { if ( event.target.value !== '' ) { set( event.target.value, [ {} ] ); } }}>
            <option value="">{t( 'settings.rules.pick' )}</option>
            {unused.map( ( label ) => <option key={label} value={label}>{labelName( label )}</option> )}
          </select>
        </span>
      )}
    </div>
  );
}

const LEGACY_FACE = '640m_face_thresholds';
const THRESHOLD = 'both_above_threshold';

function suppressionRules( entry: unknown ): Rule[] {
  return isRecord( entry ) ? [ entry ] : rulesOf( entry );
}

function saveRules( groups: Rule, target: string, rules: readonly Rule[] ): Rule {
  // This setting merges by target. An empty list masks the shipped rules
  // for the target, and a single-rule mapping can still be edited in place.
  return { ...groups, [ target ]: isRecord( groups[ target ] ) && rules.length === 1 ? rules[ 0 ] : rules };
}

function Cutoff( { label, editor }: { readonly label: string; readonly editor: EditorProps } ) {
  const link = useContext( SettingLink );
  const field = editor.context.labels?.get( label )?.fields[ 'min_prob' ];
  if ( field === undefined || typeof field.value !== 'number' ) { return null; }
  const name = labelName( label );
  const canLink = link !== null && editor.schema.settings.some( setting => matches( setting.path, field.source ) );
  return (
    <div>
      <span>{t( 'settings.rules.cutoff_value', { label: name, value: String( field.value ) } )}</span>{' '}
      {canLink && (
        <button type="button" className="link" disabled={editor.disabled} onClick={() => { link.open( field.source ); }}>
          {t( 'settings.rules.edit_cutoff', { label: name } )}
        </button>
      )}
      <details>
        <summary>{t( 'settings.rules.cutoff_source', { source: field.source } )}</summary>
        <ul>
          {field.chain.map( layer => (
            <li key={layer.source}>{t( 'settings.rules.cutoff_layer', {
              source: layer.source, value: layer.value === undefined ? '' : display( layer.value ), effective: layer.wins === true ? 'yes' : 'no',
            } )}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}

function SuppressionRule( { editor, rule, target, labels, variant, activeBackend, change, move, remove }: {
  readonly editor: EditorProps;
  readonly rule: Rule;
  readonly target: string;
  readonly labels: readonly string[];
  readonly variant: string | null;
  readonly activeBackend: boolean;
  readonly change: ( next: Rule ) => void;
  readonly move: ( label: string, next: Rule ) => void;
  readonly remove: () => void;
} ) {
  const targetId = useId();
  const { schema, disabled } = editor;
  const fields = schema.rules[ 'suppression' ] ?? {};
  const legacy = rule[ 'condition' ] === LEGACY_FACE;
  const shown = legacy ? { ...rule, condition: THRESHOLD, require_unique_match: true, variants: [ '640m' ] } : rule;
  const condition = shown[ 'condition' ] ?? fields[ 'condition' ]?.default;
  const variants = shown[ 'variants' ];
  const selected = Array.isArray( variants ) ? variants.map( display ) : [];
  const suppressor = shown[ 'suppressed_by' ];
  const targetOptions = labels.includes( target ) ? labels : [ target, ...labels ];
  const hasVariantAxis = schema.settings.some( setting => setting.path === editor.path?.replace( /class_suppression$/u, 'model_variant' ) );
  const inactiveVariant = variant !== null && Array.isArray( variants ) && !selected.includes( variant );
  return (
    <div className="rule">
      <span className="rule-field">
        <label htmlFor={targetId}>{t( 'settings.rules.target' )}</label>
        <select id={targetId} disabled={disabled} value={target} onChange={event => { move( event.target.value, shown ); }}>
          {targetOptions.map( label => <option key={label} value={label}>{labelName( label )}</option> )}
        </select>
      </span>
      {Object.entries( fields ).map( ( [ name, field ] ) => {
        if ( name === 'margin' && condition !== 'margin' ) { return null; }
        if ( name === 'variants' ) {
          if ( !hasVariantAxis ) { return null; }
          return (
            <fieldset key={name} className="rule-requirements rule-field" data-field={name}>
              <legend>{settingLabel( field )}</legend>
              {field.choices?.map( choice => {
                const variantName = display( choice );
                return (
                  <label key={variantName}>
                    <input type="checkbox" checked={selected.includes( variantName )} disabled={disabled}
                      onChange={event => {
                        const next = event.target.checked ? [ ...selected, variantName ] : selected.filter( item => item !== variantName );
                        change( withField( shown, name, next.length === 0 ? undefined : next ) );
                      }} />
                    {variantName}
                  </label>
                );
              } )}
              <span className="editor-hint">{settingTip( field )}</span>
            </fieldset>
          );
        }
        const choices = name === 'condition' ? field.choices?.filter( choice => choice !== LEGACY_FACE )
          : name === 'suppressed_by' ? field.choices?.filter( choice => choice !== target
            && ( choice === suppressor || labels.includes( display( choice ) ) ) ) : field.choices;
        return (
          <FieldInput key={name} name={name} field={{ ...field, choices }} disabled={disabled} checkbox
            optionName={name === 'condition' ? friendlyName : undefined}
            value={name === 'condition' ? condition : shown[ name ] ?? field.default}
            onChange={value => {
              if ( name === 'condition' ) {
                const edited = withField( shown, name, value ?? field.default );
                change( edited[ name ] === THRESHOLD ? without( edited, 'margin' ) : edited );
              } else {
                change( withField( name === 'min_iou' ? rule : shown, name, value ) );
              }
            }} />
        );
      } )}
      <button type="button" disabled={disabled} onClick={remove}>{t( 'settings.rules.remove' )}</button>
      {legacy && <span className="editor-hint">{t( 'settings.rules.legacy_face' )}</span>}
      {condition === THRESHOLD && activeBackend && (
        <div className="rule-cutoffs">
          {inactiveVariant ? t( 'settings.rules.inactive_variant', { variant } )
            : editor.context.labelsResolved === true ? (
              <>
                <Cutoff label={target} editor={editor} />
                {typeof suppressor === 'string' && <Cutoff label={suppressor} editor={editor} />}
              </>
            ) : t( 'settings.rules.resolve_cutoffs' )}
        </div>
      )}
    </div>
  );
}

export function SuppressionEditor( props: EditorProps ) {
  const { value, onChange, schema, context, path, disabled } = props;
  const groups = isRecord( value ) ? value : {};
  const backend = path?.split( '.' )[ 1 ] ?? '';
  const selectedBackend = context.valueOf( 'detector_backend.selected' );
  const activeBackend = selectedBackend === backend;
  const variant = context.valueOf( `detector_backend.${backend}.model_variant` );
  const adapterLabels = schema.backends?.[ backend ]?.labels ?? schema.placeholders[ '<label>' ] ?? [];
  const labels = activeBackend && context.labels?.size
    ? [ ...new Set( [ ...adapterLabels, ...[ ...context.labels.values() ].filter( label => label.available ).map( label => label.label ) ] ) ]
    : adapterLabels;
  const addId = useId();
  const add = ( target: string ) => { onChange( saveRules( groups, target, [ ...suppressionRules( groups[ target ] ), {} ] ) ); };
  const unused = labels.filter( label => suppressionRules( groups[ label ] ).length === 0 );
  return (
    <div className="rules-by-label">
      {Object.entries( groups ).map( ( [ target, entry ] ) => {
        const rules = suppressionRules( entry );
        if ( !rules.length ) { return null; }
        return (
          <fieldset key={target} className="rule-group">
            <legend>{t( 'settings.rules.for_label', { label: labelName( target ) } )}</legend>
            <div className="rule-list">
              {rules.map( ( rule, index ) => {
                const remaining = () => rules.filter( ( _, at ) => at !== index );
                return (
                  <SuppressionRule key={index} editor={props} rule={rule} target={target} labels={labels}
                    variant={typeof variant === 'string' ? variant : null} activeBackend={activeBackend}
                    change={next => { onChange( saveRules( groups, target, rules.map( ( item, at ) => at === index ? next : item ) ) ); }}
                    move={( label, next ) => {
                      onChange( saveRules( saveRules( groups, target, remaining() ), label, [ ...suppressionRules( groups[ label ] ), next ] ) );
                    }}
                    remove={() => { onChange( saveRules( groups, target, remaining() ) ); }} />
                );
              } )}
              <button type="button" disabled={disabled} onClick={() => { add( target ); }}>{t( 'settings.rules.add' )}</button>
            </div>
          </fieldset>
        );
      } )}
      {unused.length > 0 && (
        <span className="rule-add-label">
          <label htmlFor={addId}>{t( 'settings.rules.add_label' )}</label>
          <select id={addId} value="" disabled={disabled} onChange={event => { if ( event.target.value !== '' ) { add( event.target.value ); } }}>
            <option value="">{t( 'settings.rules.pick' )}</option>
            {unused.map( label => <option key={label} value={label}>{labelName( label )}</option> )}
          </select>
        </span>
      )}
    </div>
  );
}

export function PromotionEditor( props: EditorProps ) {
  const fields = props.schema.rules[ 'promotion' ] ?? {};
  const requirement = props.schema.rules[ 'promotion_requirement' ] ?? {};
  return (
    <RulesByLabel {...props} renderRules={( rules, change ) => (
      <RuleList rules={rules} fields={fields} onChange={change} disabled={props.disabled} skip={[ 'requires' ]}
        addLabel={t( 'settings.rules.add' )}
        nested={( rule, changeRule ) => (
          <fieldset className="rule-requirements">
            <legend>{t( 'settings.rules.requirements' )}</legend>
            <RuleList rules={rulesOf( rule[ 'requires' ] )} fields={requirement} disabled={props.disabled}
              addLabel={t( 'settings.rules.add_requirement' )}
              onChange={( next ) => { changeRule( withField( rule, 'requires', next.length === 0 ? undefined : next ) ); }} />
          </fieldset>
        )} />
    )} />
  );
}

// --- refused pairs: [ 'label<-suppressor', ... ] ------------------------------

const PAIR = '<-';

export function RefusedPairsEditor( { value, onChange, schema, inputId, disabled }: EditorProps ) {
  const pairs = Array.isArray( value ) ? value.map( display ) : [];
  const labels = schema.placeholders[ '<label>' ] ?? [];
  const split = ( pair: string ): [ string, string ] => {
    const [ label = '', suppressor = '' ] = pair.split( PAIR );
    return [ label, suppressor ];
  };
  const set = ( index: number, label: string, suppressor: string ) => {
    onChange( pairs.map( ( pair, at ) => ( at === index ? `${label}${PAIR}${suppressor}` : pair ) ) );
  };
  const picker = ( id: string, current: string, pick: ( value: string ) => void ) => (
    <select id={id} value={current} disabled={disabled} onChange={( event ) => { pick( event.target.value ); }}>
      <option value="">{t( 'settings.rules.pick' )}</option>
      {labels.map( ( label ) => <option key={label} value={label}>{labelName( label )}</option> )}
    </select>
  );
  return (
    <div className="rule-list">
      {pairs.map( ( pair, index ) => {
        const [ label, suppressor ] = split( pair );
        const id = `${inputId}-pair-${String( index )}`;
        return (
          <div className="rule" key={id}>
            <span className="rule-field">
              <label htmlFor={`${id}-label`}>{t( 'settings.pairs.label' )}</label>
              {picker( `${id}-label`, label, ( next ) => { set( index, next, suppressor ); } )}
            </span>
            <span className="rule-field">
              <label htmlFor={`${id}-by`}>{t( 'settings.pairs.suppressor' )}</label>
              {picker( `${id}-by`, suppressor, ( next ) => { set( index, label, next ); } )}
            </span>
            <button type="button" disabled={disabled} onClick={() => { onChange( pairs.filter( ( _item, at ) => at !== index ) ); }}>
              {t( 'settings.rules.remove' )}
            </button>
          </div>
        );
      } )}
      <button type="button" disabled={disabled} onClick={() => { onChange( [ ...pairs, PAIR ] ); }}>{t( 'settings.pairs.add' )}</button>
    </div>
  );
}

// --- profile map: { glob: profile } or None ---------------------------------------

export function ProfileMapEditor( { value, onChange, context, disabled, entry, schema, inputId, invalid, onInvalid }: EditorProps ) {
  const map = Array.isArray( invalid ) ? invalid as [ string, string ][] : isRecord( value ) ? Object.entries( value ).map( ( [ pattern, profile ] ) => [ pattern, display( profile ) ] as const ) : [];
  const profiles = registeredProfiles( context, schema );
  const write = ( rows: ReadonlyArray<readonly [ string, string ]> ) => {
    if ( new Set( rows.map( ( [ pattern ] ) => pattern ) ).size !== rows.length ) {
      onInvalid?.( rows );
      return;
    }
    onChange( rows.length === 0 && entry.nullable === true ? null : Object.fromEntries( rows ) );
  };
  return (
    <div className="rule-list">
      {map.map( ( [ pattern, profile ], index ) => {
        const id = `${inputId}-pattern-${String( index )}`;
        const change = ( next: readonly [ string, string ] ) => { write( map.map( ( row, at ) => ( at === index ? next : row ) ) ); };
        return (
          <div className="rule" key={id}>
            <span className="rule-field">
              <label htmlFor={`${id}-glob`}>{t( 'settings.profile_map.pattern' )}</label>
              <input id={`${id}-glob`} type="text" spellCheck={false} value={pattern} disabled={disabled}
                onChange={( event ) => { change( [ event.target.value, profile ] ); }} />
            </span>
            <span className="rule-field">
              <label htmlFor={`${id}-profile`}>{t( 'settings.profile_map.profile' )}</label>
              <select id={`${id}-profile`} value={profile} disabled={disabled} onChange={( event ) => { change( [ pattern, event.target.value ] ); }}>
                <option value="">{t( 'settings.rules.pick' )}</option>
                {profile !== '' && !profiles.includes( profile ) && <option value={profile} disabled>{typeName( profile )}</option>}
                {profiles.map( ( name ) => <option key={name} value={name}>{typeName( name )}</option> )}
              </select>
            </span>
            <button type="button" disabled={disabled} onClick={() => { write( map.filter( ( _row, at ) => at !== index ) ); }}>
              {t( 'settings.rules.remove' )}
            </button>
          </div>
        );
      } )}
      <button type="button" disabled={disabled} onClick={() => { write( [ ...map, [ '', profiles[ 0 ] ?? '' ] ] ); }}>
        {t( 'settings.profile_map.add' )}
      </button>
    </div>
  );
}

// --- geometry action: one action, or one per bound ------------------------------

export function GeometryActionEditor( { value, onChange, schema, disabled, inputId }: EditorProps ) {
  const actions = schema.geometry_actions;
  const bound = ( name: 'min' | 'max' ): string => ( isRecord( value ) ? display( value[ name ] ) : display( value ) );
  const picker = ( name: 'min' | 'max', label: string ) => (
    <span className="rule-field">
      <label htmlFor={name === 'min' ? inputId : `${inputId}-${name}`}>{label}</label>
      <select id={name === 'min' ? inputId : `${inputId}-${name}`} value={bound( name )} disabled={disabled}
        onChange={( event ) => { onChange( { min: bound( 'min' ), max: bound( 'max' ), [ name ]: event.target.value } ); }}>
        {actions.map( ( action ) => <option key={action} value={action}>{friendlyName( action )}</option> )}
      </select>
    </span>
  );
  return (
    <span className="editor-geometry">
      {picker( 'min', t( 'settings.geometry.min' ) )}
      {picker( 'max', t( 'settings.geometry.max' ) )}
    </span>
  );
}

// --- the style slot -----------------------------------------------------------

// Visual editors for censor, window and frame styles register here by the
// setting kind they edit (the what-to-hide screen registers censor_style).
// A kind with none summarizes the style; the row still offers reset and
// shows what a change costs.
const registered = new Map<string, ComponentType<EditorProps>>();

export function registerStyleEditor( kind: string, editor: ComponentType<EditorProps> ): void {
  registered.set( kind, editor );
}

export function StyleSlot( props: EditorProps ) {
  const editor = registered.get( props.entry.kind );
  if ( editor !== undefined ) {
    return createElement( editor, props );
  }
  const styles = Array.isArray( props.value ) ? rulesOf( props.value ) : isRecord( props.value ) ? [ props.value ] : [];
  return (
    <span className="style-slot">
      <span className="editor-hint">{t( 'settings.style.count', { count: styles.length } )}</span>
      <ul id={props.inputId} className="style-list">
        {styles.map( ( style, index ) => <li key={index}>{lookName( display( style[ 'type' ] ) )}</li> )}
      </ul>
      <span className="editor-hint">{t( 'settings.style.edit_elsewhere' )}</span>
      <button type="button" disabled>{t( 'settings.style.edit' )}</button>
    </span>
  );
}
