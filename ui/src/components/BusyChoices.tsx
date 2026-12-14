// What to do with a settings change while jobs run, instead of losing it:
// keep it for when the jobs are done, pause the job to apply it and carry
// on, or cancel the jobs and start them again with it. Shown wherever a
// change meets config.busy (betautils_serve_changes in the engine).
import { useState } from 'react';
import { t } from '../i18n/format';

export type BusyOutcome = 'after_jobs' | 'resume' | 'requeue';

interface BusyChoicesProps {
  readonly working: boolean;
  readonly go: ( outcome: BusyOutcome ) => void;
}

export function BusyChoices( { working, go }: BusyChoicesProps ) {
  const [ confirmRequeue, setConfirmRequeue ] = useState( false );
  return (
    <div className="busy-choices" role="group" aria-label={t( 'busy.title' )}>
      <p className="busy-choices-title">{t( 'busy.title' )}</p>
      <div className="busy-choices-actions">
        <button type="button" className="primary" disabled={working} onClick={() => { go( 'after_jobs' ); }}>
          {t( 'busy.after_jobs' )}
        </button>
        <button type="button" disabled={working} onClick={() => { go( 'resume' ); }}>{t( 'busy.resume' )}</button>
        {!confirmRequeue && (
          <button type="button" disabled={working} onClick={() => { setConfirmRequeue( true ); }}>{t( 'busy.requeue' )}</button>
        )}
      </div>
      <p className="busy-choices-note">{t( 'busy.note' )}</p>
      {confirmRequeue && (
        <div className="busy-choices-confirm" role="alert">
          <p>{t( 'busy.requeue_warning' )}</p>
          <button type="button" className="danger" disabled={working} onClick={() => { go( 'requeue' ); }}>
            {t( 'busy.requeue_confirm' )}
          </button>
          <button type="button" disabled={working} onClick={() => { setConfirmRequeue( false ); }}>{t( 'busy.requeue_back' )}</button>
        </div>
      )}
    </div>
  );
}
