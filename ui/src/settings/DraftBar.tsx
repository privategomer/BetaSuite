import { t } from '../i18n/format';
import { BusyChoices, type BusyOutcome } from '../components/BusyChoices';
import type { Check, Draft } from './draft';
import { matches } from './model';
import { costLines, settingLabel } from './text';

interface CostNoticeProps {
  readonly check: Check;
  readonly busy?: ( outcome: BusyOutcome ) => void;
  readonly disabled?: boolean;
}

export function CostNotice( { check, busy, disabled = false }: CostNoticeProps ) {
  switch ( check.state ) {
    case 'idle':
      return null;
    case 'checking':
      return <p className="cost-notice checking" role="status">{t( 'settings.cost.checking' )}</p>;
    case 'ok':
      return (
        <div className="cost-notice" role="status">
          <span className="cost-notice-title">{t( 'settings.cost.title' )}</span>
          <ul>{costLines( check.change ).map( ( line ) => <li key={line}>{line}</li> )}</ul>
        </div>
      );
    case 'refused':
      return (
        <div className="cost-notice refused" role="alert">
          <span className="cost-notice-title">{check.busy ? t( 'settings.busy_title' ) : t( 'settings.refused_title' )}</span>
          <ul>{check.lines.map( ( line, i ) => <li key={i}>{line}</li> )}</ul>
          {check.busy && busy !== undefined && <BusyChoices working={disabled} go={busy} />}
        </div>
      );
  }
}

export function DraftBar( { draft, firstRun = false, describe = false }: { draft: Draft; firstRun?: boolean; describe?: boolean } ) {
  const disabled = draft.locked || draft.saving;
  const reviewed = !firstRun && draft.count > 0;
  const latest = [ ...draft.savedPaths ].at( -1 );
  if ( !reviewed && !draft.saving && draft.failed.size === 0 && latest === undefined && draft.loadError === null ) {
    return null;
  }
  return (
    <div className="hide-pending draft-bar" role="region" aria-label={t( 'hide.pending.region' )}>
      {draft.loadError !== null && <>
        <p role="alert">{draft.loadError.lines.join( ' ' )}</p>
        <button type="button" disabled={draft.loading} onClick={() => { void draft.reload(); }}>{t( 'settings.retry' )}</button>
      </>}
      {draft.saving ? <span role="status">{t( 'settings.saving' )}</span>
        : latest !== undefined && draft.failed.size === 0 && <span role="status">{t( 'settings.saved', { path: latest } )}</span>}
      {[ ...draft.failed ].map( ( [ path, error ] ) => (
        <div key={path}>
          <strong>{t( 'settings.save_failed', { path } )}</strong>
          <CostNotice check={error} disabled={disabled} busy={outcome => { void draft.busy( outcome, path ); }} />
          <button type="button" disabled={disabled} onClick={() => { draft.retry( path ); }}>{t( 'settings.retry' )}</button>
          <button type="button" disabled={disabled} onClick={() => { draft.cancel( path ); }}>{t( 'settings.cancel' )}</button>
        </div>
      ) )}
      {reviewed && <>
        <strong>{t( 'hide.pending.count', { count: draft.count } )}</strong>
        {describe && Object.entries( draft.reviewed ).map( ( [ path, edit ] ) => {
          const row = draft.saved?.rows.find( item => matches( item.entry.path, path ) );
          return <span key={path}>{row === undefined ? path : settingLabel( row.entry )} { 'set' in edit ? String( edit.set ) : t( 'settings.reset' ) }</span>;
        } )}
        <CostNotice check={draft.check} disabled={disabled} busy={outcome => { void draft.busy( outcome ); }} />
        {draft.check.state === 'refused' && <button type="button" disabled={disabled} onClick={draft.evaluate}>{t( 'settings.retry' )}</button>}
        <button type="button" className="primary" disabled={!draft.canApply} onClick={() => { void draft.apply(); }}>{t( 'hide.pending.apply' )}</button>
        <button type="button" disabled={disabled} onClick={() => { draft.clearReviewed(); }}>{t( 'hide.pending.discard' )}</button>
      </>}
    </div>
  );
}
