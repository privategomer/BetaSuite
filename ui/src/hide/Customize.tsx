import { useId, useState, type Ref } from 'react';
import type { OpenHelp } from '../help/location';
import { t } from '../i18n/format';
import { labelName, unavailableText } from '../i18n/labels';
import type { Editing } from '../settings/draft';
import type { EditorContext } from '../settings/editors';
import { matches } from '../settings/model';
import { SettingRow } from '../settings/SettingRow';
import { SettingRows } from '../settings/SettingsFold';
import { Comparison, type Sample } from './Comparison';
import {
  activatesBackground, activationPath, ART_STYLE_PATH, ITEMS_PATH, showPath, stylePath, triggerPath, unavailableReason,
  without, type LabelInfo, type Role,
} from './model';
import { StyleEditor } from './StyleEditor';

export function lookPath( label: string, role?: Role ): string {
  if ( role === 'show' ) { return showPath( label ); }
  if ( role === 'hide' ) { return `reverse.censor.overrides.${label}.censor_style`; }
  return stylePath( label );
}

// The custom controls replace registry rows. Keep the ability to remove
// a local override, including returning reverse labels to inheritance.
export function SettingActions( { data, path, onHelp, onCancel }: { data: Editing; path: string; onHelp: OpenHelp; onCancel?: () => void } ) {
  const { draft } = data;
  const entry = data.schema.settings.find( item => matches( item.path, path ) );
  const pending = draft.reviewed[ path ] !== undefined;
  const local = draft.saved?.values.get( path )?.source === 'local';
  return (
    <div className="setting-actions">
      {entry && <button type="button" className="link" onClick={event => { onHelp( entry.path, entry.help, event.currentTarget ); }}>
        {t( 'settings.learn_more' )}
      </button>}
      {pending ? <button type="button" onClick={onCancel ?? ( () => { draft.cancel( path ); } )}>{t( 'settings.cancel' )}</button>
        : local && <button type="button" disabled={draft.saving} onClick={() => { draft.edit( path, { reset: true } ); }}>{t( 'settings.reset' )}</button>}
    </div>
  );
}

function WindowActivation( { data, label, savedWindow, onHelp }: Pick<Props, 'data' | 'label' | 'savedWindow' | 'onHelp'> ) {
  const id = useId();
  const { draft } = data;
  const path = activationPath( label );
  const name = labelName( label );
  const overridden = data.values.has( triggerPath( label ) );
  const triggers = data.values.get( 'reverse.trigger.labels' )?.value;
  const listed = Array.isArray( triggers ) && triggers.includes( label );
  return (
    <div>
      <label className="person-windows-switch">
        <input type="checkbox" name="activates_background" aria-describedby={id} disabled={draft.locked || overridden}
          checked={activatesBackground( data, label, draft.reviewed )}
          onChange={event => {
            if ( savedWindow && !event.target.checked && !draft.saved?.values.has( path ) ) { draft.cancel( path ); }
            else { draft.edit( path, { set: event.target.checked } ); }
          }} />
        <span>{t( 'hide.activation.switch', { label: name } )}</span>
      </label>
      <p id={id} className="hide-hint">
        {overridden ? t( 'hide.activation.overridden' ) : t( 'hide.activation.about' )}
        {!overridden && listed && t( 'hide.activation.listed', { label: name } )}
      </p>
      {savedWindow && <SettingActions data={data} path={overridden ? triggerPath( label ) : path} onHelp={onHelp} />}
    </div>
  );
}

interface Props {
  readonly data: Editing;
  readonly labels: readonly LabelInfo[];
  readonly label: string;
  readonly role?: Role;
  readonly savedWindow: boolean;
  readonly hidden: boolean;
  readonly value: unknown;
  readonly context: EditorContext;
  readonly sample: Sample;
  readonly onHelp: OpenHelp;
  readonly select: ( index: number ) => void;
  readonly picker: Ref<HTMLSelectElement>;
  readonly back: () => void;
}

export function Customize( { data, labels, label, role, savedWindow, hidden, context, sample, value, onHelp, select, picker, back }: Props ) {
  const { draft } = data;
  const id = useId();
  const pattern = lookPath( '<label>', role );
  const path = lookPath( label, role );
  const entry = data.schema.settings.find( item => item.path === pattern );
  const view = data.labels.get( label );
  const unavailable = unavailableReason( data, label );
  const name = labelName( label );
  const source = view?.fields[ 'censor_style' ]?.source;
  const working = draft.count > 0 && draft.effective === null;
  const pending = draft.reviewed[ path ] !== undefined;
  const newWindow = role === 'show' && !savedWindow;
  return (
    <section className="hide-customize setting-row" data-path={pattern} aria-labelledby={`${id}-title`}>
      <div className="setting-head">
        <h3 id={`${id}-title`}>{t( 'hide.customize' )}</h3>
        <label className="setting-instance">{t( 'hide.customize.part' )}
          <select ref={picker} value={stylePath( label )} onChange={event => { select( event.target.selectedIndex ); }}>
            {labels.map( item => <option key={item.id} value={stylePath( item.id )}>{labelName( item.id )}</option> )}
          </select>
        </label>
        <button type="button" className="link" onClick={back}>{t( 'hide.customize.back' )}</button>
      </div>
      <div className="label-status">
        <span role="status">
          {unavailable !== undefined ? unavailableText( unavailable )
            : role !== undefined ? t( 'hide.customize.reverse', { role } )
              : hidden ? t( 'hide.customize.hidden' ) : t( 'hide.customize.off' )}
        </span>
        {pending && <span className="badge changed">{t( 'settings.unsaved' )}</span>}
        {role !== 'ignore' && !working && source && (
          <details>
            <summary>{t( 'hide.customize.source', { scope: source === 'default_censor_style' ? 'global'
              : role === 'show' ? 'window' : source.startsWith( 'reverse.' ) ? 'reverse' : 'part' } )}</summary>
            <code>{source}</code>
          </details>
        )}
      </div>
      {role === 'show' && unavailable === undefined && <WindowActivation data={data} label={label} savedWindow={savedWindow} onHelp={onHelp} />}
      {role === 'ignore' ? <Comparison sample={sample} alt={t( 'hide.tile.alt', { label: name } )} /> : entry && (
        <>
          <StyleEditor key={path} entry={entry} schema={data.schema} context={context} value={value} sample={sample}
            path={path} inputId={id} stickerLabel={label} disabled={draft.locked || unavailable !== undefined}
            onChange={next => { draft.edit( path, { set: next } ); }} />
          <SettingActions data={data} path={path} onHelp={onHelp} onCancel={newWindow ? () => {
            // Cancelling a new Show choice must not leave a flag-only window.
            draft.replace( without( draft.reviewed, path, activationPath( label ) ) );
          } : undefined} />
        </>
      )}
    </section>
  );
}

export function Advanced( { data, label, role, onHelp }: Pick<Props, 'data' | 'label' | 'role' | 'onHelp'> ) {
  const [ open, setOpen ] = useState( false );
  const id = useId();
  const shape = lookPath( '<label>', role ).replace( '.censor_style', '.censor_shape' );
  const part = data.rows.find( row => row.entry.path === shape );
  const shown = [ ITEMS_PATH, ART_STYLE_PATH, stylePath( '<label>' ), 'item_overrides.<label>.censor_shape' ];
  const rows = data.rows.filter( row => row.entry.screen === 'what_to_hide' && !shown.includes( row.entry.path ) );
  const byType = rows.filter( row => row.pattern );
  const global = rows.filter( row => !row.pattern );
  return (
    <section className="hide-advanced">
      <button type="button" className="fold-toggle" aria-expanded={open} aria-controls={id} onClick={() => { setOpen( !open ); }}>
        {t( 'hide.advanced' )}
      </button>
      <div id={id} hidden={!open}>
        {open && <>
          <p>{t( 'hide.advanced.order' )}</p>
          {part && role !== 'ignore' && <>
            <h4>{t( 'hide.advanced.part', { label: labelName( label ) } )}</h4>
            <SettingRow row={part} data={data} fixedPath={shape.replace( '<label>', label )} onHelp={onHelp} />
          </>}
          <h4>{t( 'hide.advanced.types' )}</h4>
          <SettingRows rows={byType} data={data} onHelp={onHelp} />
          <h4>{t( 'hide.advanced.global' )}</h4>
          <p>{t( 'hide.advanced.defaults' )}</p>
          <SettingRows rows={global} data={data} onHelp={onHelp} />
        </>}
      </div>
    </section>
  );
}
