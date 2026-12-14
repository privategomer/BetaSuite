// Asks what to do with unapplied changes before leaving their screen or
// closing the window: apply them, discard them, or stay. A modal dialog, so
// focus stays inside it; Escape stays.
import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n/format';
import { CostNotice } from '../settings/DraftBar';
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
  const body = intent === 'close' ? t( 'unsaved.body_close', { count: guard.count } )
    : intent === 'work' ? t( 'unsaved.body_work', { count: guard.count } ) : t( 'unsaved.body_leave', { count: guard.count } );

  return (
    <dialog
      ref={dialog}
      className="unsaved-dialog"
      aria-labelledby="unsaved-title"
      aria-describedby="unsaved-body"
      onCancel={( event ) => { event.preventDefault(); onStay(); }}
    >
      <h2 id="unsaved-title">{t( 'unsaved.title' )}</h2>
      <p id="unsaved-body">{body}</p>
      {guard.writing && <p role="status">{t( 'settings.saving' )}</p>}
      <CostNotice check={guard.check} />
      {failed && <p className="unsaved-failed" role="alert">{t( 'unsaved.apply_failed' )}</p>}
      <div className="unsaved-actions">
        <button type="button" className="primary" disabled={!guard.canApply} onClick={apply}>{t( 'unsaved.apply' )}</button>
        <button type="button" disabled={guard.writing} onClick={guard.discard}>{t( 'unsaved.discard' )}</button>
        <button type="button" onClick={onStay}>{t( 'unsaved.stay' )}</button>
      </div>
    </dialog>
  );
}
