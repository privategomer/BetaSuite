// One continuation for the whole window. Clear it before running it, and
// never keep a callback around after Stay, even if a write is still pending.
import { invoke } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';
import { useSyncExternalStore } from 'react';
import { describeError, log } from './log';
import type { Check } from './settings/draft';

export interface Guard {
  readonly count: number;
  readonly suspended?: string;
  readonly writing: boolean;
  readonly canApply: boolean;
  readonly check: Check;
  readonly apply: () => Promise<boolean>;
  readonly discard: () => void;
}

type Intent = 'leave' | 'close' | 'work';
interface Prompt {
  readonly intent: Intent;
  readonly guard: Guard;
  readonly proceed: () => void;
}

let current: Guard | null = null;
let editVersion = 0;

// A download can outlive the page that approved the model and GPU choice.
// Even if those later edits are already saved, the old choice is stale.
export function settingsUnchanged() {
  const version = editVersion;
  return () => current === null && version === editVersion;
}
let prompt: Prompt | null = null;
const listeners = new Set<() => void>();

function publish( next: Prompt | null ) {
  prompt = next;
  listeners.forEach( notify => { notify(); } );
}

export function protect( intent: Intent, proceed: () => void ) {
  if ( prompt !== null ) { return; }
  if ( current === null ) { proceed(); }
  else { publish( { intent, proceed, guard: current } ); }
}

export function stay() { publish( null ); }

export function cancelPendingWork() {
  if ( prompt?.intent === 'work' ) { stay(); }
}

export function setGuard( guard: Guard | null ) {
  if ( guard !== null ) { editVersion++; }
  current = guard;
  if ( prompt === null ) { return; }
  if ( guard !== null ) {
    publish( { ...prompt, guard } );
  } else {
    const { proceed } = prompt;
    publish( null );
    proceed();
  }
}

export function getGuard(): Guard | null { return current; }

function subscribe( listener: () => void ): () => void {
  listeners.add( listener );
  return () => { listeners.delete( listener ); };
}

export function usePrompt() {
  return useSyncExternalStore( subscribe, () => prompt );
}

export function closeWindow(): Promise<void> {
  return invoke( 'close_window' );
}

export async function onCloseRequested( handler: () => void ): Promise<UnlistenFn> {
  const stop = await listen( 'close-requested', () => { handler(); } );
  // Hold native closes once the page can answer. Toggling this over IPC
  // on each keystroke races the title bar and tray on the first edit.
  await invoke( 'set_unsaved', { held: true } ).catch( ( error: unknown ) => {
    log.error( `set_unsaved failed: ${describeError( error )}` );
  } );
  return stop;
}
