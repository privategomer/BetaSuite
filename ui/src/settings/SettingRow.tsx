// Each instance edits its own concrete path in the page's draft.
import { useContext, useId, useLayoutEffect, useMemo, useRef } from 'react';
import { heldResets, heldValues } from '../hide/model';
import type { OpenHelp } from '../help/location';
import { t } from '../i18n/format';
import { labelName, unavailableText } from '../i18n/labels';
import { CostNotice } from './DraftBar';
import type { Editing } from './draft';
import { EDITORS } from './editors';
import { instanceLabel, startingValue, validValues } from './guidance';
import { labelFacts, labelStatusText } from './labelStatus';
import { instances, unmet, worstCost, type Row, type ValueRow } from './model';
import { SettingLink } from './settingLink';
import { problemText, requirementText, rowCostTag, settingLabel, settingTip, sourceName } from './text';

interface SettingRowProps {
  readonly row: Row;
  readonly fixedPath?: string;
  readonly data: Editing;
  readonly onHelp: OpenHelp;
}

export function SettingRow( { row, data, onHelp, fixedPath }: SettingRowProps ) {
  const { draft } = data;
  const { entry } = row;
  const inputId = useId();
  const section = useRef<HTMLElement>( null );
  const destination = useContext( SettingLink )?.destination;
  const guidanceId = `${inputId}-guidance`;
  const statusId = `${inputId}-status`;
  const choices = useMemo( () => ( row.pattern ? instances( data.schema, [ ...data.values.keys(), ...draft.reviewedKeys() ], entry.path ) : [ entry.path ] ),
    [ row.pattern, data, entry.path, draft ] );
  const chosen = fixedPath ?? draft.instances.get( entry.path )
    ?? choices.find( choice => draft.saved?.values.get( choice )?.problems?.length )
    ?? choices[ 0 ] ?? entry.path;
  const path = choices.includes( chosen ) ? chosen : ( choices[ 0 ] ?? entry.path );
  const held: ValueRow | undefined = data.values.get( path );
  const pending = draft.reviewed[ path ];
  const invalid = draft.invalid.has( path );
  const automatic = entry.saving === 'automatic';
  const single = draft.count === 1 && ( pending !== undefined || invalid );
  const busy = draft.locked || draft.saving;

  const facts = row.pattern ? labelFacts( entry.path, path, data.labels ) : null;
  // A per-label value not set at this tier starts from what it resolves to.
  const trigger = entry.path === 'reverse.trigger.overrides.<label>'
    ? data.labels.get( path.split( '.' ).at( -1 ) ?? '' )?.triggers_effect : undefined;
  const current = held !== undefined ? held.value : trigger ?? facts?.value ?? null;
  const shown = pending !== undefined && 'set' in pending ? pending.set : current;
  const Editor = row.editor === null ? null : EDITORS[ row.editor ];
  const valueOf = ( other: string ) => data.values.get( other )?.value;
  const context = { baseline: draft.saved ?? undefined, labels: data.labels,
    labelsResolved: draft.count === 0 || draft.effective !== null,
    paths: [ ...data.values.keys() ], valueOf, overrides: heldValues( draft.reviewed ), resets: heldResets( draft.reviewed ) };
  const missing = unmet( entry, valueOf );
  // Only a resolved parent can make an editor inactive. Sparse config
  // responses still leave the dry run responsible for rejecting invalid edits.
  const unmetParents = missing.filter( ( requirement ) => data.values.has( requirement.path ) );
  const locked = unmetParents.length > 0;
  const unavailable = row.pattern && choices.length === 0;
  useLayoutEffect( () => {
    if ( destination?.path !== path || destination.row.entry.path !== entry.path ) { return; }
    const input = document.getElementById( inputId );
    ( input?.matches( ':enabled' ) === true ? input : section.current )?.focus();
  }, [ destination, inputId, path, entry.path ] );
  const parentLabel = ( parentPath: string ) => {
    const parent = data.rows.find( ( other ) => other.entry.path === parentPath );
    return parent === undefined ? parentPath : settingLabel( parent.entry );
  };

  return (
    <section ref={section} tabIndex={-1} className={`setting-row${locked ? ' inactive' : ''}`} aria-labelledby={`${inputId}-label`} data-path={entry.path}>
      <div className="setting-head">
        <label id={`${inputId}-label`} htmlFor={inputId} className="setting-label">{path.endsWith( '.width_area_safety' ) ? t( 'hide.editor.horizontal' )
          : path.endsWith( '.height_area_safety' ) ? t( 'hide.editor.vertical' ) : settingLabel( entry )}</label>
        {automatic && <span className="badge">{t( 'settings.automatic' )}</span>}
        {( pending !== undefined || invalid ) && <span className="badge">{t( 'settings.unsaved' )}</span>}
        {held !== undefined && pending === undefined && <span className={`badge source-${held.source}`}>{sourceName( held.source )}</span>}
        {held?.changed === true && <span className="badge changed">{t( 'settings.changed' )}</span>}
        <span className={`badge cost-${worstCost( entry.moves ) ?? ( entry.may_move.length > 0 ? 'some' : 'none' )}`}>{rowCostTag( entry )}</span>
      </div>
      <p className="setting-tip">
        {settingTip( entry )}
        {' '}
        <button type="button" className="link" onClick={( event ) => { onHelp( entry.path, entry.help, event.currentTarget ); }}>{t( 'settings.learn_more' )}</button>
      </p>
      <p className="setting-guidance" id={guidanceId}>
        {validValues( entry, path )} {startingValue( entry, held?.default, path )}
      </p>
      {unavailable && <p className="setting-note">{t( 'settings.no_instances' )}</p>}
      {unmetParents.map( ( requirement ) => (
        <p key={requirement.path} className="setting-note">{requirementText( requirement, parentLabel( requirement.path ) )}</p>
      ) )}
      {fixedPath === undefined && row.pattern && choices.length > 0 && (
        <label className="setting-instance">
          {t( 'settings.instance' )}
          <select value={path} onChange={( event ) => { draft.choose( entry.path, event.target.value ); }}>
            {choices.map( ( choice ) => <option key={choice} value={choice}>{instanceLabel( entry.path, choice )}</option> )}
          </select>
        </label>
      )}
      {facts !== null && (
        <p id={statusId} className={`setting-note label-status ${facts.status.kind}`}>
          {labelStatusText( facts )}
          {facts.offBy !== null && <> {t( 'settings.label.off', { parent: facts.offBy } )}</>}
          {!facts.hasVisualRole && <> {t( 'settings.label.no_direct_censor', { label: labelName( facts.label ) } )}</>}
          {!facts.hasVisualRole && facts.key === 'min_prob' && facts.status.kind === 'in_effect' && <> {t( 'settings.label.cutoff_evidence' )}</>}
        </p>
      )}
      {facts !== null && data.labels.get( facts.label )?.unavailable !== undefined && (
        <p className="setting-note label-status unavailable">{unavailableText( data.labels.get( facts.label )?.unavailable ?? { code: 'other', params: {} } )}</p>
      )}
      {pending === undefined && held?.problems?.map( ( problem, index ) => (
        <p key={index} className="cost-notice refused" role="alert">{problemText( problem )}</p>
      ) )}
      <div className="setting-value">
        {Editor !== null && !unavailable && (
          <Editor
            entry={entry}
            schema={data.schema}
            context={context}
            value={shown}
            path={path}
            inputId={inputId}
            descriptionId={facts === null ? guidanceId : [ guidanceId, statusId ].join( ' ' )}
            disabled={draft.locked || locked}
            invalid={draft.invalid.get( path )}
            onInvalid={input => { draft.incomplete( path, input ); }}
            onChange={value => { draft.edit( path, { set: value } ); }}
          />
        )}
      </div>
      {single && <CostNotice check={draft.check} disabled={busy} busy={outcome => { void draft.busy( outcome ); }} />}
      <div className="setting-actions">
        {single && (
          <button type="button" className="primary" disabled={!draft.canApply} onClick={() => { void draft.apply(); }}>
            {pending !== undefined && 'reset' in pending ? t( 'settings.reset_confirm' ) : t( 'settings.apply' )}
          </button>
        )}
        {( pending !== undefined || invalid ) && (
          <button type="button" disabled={draft.locked} onClick={() => { draft.cancel( path ); }}>{t( 'settings.cancel' )}</button>
        )}
        {pending === undefined && !invalid && draft.saved?.values.get( path )?.source === 'local' && (
          <button type="button" disabled={draft.locked} onClick={() => { draft.edit( path, { reset: true } ); }}>{t( 'settings.reset' )}</button>
        )}
      </div>
    </section>
  );
}
