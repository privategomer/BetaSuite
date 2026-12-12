import { act } from 'react';
import { expect, test, vi } from 'vitest';
import type { Mark, Result } from '../../src/feedback/api';
import { button, click } from './editing-controls';
import { ipc, render } from './harness';

const path = '/fixture.mp4';
const keys = { detection: 'detect', censor: 'censor', encode: 'encode' };
const result: Result = { item: 'fixture', kind: 'video', keys, preview: false, offset: 0 };
const labels = [ 'exposed_breast', 'face_femme' ];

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
  await act( () => window.dispatchEvent( new KeyboardEvent( 'keydown', { key: 'Escape', cancelable: true } ) ) );
  expect( host.querySelector( 'fieldset' ) ).toBeNull();
  expect( add ).not.toHaveBeenCalled();

  await click( button( host, 'Missed something' ) );
  position = 3.75;
  await click( button( host, 'Exposed breasts' ) );
  expect( add ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { path, time: 1.375, verdict: 'missed', label: 'exposed_breast' },
  } ) );
  await click( button( host, '0:01: missed, Exposed breasts' ) );
  expect( seek ).toHaveBeenCalledExactlyOnceWith( 1.375 );
  await click( host.querySelector<HTMLButtonElement>( '[aria-label="Remove the mark 0:01: missed, Exposed breasts"]' )! );
  expect( remove ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: 4 } } ) );
  expect( host.querySelector( 'ul' ) ).toBeNull();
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
  await click( button( host, 'Censored too much' ) );
  await click( button( host, 'Not sure' ) );
  expect( add ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { path: photo, time: null, verdict: 'too_much', label: null },
  } ) );
  expect( host.querySelector( '[role="status"]' )?.textContent ).toBe( 'Marked.' );
  expect( host.querySelector( 'ul li span' )?.textContent ).toBe( 'Censored too much: Not sure' );
  expect( host.querySelectorAll( 'ul button' ) ).toHaveLength( 1 );
  expect( now ).not.toHaveBeenCalled();
  expect( pause ).not.toHaveBeenCalled();
  expect( seek ).not.toHaveBeenCalled();
} );
