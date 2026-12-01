// The shell's first-run commands and events, typed (src-tauri/src/firstrun.rs).
import { invoke } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';
import type { EngineError } from '../engine/client';

export type PackageSet = 'cpu' | 'gpu';
export type StepName = 'uv' | 'python' | 'venv' | 'packages';
export const STEPS: readonly StepName[] = [ 'uv', 'python', 'venv', 'packages' ];

export interface Finished {
  readonly model: string;
  readonly hide: 'chosen' | 'skipped' | 'kept';
  readonly cache_freed_bytes: number;
}

export interface SetupStatus {
  readonly first_run: boolean;
  readonly venv_ready: boolean;
  readonly running: boolean;
  readonly package_set: PackageSet | null;
  readonly finished: Finished | null;
  // A first run finished here before: this one redoes steps after an update
  // and keeps the user's settings.
  readonly completed_before: boolean;
  readonly error: EngineError | null;
  readonly log_folder: string | null;
}

export interface PackagePin {
  readonly requirements: string;
  readonly download_bytes: number;
  readonly disk_bytes: number;
}

export interface Probe {
  readonly gpu: { readonly name: string; readonly driver: string; readonly supported: boolean } | null;
  readonly recommended: PackageSet;
  readonly packages: Readonly<Record<PackageSet, PackagePin>> | null;
  readonly free_bytes: { readonly runtime: number | null; readonly cache: number | null };
  readonly platform: string;
  readonly platform_supported: boolean;
}

export type SetupProgress =
  | { readonly kind: 'step'; readonly step: StepName; readonly state: 'running' | 'skipped' | 'done' }
  | { readonly kind: 'bytes'; readonly step: StepName; readonly bytes: number; readonly total: number; readonly estimate: boolean };

export type SetupResult =
  | { readonly ok: true }
  | { readonly ok: false; readonly stopped: true }
  | { readonly ok: false; readonly error: EngineError };

export function setupStatus(): Promise<SetupStatus> {
  return invoke( 'setup_status' );
}

export function setupProbe(): Promise<Probe> {
  return invoke( 'setup_probe' );
}

// Starts the steps; they report through onSetupProgress and onSetupResult.
export function setupStart( set: PackageSet ): Promise<void> {
  return invoke( 'setup_start', { set } );
}

export function setupCancel(): Promise<void> {
  return invoke( 'setup_cancel' );
}

// Records the first run's model and what-to-hide answer and deletes the
// download cache. Resolves with the bytes freed.
export function setupFinish( model: string, hide: 'chosen' | 'skipped' | 'kept' ): Promise<number> {
  return invoke( 'setup_finish', { model, hide } );
}

export function onSetupProgress( handler: ( progress: SetupProgress ) => void ): Promise<UnlistenFn> {
  return listen<SetupProgress>( 'setup-progress', ( event ) => { handler( event.payload ); } );
}

export function onSetupResult( handler: ( result: SetupResult ) => void ): Promise<UnlistenFn> {
  return listen<SetupResult>( 'setup-result', ( event ) => { handler( event.payload ); } );
}
