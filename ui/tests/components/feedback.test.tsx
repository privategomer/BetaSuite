import { act, useState } from 'react';
import { expect, test, vi } from 'vitest';
import type { Mark, Marks, Result } from '../../src/feedback/api';
import { button, click } from './editing-controls';
import { ipc, render } from './harness';

const path = '/fixture.mp4';
const keys = { detection: 'detect', censor: 'censor', encode: 'encode' };
const result: Result = { item: 'fixture', kind: 'video', keys, preview: false, offset: 0 };
const labels = [ 'exposed_breast', 'face_femme' ];
const busyError = { code: 'catalog.unavailable', params: { reason: 'busy' } };
const busyMessage = 'The library could not be opened (another program kept it busy). The engine log has details.';
const platformError = Object.assign( new Error( `Permission denied: ${path}` ), { code: 'EACCES' } );
const missedMark: Mark = {
  id: 1, time: 3, at_seconds: 3, verdict: 'missed', label: null, keys, preview: false, created_at: 0,
};

function deferred<T>() {
  let resolve!: ( value: T ) => void;
  let reject!: ( reason: unknown ) => void;
  const promise = new Promise<T>( ( yes, no ) => { resolve = yes; reject = no; } );
  return { promise, resolve, reject };
}

async function escapePicker() {
  await act( () => window.dispatchEvent( new KeyboardEvent( 'keydown', { key: 'Escape', cancelable: true } ) ) );
}

test( 'the picker captures the opening time, cancels with Escape, and seeks or removes the exact mark', async () => {
  let position = 1.375;
  const missed: Mark = {
    id: 4, time: position, at_seconds: position, verdict: 'missed', label: 'exposed_breast',
    keys, preview: false, created_at: 0,
  };
  const add = vi.fn( () => missed );
  const remove = vi.fn( () => ( {} ) );
  const pause = vi.fn();
  const seek = vi.fn();
  ipc( {
    'engine_request/feedback.list': () => ( { result, labels, records: [] } ),
    'engine_request/feedback.add': add,
    'engine_request/feedback.remove': remove,
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const host = await render( <FeedbackPanel path={path} now={() => position} pause={pause} seek={seek} /> );
  const tooMuch = button( host, 'Censored too much' );
  await click( tooMuch );
  expect( pause ).toHaveBeenCalledOnce();
  const picker = host.querySelector( 'fieldset' )!;
  expect( Array.from( picker.querySelectorAll( 'button' ), item => item.textContent ) )
    .toEqual( [ 'Exposed breasts', 'Female face', 'Not sure', 'Cancel' ] );
  expect( document.activeElement ).toBe( button( picker, 'Exposed breasts' ) );
  await escapePicker();
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( add ).not.toHaveBeenCalled();
  expect( document.activeElement ).toBe( tooMuch );

  const missedSomething = button( host, 'Missed something' );
  await click( missedSomething );
  position = 3.75;
  await click( button( host, 'Exposed breasts' ) );
  expect( add ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { path, time: 1.375, verdict: 'missed', label: 'exposed_breast' },
  } ) );
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( document.activeElement ).toBe( missedSomething );
  await click( button( host, '0:01: missed, Exposed breasts' ) );
  expect( seek ).toHaveBeenCalledExactlyOnceWith( 1.375 );
  tooMuch.focus();
  await click( host.querySelector<HTMLButtonElement>( '[aria-label="Remove the mark 0:01: missed, Exposed breasts"]' )! );
  expect( remove ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: 4 } } ) );
  expect( host.querySelector( 'ul' ) ).toBeNull();
  expect( document.activeElement ).toBe( tooMuch );
} );

test( 'Cancel restores the opener without saving, and mounting or switching results leaves focus alone', async () => {
  const add = vi.fn();
  const list = vi.fn( () => ( { result, labels, records: [] } ) );
  ipc( { 'engine_request/feedback.list': list, 'engine_request/feedback.add': add } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );

  function Results() {
    const [ file, setFile ] = useState( path );
    return (
      <>
        <button type="button" onClick={() => { setFile( '/other.mp4' ); }}>Next result</button>
        <FeedbackPanel key={file} path={file} now={() => 0} pause={vi.fn()} seek={vi.fn()} />
      </>
    );
  }

  const host = await render( <Results /> );
  expect( document.activeElement ).toBe( document.body );
  const opener = button( host, 'Missed something' );
  await click( opener );
  await click( button( host, 'Cancel' ) );
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( add ).not.toHaveBeenCalled();
  expect( document.activeElement ).toBe( opener );

  await click( opener );
  const next = button( host, 'Next result' );
  next.focus();
  await click( next );
  expect( list ).toHaveBeenCalledTimes( 2 );
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( document.activeElement ).toBe( next );
} );

test( 'the picker sorts display names independently of detector keys and gives Cancel its own row', async () => {
  const add = vi.fn();
  ipc( { 'engine_request/feedback.list': () => ( {
    result, labels: [ 'face_masc', 'exposed_armpits', 'exposed_feet', 'covered_breast' ], records: [],
  } ), 'engine_request/feedback.add': add } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const host = await render( <FeedbackPanel path={path} now={() => 0} pause={vi.fn()} seek={vi.fn()} /> );
  const opener = button( host, 'Missed something' );
  await click( opener );
  const choices = host.querySelector( '.feedback-labels' )!;
  const footer = host.querySelector( '.feedback-footer' )!;
  expect( Array.from( choices.querySelectorAll( 'button' ), control => control.textContent ) )
    .toEqual( [ 'Bare feet', 'Covered breasts', 'Exposed armpits', 'Male face', 'Not sure' ] );
  expect( document.activeElement ).toBe( button( choices, 'Bare feet' ) );
  expect( footer.previousElementSibling ).toBe( choices );
  await click( button( footer, 'Cancel' ) );
  expect( document.activeElement ).toBe( opener );
  expect( add ).not.toHaveBeenCalled();
} );

test( 'a failed save keeps the picker open and leaves focus alone', async () => {
  ipc( {
    'engine_request/feedback.list': () => ( { result, labels, records: [] } ),
    'engine_request/feedback.add': () => Promise.reject( new Error( 'Save failed' ) ),
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const host = await render( <FeedbackPanel path={path} now={() => 0} pause={vi.fn()} seek={vi.fn()} /> );
  const opener = button( host, 'Censored too much' );
  await click( opener );
  const choice = button( host, 'Not sure' );
  choice.focus();
  await click( choice );
  expect( host.querySelector( '[role="alert"]' ) ).not.toBeNull();
  expect( host.querySelector( 'fieldset' ) ).not.toBeNull();
  expect( document.activeElement ).toBe( choice );
  await click( button( host, 'Cancel' ) );
  expect( document.activeElement ).toBe( opener );
} );

test( 'Escape during a pending save restores focus once the opener is enabled', async () => {
  let finishSave!: ( mark: Mark ) => void;
  const pending = new Promise<Mark>( resolve => { finishSave = resolve; } );
  ipc( {
    'engine_request/feedback.list': () => ( { result, labels, records: [] } ),
    'engine_request/feedback.add': () => pending,
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const host = await render( <FeedbackPanel path={path} now={() => 0} pause={vi.fn()} seek={vi.fn()} /> );
  const opener = button( host, 'Missed something' );
  const focus = vi.spyOn( opener, 'focus' );
  await click( opener );
  await click( button( host, 'Not sure' ) );
  await escapePicker();
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( opener.disabled ).toBe( true );
  expect( focus ).not.toHaveBeenCalled();

  await act( () => { finishSave( {
    id: 1, time: 0, at_seconds: 0, verdict: 'missed', label: null, keys, preview: false, created_at: 0,
  } ); } );
  expect( opener.disabled ).toBe( false );
  expect( document.activeElement ).toBe( opener );
} );

test( 'originals offer no picker and photo marks never read, pause or seek a timeline', async () => {
  const photo = '/fixture.png';
  const photoKeys = { ...keys, encode: null };
  const list = vi.fn( ( { data } ) => ( {
    result: ( data as { path: string } ).path === photo ? { ...result, kind: 'photo', keys: photoKeys } : null,
    labels, records: [],
  } ) );
  const add = vi.fn( () => ( {
    id: 1, time: null, at_seconds: null, verdict: 'too_much', label: null,
    keys: photoKeys, preview: false, created_at: 0,
  } satisfies Mark ) );
  ipc( {
    'engine_request/feedback.list': list,
    'engine_request/feedback.add': add,
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const now = vi.fn(), pause = vi.fn(), seek = vi.fn();
  const panel = ( file: string ) => <FeedbackPanel key={file} path={file} now={now} pause={pause} seek={seek} />;
  const host = await render( <>{panel( path )}{panel( photo )}</> );
  expect( list ).toHaveBeenCalledTimes( 2 );
  expect( host.querySelectorAll( '[role="group"]' ) ).toHaveLength( 1 );
  const opener = button( host, 'Censored too much' );
  await click( opener );
  await click( button( host, 'Not sure' ) );
  expect( add ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { path: photo, time: null, verdict: 'too_much', label: null },
  } ) );
  expect( document.activeElement ).toBe( opener );
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( 'Marked.' );
  expect( host.querySelector( 'ul li span' )?.textContent ).toBe( 'Censored too much: Not sure' );
  expect( host.querySelectorAll( 'ul button' ) ).toHaveLength( 1 );
  expect( now ).not.toHaveBeenCalled();
  expect( pause ).not.toHaveBeenCalled();
  expect( seek ).not.toHaveBeenCalled();
} );

const failures = [
  { kind: 'coded', reason: busyError, list: busyMessage, add: busyMessage, remove: busyMessage },
  {
    kind: 'unknown', reason: platformError, list: 'Feedback could not be loaded. The app log has details.',
    add: 'The mark could not be saved.', remove: 'The mark could not be removed.',
  },
];

test.each( failures )( '$kind lookup failures show an alert without offering marks or interrupting playback', async ( failure ) => {
  const list = deferred<Marks>();
  ipc( { 'engine_request/feedback.list': () => list.promise, ui_log: vi.fn() } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const now = vi.fn(), pause = vi.fn(), seek = vi.fn();
  const host = await render( <>
    <button type="button">Playback control</button>
    <FeedbackPanel path={path} now={now} pause={pause} seek={seek} />
  </> );
  const playbackControl = button( host, 'Playback control' );
  playbackControl.focus();
  await act( () => { list.reject( failure.reason ); } );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( failure.list );
  expect( host.querySelectorAll( 'button' ) ).toHaveLength( 1 );
  expect( host.querySelector( 'ul' ) ).toBeNull();
  expect( document.activeElement ).toBe( playbackControl );
  expect( host.textContent ).not.toContain( path );
  expect( now ).not.toHaveBeenCalled();
  expect( pause ).not.toHaveBeenCalled();
  expect( seek ).not.toHaveBeenCalled();
} );

test.each( failures )( 'retrying after $kind add failure clears the alert and saves the original mark once', async ( failure ) => {
  const retry = deferred<Mark>();
  const add = vi.fn().mockRejectedValueOnce( failure.reason ).mockReturnValueOnce( retry.promise );
  const pause = vi.fn();
  const now = vi.fn( () => 3 );
  ipc( {
    'engine_request/feedback.list': () => ( { result, labels, records: [] } ),
    'engine_request/feedback.add': add,
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const host = await render( <FeedbackPanel path={path} now={now} pause={pause} seek={vi.fn()} /> );
  const opener = button( host, 'Missed something' );
  await click( opener );
  const choice = button( host, 'Not sure' );
  choice.focus();
  await click( choice );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( failure.add );
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( '' );
  expect( host.textContent ).not.toContain( path );
  expect( host.querySelector( 'ul' ) ).toBeNull();
  expect( choice.disabled ).toBe( false );
  expect( document.activeElement ).toBe( choice );

  now.mockReturnValue( 8 );
  await click( choice );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( '' );
  expect( choice.disabled ).toBe( true );
  await act( () => { retry.resolve( missedMark ); } );
  const request = expect.objectContaining( { data: { path, time: 3, verdict: 'missed', label: null } } );
  expect( add.mock.calls ).toEqual( [ [ request ], [ request ] ] );
  expect( pause ).toHaveBeenCalledOnce();
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( 'Marked at 0:03.' );
  expect( host.querySelectorAll( 'ul li' ) ).toHaveLength( 1 );
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( document.activeElement ).toBe( opener );
} );

test.each( failures )( 'retrying after $kind remove failure clears the alert and removes the same mark', async ( failure ) => {
  const retry = deferred<void>();
  const remove = vi.fn().mockRejectedValueOnce( failure.reason ).mockReturnValueOnce( retry.promise );
  const seek = vi.fn();
  ipc( {
    'engine_request/feedback.list': () => ( { result, labels, records: [] } ),
    'engine_request/feedback.add': () => missedMark,
    'engine_request/feedback.remove': remove,
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );
  const host = await render( <FeedbackPanel path={path} now={() => 3} pause={vi.fn()} seek={seek} /> );
  await click( button( host, 'Missed something' ) );
  await click( button( host, 'Not sure' ) );
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( 'Marked at 0:03.' );

  const removeButton = host.querySelector<HTMLButtonElement>( '[aria-label="Remove the mark 0:03: missed, Not sure"]' )!;
  await click( removeButton );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( failure.remove );
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( '' );
  expect( host.textContent ).not.toContain( path );
  expect( removeButton.disabled ).toBe( false );
  await click( button( host, '0:03: missed, Not sure' ) );
  expect( seek ).toHaveBeenCalledExactlyOnceWith( 3 );

  await click( removeButton );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( '' );
  expect( removeButton.disabled ).toBe( true );
  await act( () => { retry.resolve( undefined ); } );
  const request = expect.objectContaining( { data: { id: 1 } } );
  expect( remove.mock.calls ).toEqual( [ [ request ], [ request ] ] );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( '' );
  expect( host.querySelector( 'ul' ) ).toBeNull();
} );

test( 'a late lookup failure never appears on the next result', async () => {
  const oldList = deferred<Marks>();
  const newList = deferred<Marks>();
  ipc( {
    'engine_request/feedback.list': ( { data } ) => ( data as { path: string } ).path === path ? oldList.promise : newList.promise,
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );

  function Results() {
    const [ file, setFile ] = useState( path );
    return <>
      <button type="button" onClick={() => { setFile( '/other.mp4' ); }}>Next result</button>
      <FeedbackPanel path={file} now={() => 0} pause={vi.fn()} seek={vi.fn()} />
    </>;
  }

  const host = await render( <Results /> );
  await click( button( host, 'Next result' ) );
  await act( () => { oldList.reject( busyError ); } );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( host.querySelectorAll( 'button' ) ).toHaveLength( 1 );
  await act( () => { newList.resolve( { result, labels, records: [] } ); } );
  expect( button( host, 'Missed something' ).disabled ).toBe( false );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
} );

test.each( [ 'add', 'remove' ] )( 'a pending %s cannot change marks or focus on the next result', async ( action ) => {
  const add = deferred<Mark>();
  const remove = deferred<void>();
  ipc( {
    'engine_request/feedback.list': ( { data } ) => ( {
      result, labels, records: ( data as { path: string } ).path === path ? [ missedMark ] : [],
    } ),
    'engine_request/feedback.add': () => add.promise,
    'engine_request/feedback.remove': () => remove.promise,
    ui_log: vi.fn(),
  } );
  const { FeedbackPanel } = await import( '../../src/feedback/FeedbackPanel' );

  function Results() {
    const [ file, setFile ] = useState( path );
    return <>
      <button type="button" onClick={() => { setFile( '/other.mp4' ); }}>Next result</button>
      <FeedbackPanel path={file} now={() => 8} pause={vi.fn()} seek={vi.fn()} />
    </>;
  }

  const host = await render( <Results /> );
  if ( action === 'add' ) {
    await click( button( host, 'Missed something' ) );
    await click( button( host, 'Not sure' ) );
  } else {
    await click( host.querySelector<HTMLButtonElement>( '[aria-label="Remove the mark 0:03: missed, Not sure"]' )! );
  }
  const next = button( host, 'Next result' );
  next.focus();
  await click( next );
  await act( () => {
    if ( action === 'add' ) {
      add.resolve( { ...missedMark, id: 2, time: 8, at_seconds: 8 } );
    } else {
      remove.reject( busyError );
    }
  } );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( '' );
  expect( host.querySelector( 'ul' ) ).toBeNull();
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( button( host, 'Missed something' ).disabled ).toBe( false );
  expect( document.activeElement ).toBe( next );
} );
