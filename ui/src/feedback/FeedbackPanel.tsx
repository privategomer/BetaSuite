// "Missed something" and "censored too much" under the player (spec
// section 4, feedback v1: capture only). Shown only when the engine says
// the file playing is a result. A press pauses the video, keeps the time
// it was pressed at, and asks what the mark is about: a label, or "not
// sure". The marks already made on this result are listed under it;
// choosing one seeks there, and each can be removed. Marks stay in the
// library catalog on this computer. The panel is keyed by path, so a new
// file starts it afresh. A photo has no timeline: its marks carry no time,
// and nothing pauses or seeks.
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { isEngineError } from '../engine/client';
import { errorText } from '../i18n/errors';
import { t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { describeError, log } from '../log';
import { clock } from '../components/clock';
import { addMark, listMarks, removeMark, type Mark, type Marks, type Verdict } from './api';

interface FeedbackPanelProps {
  // The file playing.
  readonly path: string;
  // The exact time in the video now.
  readonly now: () => number;
  readonly pause: () => void;
  readonly seek: ( seconds: number ) => void;
}

interface Asking {
  readonly verdict: Verdict;
  // Null for a photo.
  readonly time: number | null;
}

function engineFailure( reason: unknown ): string | undefined {
  // Platform errors can also carry a code, so check for protocol parameters first.
  return typeof reason === 'object' && reason !== null && 'params' in reason
    && typeof reason.params === 'object' && reason.params !== null && isEngineError( reason )
    ? errorText( reason ) : undefined;
}

function markText( mark: Mark ): string {
  const label = mark.label === null ? t( 'feedback.not_sure' ) : labelName( mark.label );
  return mark.time === null
    ? t( 'feedback.mark_still', { verdict: mark.verdict, label } )
    : t( 'feedback.mark', { time: clock( mark.time ), verdict: mark.verdict, label } );
}

// Marks in the order of their time in the result (a photo's, as made).
function byTime( a: Mark, b: Mark ): number {
  return ( a.time ?? 0 ) - ( b.time ?? 0 ) || a.id - b.id;
}

export function FeedbackPanel( props: FeedbackPanelProps ) {
  return <FeedbackForPath key={props.path} {...props} />;
}

function FeedbackForPath( { path, now, pause, seek }: FeedbackPanelProps ) {
  const [ marks, setMarks ] = useState<Marks | null>( null );
  const [ asking, setAsking ] = useState<Asking | null>( null );
  const [ busy, setBusy ] = useState( false );
  const [ error, setError ] = useState<string | null>( null );
  const [ saved, setSaved ] = useState<string | null>( null );
  const mounted = useRef( false );
  const firstChoice = useRef<HTMLButtonElement>( null );
  const opener = useRef<HTMLButtonElement | null>( null );

  useLayoutEffect( () => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, [] );

  useEffect( () => {
    let live = true;
    listMarks( path ).then( ( found ) => {
      if ( live ) {
        setMarks( found );
      }
    }, ( reason: unknown ) => {
      log.warn( `feedback.list failed: ${describeError( reason )}` );
      if ( live ) {
        setError( engineFailure( reason ) ?? t( 'feedback.list_error' ) );
      }
    } );
    return () => { live = false; };
  }, [ path ] );

  // While the picker is open: focus its first choice; Escape closes it.
  const isAsking = asking !== null;
  const actionsDisabled = isAsking || busy;
  useEffect( () => {
    if ( !isAsking ) {
      return;
    }
    firstChoice.current?.focus();
    const onKey = ( event: KeyboardEvent ) => {
      if ( event.key === 'Escape' ) {
        event.preventDefault();
        setAsking( null );
      }
    };
    window.addEventListener( 'keydown', onKey );
    return () => { window.removeEventListener( 'keydown', onKey ); };
  }, [ isAsking ] );

  useLayoutEffect( () => {
    // Wait for React to re-enable the opener, including after an in-flight save.
    if ( !actionsDisabled ) {
      const button = opener.current;
      opener.current = null;
      button?.focus();
    }
  }, [ actionsDisabled ] );

  const alert = error === null ? null : <p className="feedback-error" role="alert">{error}</p>;
  if ( marks === null ) {
    return alert;
  }
  if ( marks.result === null ) {
    return null;
  }

  const still = marks.result.kind === 'photo';
  const collator = new Intl.Collator( document.documentElement.lang || undefined );
  const labels = marks.labels.map( id => ( { id, name: labelName( id ) } ) )
    .sort( ( a, b ) => collator.compare( a.name, b.name ) );

  const ask = ( verdict: Verdict, button: HTMLButtonElement ) => {
    const time = still ? null : now();
    if ( !still ) {
      pause();
    }
    opener.current = button;
    setError( null );
    setSaved( null );
    setAsking( { verdict, time } );
  };

  const close = () => {
    setAsking( null );
  };

  const choose = ( label: string | null ) => {
    if ( asking === null ) {
      return;
    }
    setBusy( true );
    setError( null );
    addMark( path, asking.time, asking.verdict, label ).then( ( mark ) => {
      log.info( `feedback: ${mark.verdict} at ${mark.time === null ? 'a photo' : `${mark.time.toFixed( 3 )} s`} (${mark.label ?? 'no label'})` );
      if ( mounted.current ) {
        setMarks( { ...marks, records: [ ...marks.records, mark ].sort( byTime ) } );
        setSaved( mark.time === null ? t( 'feedback.saved_still' ) : t( 'feedback.saved', { time: clock( mark.time ) } ) );
        close();
      }
    }, ( reason: unknown ) => {
      log.warn( `feedback.add failed: ${describeError( reason )}` );
      if ( mounted.current ) {
        setError( engineFailure( reason ) ?? t( 'feedback.error' ) );
      }
    } ).finally( () => {
      if ( mounted.current ) {
        setBusy( false );
      }
    } );
  };

  const remove = ( mark: Mark ) => {
    setBusy( true );
    setError( null );
    setSaved( null );
    removeMark( mark.id ).then( () => {
      if ( mounted.current ) {
        setMarks( { ...marks, records: marks.records.filter( ( other ) => other.id !== mark.id ) } );
      }
    }, ( reason: unknown ) => {
      log.warn( `feedback.remove failed: ${describeError( reason )}` );
      if ( mounted.current ) {
        setError( engineFailure( reason ) ?? t( 'feedback.remove_error' ) );
      }
    } ).finally( () => {
      if ( mounted.current ) {
        setBusy( false );
      }
    } );
  };

  return (
    <div className="feedback" role="group" aria-label={t( 'feedback.group' )}>
      <div className="feedback-actions">
        <button type="button" disabled={actionsDisabled}
          onClick={( event ) => { ask( 'missed', event.currentTarget ); }}>{t( 'feedback.missed' )}</button>
        <button type="button" disabled={actionsDisabled}
          onClick={( event ) => { ask( 'too_much', event.currentTarget ); }}>{t( 'feedback.too_much' )}</button>
        <span className="feedback-note">{t( 'feedback.note' )}</span>
        <span className="feedback-saved" role="status">{saved}</span>
      </div>
      {alert}
      {asking !== null && (
        <fieldset className="feedback-ask">
          <legend>
            {asking.time === null
              ? t( 'feedback.ask_still', { verdict: asking.verdict } )
              : t( 'feedback.ask', { verdict: asking.verdict, time: clock( asking.time ) } )}
          </legend>
          <div className="feedback-labels">
            {labels.map( ( label, index ) => (
              <button key={label.id} type="button" disabled={busy} ref={index === 0 ? firstChoice : undefined}
                onClick={() => { choose( label.id ); }}>{label.name}</button>
            ) )}
            <button type="button" disabled={busy} ref={labels.length === 0 ? firstChoice : undefined}
              onClick={() => { choose( null ); }}>{t( 'feedback.not_sure' )}</button>
          </div>
          <div className="feedback-footer">
            <button type="button" className="feedback-cancel" disabled={busy} onClick={close}>{t( 'feedback.cancel' )}</button>
          </div>
        </fieldset>
      )}
      {marks.records.length > 0 && (
        <ul className="feedback-marks" aria-label={t( 'feedback.marks' )}>
          {marks.records.map( ( mark ) => (
            <li key={mark.id}>
              {mark.time === null
                ? <span className="feedback-mark">{markText( mark )}</span>
                : (
                  <button type="button" className="feedback-mark" onClick={() => { seek( mark.time ?? 0 ); }}
                    title={t( 'feedback.go_to', { time: clock( mark.time ) } )}>{markText( mark )}</button>
                )}
              <button type="button" className="feedback-remove" disabled={busy}
                aria-label={t( 'feedback.remove', { mark: markText( mark ) } )}
                onClick={() => { remove( mark ); }}>{t( 'feedback.remove_symbol' )}</button>
            </li>
          ) )}
        </ul>
      )}
    </div>
  );
}
