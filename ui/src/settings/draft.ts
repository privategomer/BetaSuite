// A page owns the edits, including values its current filter or fold hides.
// Only reviewed changes go to the combined dry run. Preferences have their
// own serialized writes, so applying a draft cannot also retry a preference.
import { applyAppIcon } from '../appIcon';
import type { BusyOutcome } from '../components/BusyChoices';
import { isEngineError } from '../engine/client';
import { onEvent } from '../engine/events';
import { canonical, heldResets, heldValues, ITEMS_PATH, reconcileCensors, suspendedLabels, without, type Held, type HeldChanges } from '../hide/model';
import { msgKey, t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { describeError, log } from '../log';
import { changeAfterJobs, restartWithChange } from '../resources/api';
import { refreshPending } from '../resources/store';
import { cancelPendingWork, setGuard, stay } from '../unsaved';
import { getSchema, getValues, resetValues, setValues, type Change, type LabelView, type Values } from './api';
import { buildRows, matches, unmet, valuesByPath, type Row, type Schema, type ValueRow } from './model';
import { failureLines } from './text';

export interface Loaded {
  readonly schema: Schema;
  readonly rows: readonly Row[];
  readonly values: ReadonlyMap<string, ValueRow>;
  readonly labels: ReadonlyMap<string, LabelView>;
}

export interface Editing extends Loaded {
  readonly draft: Draft;
}

export type Check =
  | { readonly state: 'idle' }
  | { readonly state: 'checking' }
  | { readonly state: 'ok'; readonly change: Change }
  | { readonly state: 'refused'; readonly lines: readonly string[]; readonly busy: boolean };

export function refusal( error: unknown, requeue = false ): Extract<Check, { state: 'refused' }> {
  if ( error instanceof RestartUnconfirmed ) {
    log.warn( error.message );
    return { state: 'refused', busy: false, lines: [ t( msgKey( 'settings.restart_', error.reason ) ) ] };
  }
  if ( isEngineError( error ) ) {
    if ( requeue && error.code === 'job.no_such_file' && typeof error.params[ 'index' ] === 'number' ) {
      return { state: 'refused', busy: false, lines: [ t( 'settings.requeue_missing', { position: error.params[ 'index' ] + 1 } ) ] };
    }
    return { state: 'refused', lines: failureLines( error ), busy: error.code === 'config.busy' };
  }
  log.error( `settings request failed: ${describeError( error )}` );
  return { state: 'refused', lines: [ t( 'settings.request_failed' ) ], busy: false };
}

function resolved( schema: Schema, result: Values ): Loaded {
  return {
    schema, rows: buildRows( schema ), values: valuesByPath( result.settings ),
    labels: new Map( result.labels?.map( ( view ) => [ view.label, view ] ) ),
  };
}

// While waiting for resolution, reflect direct edits immediately. Never
// synthesize a winning layer or infer label inheritance on the client.
function overlay( base: Loaded, edits: HeldChanges ): Loaded {
  const values = new Map( base.values );
  for ( const [ path, edit ] of Object.entries( edits ) ) {
    const row = values.get( path );
    if ( 'reset' in edit && row?.default === undefined ) {
      values.delete( path );
    } else {
      values.set( path, {
        path, layers: [], changed: false, source: 'default', ...row,
        value: 'set' in edit ? edit.set : row?.default,
      } );
    }
  }
  return { ...base, values };
}

async function request( edits: HeldChanges, dry: boolean ): Promise<Change> {
  const values = heldValues( edits );
  const resets = heldResets( edits );
  const result = await ( Object.keys( values ).length === 0 ? resetValues( resets, dry, dry ) : setValues( values, dry, resets, dry ) );
  if ( result.dry_run !== dry || ( dry && result.written ) ) { throw new Error( 'Unexpected settings write response' ); }
  return result;
}

function reflected( edits: HeldChanges, values: ReadonlyMap<string, ValueRow> ) {
  return Object.entries( edits ).every( ( [ path, edit ] ) => {
    const row = values.get( path );
    return 'reset' in edit ? row?.source !== 'local' : row !== undefined && canonical( row.value ) === canonical( edit.set );
  } );
}

const CHECK_DELAY_MS = 300;
// Allow the engine's 600-second safe-point wait plus time for IPC and readback.
const RESTART_WAIT_MS = 660_000;
type Failure = ReturnType<typeof refusal>;

class RestartUnconfirmed extends Error {
  constructor(
    readonly reason: 'unconfirmed' | 'disconnected' | 'already_saved',
    detail: Error,
  ) { super( detail.message, { cause: detail } ); }
}

interface RestartAttempt {
  readonly id: string | undefined;
  readonly edits: HeldChanges;
  readonly path: string | undefined;
  readonly finish: ( error: unknown ) => void;
  readonly interrupt: ( error: RestartUnconfirmed ) => void;
}

export class Draft {
  saved: Loaded | null = null;
  effective: Loaded | null = null;
  reviewed: HeldChanges = {};
  automatic: HeldChanges = {};
  readonly invalid = new Map<string, unknown>();
  readonly instances = new Map<string, string>();
  readonly failed = new Map<string, Failure>();
  readonly savedPaths = new Set<string>();
  check: Check = { state: 'idle' };
  writing = false;
  loading = true;
  loadError: Failure | null = null;
  private restartAttempt?: RestartAttempt;
  private canTagRestart = false;
  private requireRestartId = false;
  private readonly uncertainEdits = new Set<string>();
  private interruptedCheck?: Failure;
  private refreshing = false;
  private sending: string | null = null;
  private connection = 0;
  private read = 0;
  private revision = 0;
  private timer?: number;
  private version = 0;
  private readonly listeners = new Set<() => void>();
  constructor( private readonly firstRun: boolean ) {}

  subscribe = ( listener: () => void ) => {
    this.listeners.add( listener );
    return () => { this.listeners.delete( listener ); };
  };
  snapshot = () => this.version;

  reviewedKeys() { return [ ...Object.keys( this.reviewed ), ...this.invalid.keys() ]; }
  get count() { return Object.keys( this.reviewed ).length + this.invalid.size; }
  get suspended() {
    const labels = suspendedLabels( this.reviewed );
    if ( !labels.length ) { return undefined; }
    const parts = new Intl.ListFormat( document.documentElement.lang ).format( labels.map( labelName ) );
    return this.count ? t( 'hide.pending.mixed', { parts } ) : t( 'hide.pending.suspended', { parts } );
  }
  get saving() { return Object.keys( this.automatic ).some( path => !this.failed.has( path ) ); }
  get locked() { return this.writing || this.loading || this.loadError !== null; }
  get canApply() { return !this.locked && !this.refreshing && !this.saving && this.failed.size === 0 && this.check.state === 'ok'; }

  private publish() {
    const count = Math.max( Number( this.writing ), this.count + Object.keys( this.automatic ).length );
    if ( !this.firstRun ) {
      const suspended = this.suspended;
      setGuard( count === 0 && suspended === undefined ? null : {
        count, suspended, check: this.loadError ?? this.failed.values().next().value ?? this.check,
        writing: this.writing || this.saving, canApply: this.canApply,
        discard: this.discard, apply: this.apply,
      } );
    }
    this.version++;
    this.listeners.forEach( ( notify ) => { notify(); } );
  }

  connect( ready: boolean, canTagRestart: boolean ) {
    this.loading = true;
    this.writing = false;
    this.canTagRestart = canTagRestart;
    if ( this.sending !== null ) {
      this.failed.set( this.sending, refusal( { code: 'ui.engine.not_ready', params: {} } ) );
      this.sending = null;
    }
    if ( ready ) { void this.reload(); } else { this.publish(); }
    const finish = ( data: Readonly<Record<string, unknown>>, error: unknown ) => {
      const attempt = this.restartAttempt;
      if ( data[ 'id' ] === null && attempt !== undefined && data[ 'restart_id' ] === attempt.id ) {
        attempt.finish( error );
      }
    };
    const stop = onEvent( 'config.applied', data => {
      if ( data[ 'id' ] === null ) { finish( data, null ); }
      else if ( ready && !this.writing && this.sending === null ) { void this.reload(); }
    } );
    const stopFailure = onEvent( 'config.pending_failed', data => {
      finish( data, data[ 'error' ] ?? new Error( 'Restart failed' ) );
    } );
    return () => {
      stop();
      stopFailure();
      const attempt = this.restartAttempt;
      if ( attempt !== undefined ) {
        const error = new RestartUnconfirmed( 'disconnected', new Error( 'Engine disconnected during settings restart' ) );
        const failure = refusal( error );
        this.uncertainEdits.add( canonical( attempt.edits ) );
        this.requireRestartId = true;
        if ( attempt.path === undefined ) {
          this.check = failure;
          this.interruptedCheck = failure;
        } else { this.failed.set( attempt.path, failure ); }
        attempt.interrupt( error );
        this.restartAttempt = undefined;
      }
      this.connection++;
      this.read++;
      this.revision++;
      window.clearTimeout( this.timer );
    };
  }

  reload = async () => {
    const read = ++this.read;
    this.refreshing = true;
    if ( this.count > 0 ) { this.check = { state: 'checking' }; }
    this.revision++;
    this.publish();
    try {
      const [ schema, values ] = await Promise.all( [ getSchema(), getValues( { labels: true } ) ] );
      if ( read !== this.read ) { return; }
      const initial = this.saved === null;
      this.saved = resolved( schema, values );
      this.loadError = null;
      applyAppIcon( path => this.saved?.values.get( path )?.value );
      if ( initial && this.firstRun ) {
        this.reviewed = { [ ITEMS_PATH ]: { set: schema.first_run_items ?? [] } };
      }
    } catch ( error ) {
      if ( read !== this.read ) { return; }
      this.loadError = refusal( error );
      // A reload failure cannot authorize a job or a navigation.
      stay();
    }
    this.refreshing = false;
    this.loading = false;
    if ( this.writing ) { return; }
    if ( this.interruptedCheck === undefined ) { this.evaluate(); }
    else {
      this.check = this.interruptedCheck;
      this.interruptedCheck = undefined;
      this.publish();
    }
    void this.sendNext();
  };

  data(): Editing | null {
    const base = this.effective ?? this.saved;
    if ( base === null ) { return null; }
    const current = this.effective === null ? overlay( base, this.reviewed ) : base;
    return { ...overlay( current, this.automatic ), draft: this };
  }

  choose( pattern: string, path: string ) {
    this.instances.set( pattern, path );
    this.publish();
  }

  edit( path: string, edit: Held ) {
    if ( this.locked || this.saved === null ) { return; }
    const row = this.saved.rows.find( item => matches( item.entry.path, path ) );
    const automatic = row?.entry.saving === 'automatic';
    const held = this.saved.values.get( path );
    const same = 'set' in edit && held !== undefined && canonical( held.value ) === canonical( edit.set );
    this.invalid.delete( path );
    if ( automatic ) {
      // Returning to the old value while its replacement is in flight
      // is another write, even if the old value still appears on disk.
      if ( this.sending === path && canonical( this.automatic[ path ] ) === canonical( edit ) ) { return; }
      this.automatic = same && this.sending !== path && !this.failed.has( path )
        ? without( this.automatic, path ) : { ...this.automatic, [ path ]: edit };
      this.failed.delete( path );
      this.savedPaths.delete( path );
      void this.sendNext();
      this.publish();
    } else {
      this.replace( same && !( this.firstRun && path === ITEMS_PATH )
        ? without( this.reviewed, path ) : { ...this.reviewed, [ path ]: edit } );
    }
  }

  replace( next: HeldChanges ) {
    if ( this.locked ) { return; }
    this.reviewed = this.saved === null ? next : reconcileCensors( this.saved, this.reviewed, next );
    this.evaluate();
  }

  incomplete( path: string, input: unknown ) {
    if ( this.locked ) { return; }
    this.invalid.set( path, input );
    this.replace( without( this.reviewed, path ) );
  }

  cancel( path: string ) {
    if ( this.writing || this.sending === path ) { return; }
    this.invalid.delete( path );
    this.failed.delete( path );
    this.automatic = without( this.automatic, path );
    this.replace( without( this.reviewed, path ) );
  }

  clearReviewed() {
    if ( this.locked ) { return; }
    this.invalid.clear();
    this.reviewed = {};
    this.evaluate();
  }

  discard = () => {
    if ( this.writing || this.saving ) { return; }
    this.invalid.clear();
    this.failed.clear();
    this.reviewed = {};
    this.automatic = {};
    this.evaluate();
  };

  retry = ( path: string ) => {
    if ( this.locked || !this.failed.delete( path ) ) { return; }
    void this.sendNext();
    this.publish();
  };

  private async sendNext() {
    if ( this.sending !== null || this.locked ) { return; }
    const next = Object.entries( this.automatic ).find( ( [ path ] ) => !this.failed.has( path ) );
    if ( next === undefined ) { return; }
    const [ path, edit ] = next;
    const connection = this.connection;
    this.sending = path;
    this.publish();
    try {
      log.info( `automatic settings: ${path}` );
      const edits = { [ path ]: edit };
      await this.checkUncertain( edits );
      if ( connection !== this.connection ) { return; }
      if ( canonical( this.automatic[ path ] ) === canonical( edit ) ) { await request( edits, true ); }
      if ( connection !== this.connection ) { return; }
      if ( canonical( this.automatic[ path ] ) !== canonical( edit ) ) {
        this.sending = null;
        void this.sendNext();
        return;
      }
      await request( edits, false );
      if ( connection !== this.connection ) { return; }
      this.uncertainEdits.delete( canonical( edits ) );
      await this.reload();
      if ( connection !== this.connection ) { return; }
      if ( canonical( this.automatic[ path ] ) === canonical( edit ) ) {
        if ( this.loadError !== null || this.saved === null || !reflected( { [ path ]: edit }, this.saved.values ) ) {
          throw new Error( 'Could not confirm the saved preference' );
        }
        this.automatic = without( this.automatic, path );
        this.savedPaths.add( path );
      }
    } catch ( error ) {
      if ( connection !== this.connection ) { return; }
      if ( canonical( this.automatic[ path ] ) === canonical( edit ) ) { this.failed.set( path, refusal( error ) ); }
    }
    this.sending = null;
    void this.sendNext();
    this.publish();
  }

  private inactive( data: Loaded, edits: HeldChanges ): Failure | null {
    const paths = Object.keys( heldValues( edits ) ).filter( path => {
      // Inherited Normal selections must move saved reverse fields together
      // even while reverse is off. Direct edits still require the parent.
      const change = edits[ path ];
      if ( change && 'set' in change && change.origin === 'censorTransfer' ) { return false; }
      const entry = data.rows.find( row => matches( row.entry.path, path ) )?.entry;
      return entry !== undefined && unmet( entry, other => data.values.get( other )?.value ).some( req => data.values.has( req.path ) );
    } );
    return paths.length === 0 ? null : { state: 'refused', busy: false,
      lines: paths.map( path => t( 'settings.inactive_edit', { path } ) ) };
  }

  evaluate = () => {
    const revision = ++this.revision;
    window.clearTimeout( this.timer );
    this.effective = null;
    const pending = this.reviewed;
    const base = this.saved;
    if ( this.invalid.size > 0 ) {
      this.check = { state: 'refused', busy: false,
        lines: [ ...this.invalid.keys() ].map( path => t( 'settings.incomplete', { path } ) ) };
    } else if ( base === null || this.count === 0 || this.firstRun ) {
      this.check = { state: 'idle' };
    } else {
      this.check = { state: 'checking' };
      this.timer = window.setTimeout( () => {
        if ( this.revision !== revision ) { return; }
        request( pending, true ).then( change => {
          if ( this.revision !== revision ) { return; }
          this.effective = change.draft === undefined ? overlay( base, pending ) : resolved( base.schema, change.draft );
          this.check = this.inactive( this.effective, pending ) ?? { state: 'ok', change };
          this.publish();
        } ).catch( ( error: unknown ) => {
          if ( this.revision !== revision ) { return; }
          // A busy engine can reject before checking the parents.
          this.check = this.inactive( overlay( base, pending ), pending ) ?? refusal( error );
          this.publish();
        } );
      }, CHECK_DELAY_MS );
    }
    this.publish();
  };

  apply = async (): Promise<boolean> => {
    if ( !this.canApply ) { return false; }
    return this.write( this.reviewed );
  };

  busy = async ( outcome: BusyOutcome, path?: string ) => {
    if ( this.locked || this.saving ) { return; }
    const failure = path === undefined ? this.check : this.failed.get( path );
    if ( failure?.state !== 'refused' || !failure.busy ) { return; }
    const edits = path === undefined ? this.reviewed : Object.fromEntries( Object.entries( this.automatic ).filter( ( [ key ] ) => key === path ) );
    if ( Object.keys( edits ).length === 0 ) { return; }
    if ( this.saved === null || this.refreshing || this.inactive( overlay( this.saved, edits ), edits ) !== null ) { return; }
    await this.write( edits, outcome, path );
  };

  // The restart reply acknowledges the command. The event reports the
  // eventual write. Subscribe before sending since either can arrive first.
  private async restart( edits: HeldChanges, mode: 'resume' | 'requeue', path?: string ): Promise<Values> {
    // The desktop may run on a custom WebKit scheme without randomUUID.
    const id = this.canTagRestart || this.requireRestartId
      ? Array.from( crypto.getRandomValues( new Uint32Array( 4 ) ), word => word.toString( 16 ).padStart( 8, '0' ) ).join( '' )
      : undefined;
    let terminal: { error: unknown } | undefined;
    let complete!: ( value: { error: unknown } ) => void;
    let interrupt!: ( error: RestartUnconfirmed ) => void;
    const completed = new Promise<{ error: unknown }>( resolve => { complete = resolve; } );
    const interrupted = new Promise<never>( ( _resolve, reject ) => { interrupt = reject; } );
    const attempt: RestartAttempt = {
      id, edits, path, interrupt,
      finish: error => {
        terminal ??= { error };
        complete( terminal );
      },
    };
    this.restartAttempt = attempt;
    const unconfirmed = ( reason: Error ) => new RestartUnconfirmed( 'unconfirmed', reason );
    const timeout = window.setTimeout( () => {
      attempt.interrupt( unconfirmed( new Error( 'Settings restart did not finish within the UI wait' ) ) );
    }, RESTART_WAIT_MS );
    const run = async () => {
      await this.checkUncertain( edits );
      if ( this.restartAttempt !== attempt ) { throw new Error( 'Settings restart ended before sending' ); }
      let reply;
      try {
        reply = await restartWithChange( { values: heldValues( edits ), resets: heldResets( edits ) }, mode, id );
      } catch ( error ) {
        if ( isEngineError( error ) && ![ 'ui.engine.request_timeout', 'ui.engine.exited', 'ui.engine.write_failed' ].includes( error.code ) ) {
          throw error;
        }
        throw unconfirmed( new Error( `Settings restart acknowledgement uncertain: ${describeError( error )}` ) );
      }
      if ( reply.mode !== mode || reply.restart_id !== id ) {
        throw unconfirmed( new Error( 'Settings restart acknowledgement did not match the request' ) );
      }
      if ( this.restartAttempt !== attempt ) { throw new Error( 'Settings restart ended before readback' ); }
      // Older untagged sessions can confirm an immediate write by readback.
      if ( id === undefined && this.saved !== null && !reflected( edits, this.saved.values ) ) {
        const values = await getValues( { labels: true } );
        if ( terminal === undefined && reflected( edits, valuesByPath( values.settings ) ) ) { return values; }
      }
      const { error } = await completed;
      if ( error !== null ) { throw Object.assign( new Error( 'Settings restart failed' ), error ); }
      if ( this.restartAttempt !== attempt ) { throw new Error( 'Settings restart ended before readback' ); }
      try {
        const values = await getValues( { labels: true } );
        if ( reflected( edits, valuesByPath( values.settings ) ) ) { return values; }
        throw new Error( 'Saved settings did not match the draft' );
      } catch ( error ) {
        throw unconfirmed( new Error( `Could not confirm the saved settings: ${describeError( error )}` ) );
      }
    };
    try {
      return await Promise.race( [ run(), interrupted ] );
    } catch ( error ) {
      if ( this.restartAttempt === attempt && error instanceof RestartUnconfirmed ) {
        this.uncertainEdits.add( canonical( edits ) );
        this.requireRestartId = true;
      }
      throw error;
    } finally {
      window.clearTimeout( timeout );
      if ( this.restartAttempt === attempt ) { this.restartAttempt = undefined; }
    }
  }

  private async checkUncertain( edits: HeldChanges ) {
    if ( !this.uncertainEdits.has( canonical( edits ) ) ) { return; }
    const values = await getValues();
    if ( reflected( edits, valuesByPath( values.settings ) ) ) {
      throw new RestartUnconfirmed( 'already_saved', new Error( 'Saved settings already match the unconfirmed restart' ) );
    }
  }

  private async write( edits: HeldChanges, outcome?: BusyOutcome, path?: string ) {
    const connection = this.connection;
    this.writing = true;
    this.publish();
    try {
      log.info( `settings: ${outcome ?? 'apply'} ${Object.keys( edits ).join( ', ' )}` );
      const change = { values: heldValues( edits ), resets: heldResets( edits ) };
      let deferred = false;
      let restarted: Values | undefined;
      if ( outcome === undefined || outcome === 'after_jobs' ) {
        await this.checkUncertain( edits );
        if ( connection !== this.connection ) { return false; }
      }
      if ( outcome === undefined ) {
        await request( edits, false );
      } else {
        if ( outcome === 'after_jobs' ) { deferred = await changeAfterJobs( change ) === 'after_jobs'; }
        else { restarted = await this.restart( edits, outcome, path ); }
        if ( connection !== this.connection ) { return false; }
        // Scheduling a change does not mean a new job can already use it.
        if ( deferred ) { cancelPendingWork(); }
        refreshPending();
      }
      if ( connection !== this.connection ) { return false; }
      if ( restarted === undefined ) { await this.reload(); }
      else if ( this.saved !== null ) {
        this.saved = resolved( this.saved.schema, restarted );
        applyAppIcon( key => this.saved?.values.get( key )?.value );
      }
      if ( connection !== this.connection ) { return false; }
      if ( !deferred && ( this.loadError !== null || this.saved === null || !reflected( edits, this.saved.values ) ) ) {
        throw new Error( 'Could not confirm the saved settings' );
      }
      if ( !deferred ) { this.uncertainEdits.delete( canonical( edits ) ); }
      if ( path === undefined ) { this.reviewed = {}; }
      else {
        this.automatic = without( this.automatic, path );
        this.failed.delete( path );
      }
      this.writing = false;
      this.evaluate();
      return true;
    } catch ( error ) {
      if ( connection !== this.connection ) { return false; }
      this.writing = false;
      const failure = refusal( error, outcome === 'requeue' );
      if ( path === undefined ) { this.check = failure; }
      else { this.failed.set( path, failure ); }
      this.publish();
      return false;
    }
  }
}
