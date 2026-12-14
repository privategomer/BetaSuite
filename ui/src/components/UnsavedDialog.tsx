// Asks what to do with unapplied changes before leaving their screen or
// closing the window: apply them, discard them, or stay. A modal dialog, so
// focus stays inside it; Escape stays.
import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n/format';
import { CostNotice, ReviewDetails } from '../settings/DraftBar';
import type { Guard } from '../unsaved';

interface UnsavedDialogProps {
  readonly guard: Guard;
  readonly intent: 'close' | 'leave' | 'work';
  readonly onStay: () => void;
}

export function UnsavedDialog( { guard, intent, onStay }: UnsavedDialogProps ) {
  const dialog = useRef<HTMLDialogElement>( null );
  const [ failed, setFailed ] = useState( false );

  useEffect( () => {
    const element = dialog.current;
    if ( element !== null && !element.open ) {
      element.showModal();
    }
    return () => { element?.close(); };
  }, [] );

  const apply = () => {
    guard.apply().then( ok => { setFailed( !ok ); }, () => { setFailed( true ); } );
  };
  const onlySuspended = guard.count === 0;
  const body = onlySuspended ? t( 'unsaved.restore' ) : intent === 'close' ? t( 'unsaved.body_close', { count: guard.count } )
    : intent === 'work' ? t( 'unsaved.body_work', { count: guard.count } ) : t( 'unsaved.body_leave', { count: guard.count } );

  return (
    <dialog
      ref={dialog}
      className="unsaved-dialog draft-dialog"
      aria-labelledby="unsaved-title"
      aria-describedby="unsaved-body"
      onCancel={( event ) => { event.preventDefault(); onStay(); }}
    >
      <h2 id="unsaved-title">{onlySuspended ? t( 'unsaved.suspended_title' ) : t( 'unsaved.title' )}</h2>
      <ReviewDetails warning={guard.suspended}>
        <p id="unsaved-body">{body} {guard.suspended}</p>
        {guard.writing && <p role="status">{t( 'settings.saving' )}</p>}
        <CostNotice check={guard.check} />
        {failed && <p className="unsaved-failed" role="alert">{t( 'unsaved.apply_failed' )}</p>}
      </ReviewDetails>
      <div className="unsaved-actions">
        {onlySuspended
          ? <button type="button" className="primary" onClick={onStay}>{t( 'unsaved.stay' )}</button>
          : <button type="button" className="primary" disabled={!guard.canApply} onClick={apply}>{t( 'unsaved.apply' )}</button>}
        <button type="button" disabled={guard.writing} onClick={guard.discard}>{t( 'unsaved.discard' )}</button>
        {!onlySuspended && <button type="button" onClick={onStay}>{t( 'unsaved.stay' )}</button>}
      </div>
    </dialog>
  );
}
