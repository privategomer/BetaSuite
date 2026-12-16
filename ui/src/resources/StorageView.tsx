// The Storage view: what the app's files use on disk, what clearing each
// kind costs, safe clean-up, free space, and where the cache folder is.
// Detections, shot cuts, benchmarks and unfinished renders ask first,
// since clearing them means redoing work; outputs, models, the catalog,
// logs and stats are listed only.
import { useCallback, useEffect, useState } from 'react';
import { isEngineError } from '../engine/client';
import { setupStatus } from '../firstrun/api';
import { useEngineStatus } from '../engine/status';
import { errorText } from '../i18n/errors';
import { msgKey, t } from '../i18n/format';
import { describeError, log } from '../log';
import { onSettingsWritten } from '../settings/api';
import { DraftBar } from '../settings/DraftBar';
import { useSettings } from '../settings/useSettings';
import { cleanStorage, storageUsage, type Category, type StorageUsage } from './api';
import { ClearHistory, type Cleared } from './ClearHistory';
import { categoryName, kindName, policyText, sizeText } from './text';

type Notice = { readonly tone: 'ok' | 'problem'; readonly text: string } | null;
const CLEANABLE = new Set( [ 'safe', 'costly', 'resume' ] );
const ASKS = new Set( [ 'costly', 'resume' ] );

interface RowProps {
  readonly category: Category;
  readonly busy: boolean;
  readonly onClean: ( category: Category ) => void;
  // A line under the policy: for setup downloads, that the first run deleted them.
  readonly note?: string | null;
}

function Row( { category, busy, onClean, note }: RowProps ) {
  const [ asking, setAsking ] = useState( false );
  const cleanable = CLEANABLE.has( category.policy ) && category.bytes > 0;
  return (
    <li className={`storage-row policy-${category.policy}`}>
      <div className="storage-head">
        <span className="storage-name">{categoryName( category )}</span>
        <span className="storage-size">{sizeText( category.bytes )}</span>
        <span className="model-note">{t( 'storage.files', { count: category.files } )}</span>
      </div>
      <p className="model-note">{policyText( category )}</p>
      {note !== undefined && note !== null && <p className="model-note">{note}</p>}
      {cleanable && !asking && (
        <button type="button" disabled={busy} onClick={() => { if ( ASKS.has( category.policy ) ) { setAsking( true ); } else { onClean( category ); } }}>
          {t( 'storage.clean' )}
        </button>
      )}
      {asking && (
        <div className="busy-choices-confirm" role="alert">
          <p>{t( 'storage.confirm', { name: categoryName( category ), size: sizeText( category.bytes ) } )}</p>
          <button type="button" className="danger" disabled={busy} onClick={() => { setAsking( false ); onClean( category ); }}>
            {t( 'storage.confirm_clean' )}
          </button>
          <button type="button" disabled={busy} onClick={() => { setAsking( false ); }}>{t( 'storage.confirm_back' )}</button>
        </div>
      )}
    </li>
  );
}

function CacheFolder( { usage, onChanged }: { usage: StorageUsage; onChanged: () => void } ) {
  const { draft } = useSettings();
  const [ saved, setSaved ] = useState( false );
  const [ raw, setRaw ] = useState( '' );
  const folder = draft.count === 0 ? '' : raw;
  useEffect( () => onSettingsWritten( paths => {
    if ( paths.includes( 'cache_dir' ) ) {
      setSaved( true );
      onChanged();
    }
  } ), [ onChanged ] );
  return (
    <section className="perf-section" aria-labelledby="storage-cache">
      <h3 id="storage-cache">{t( 'storage.cache.title' )}</h3>
      <p className="view-intro">{t( msgKey( 'storage.cache.source_', usage.cache_source ) )}</p>
      {usage.cache_source !== 'variable' && (
        <div className="storage-cache">
          <label>
            {t( 'storage.cache.label' )}
            <input type="text" value={folder} disabled={draft.locked} onChange={( event ) => {
              const path = event.target.value;
              setSaved( false );
              setRaw( path );
              if ( path === '' ) { draft.cancel( 'cache_dir' ); }
              else {
                if ( path.trim() === '' ) { draft.incomplete( 'cache_dir', path ); }
                else { draft.edit( 'cache_dir', { set: path.trim() } ); }
              }
            }} />
          </label>
          <button type="button" className="primary" disabled={!draft.canApply || folder.trim() === ''} onClick={() => { void draft.apply(); }}>
            {t( 'storage.cache.move' )}
          </button>
          {usage.cache_source === 'setting' && (
            <button type="button" disabled={draft.locked} onClick={() => { setSaved( false ); setRaw( '' ); draft.edit( 'cache_dir', { reset: true } ); }}>{t( 'storage.cache.default' )}</button>
          )}
        </div>
      )}
      <p className="model-note">{t( 'storage.cache.restart' )}</p>
      {saved && <p className="models-result ok" role="status">{t( 'storage.cache.saved' )}</p>}
      <DraftBar draft={draft} />
    </section>
  );
}

export function StorageView() {
  const engine = useEngineStatus();
  const [ usage, setUsage ] = useState<StorageUsage | null>( null );
  const [ working, setWorking ] = useState( false );
  const [ notice, setNotice ] = useState<Notice>( null );
  const [ clearing, setClearing ] = useState( false );
  // Bytes the first run's setup downloads held before it deleted them.
  const [ setupFreed, setSetupFreed ] = useState<number | null>( null );
  useEffect( () => {
    setupStatus().then(
      ( status ) => { setSetupFreed( status.finished?.cache_freed_bytes ?? null ); },
      ( error: unknown ) => { log.debug( `setup_status failed: ${describeError( error )}` ); },
    );
  }, [] );

  const refresh = useCallback( () => {
    storageUsage().then( setUsage, ( error: unknown ) => {
      log.error( `storage.usage failed: ${describeError( error )}` );
      setNotice( { tone: 'problem', text: isEngineError( error ) ? errorText( error ) : t( 'storage.request_failed' ) } );
    } );
  }, [] );
  useEffect( () => { if ( engine.state === 'ready' ) { refresh(); } }, [ engine.state, refresh ] );

  const clean = ( category: Category ) => {
    setWorking( true );
    setNotice( null );
    log.info( `storage: cleaning ${category.id}` );
    cleanStorage( [ category.id ], ASKS.has( category.policy ) ).then(
      ( answer ) => {
        const freed = answer.freed.reduce( ( sum, row ) => sum + row.bytes, 0 );
        setNotice( { tone: 'ok', text: answer.trashed ? t( 'storage.trashed', { size: sizeText( freed ) } )
          : t( 'storage.freed', { size: sizeText( freed ) } ) } );
      },
      ( error: unknown ) => {
        log.error( `storage.clean failed: ${describeError( error )}` );
        setNotice( { tone: 'problem', text: isEngineError( error ) ? errorText( error ) : t( 'storage.request_failed' ) } );
      },
    ).finally( () => { setWorking( false ); refresh(); } );
  };

  const historyClosed = ( cleared: Cleared | null ) => {
    setClearing( false );
    if ( cleared !== null ) {
      setNotice( { tone: 'ok', text: cleared.trashed ? t( 'history.done_trashed', { size: sizeText( cleared.bytes ) } )
        : t( 'history.done_deleted', { size: sizeText( cleared.bytes ) } ) } );
      refresh();
    }
  };

  if ( usage === null ) {
    return (
      <section className="view storage-view" aria-labelledby="storage-title">
        <h2 id="storage-title" className="models-title">{t( 'storage.title' )}</h2>
        <p className="settings-wait" role="status">{notice?.text ?? t( 'storage.loading' )}</p>
      </section>
    );
  }
  const volumes = new Map<number, { free: number; total: number; kinds: string[] }>();
  for ( const disk of usage.disks ) {
    const entry = volumes.get( disk.volume ) ?? { free: disk.free_bytes, total: disk.total_bytes, kinds: [] };
    entry.kinds.push( kindName( disk.kind ) );
    volumes.set( disk.volume, entry );
  }
  return (
    <section className="view storage-view" aria-labelledby="storage-title">
      <h2 id="storage-title" className="models-title">{t( 'storage.title' )}</h2>
      <p className="view-intro">{t( 'storage.intro' )}</p>
      {usage.busy && <p className="models-notice">{t( 'storage.busy' )}</p>}
      <p className="history-open">
        <button type="button" disabled={working || clearing} onClick={() => { setNotice( null ); setClearing( true ); }}>{t( 'history.open' )}</button>
        {' '}
        {t( 'history.open_tip' )}
      </p>
      {clearing && <ClearHistory onClose={historyClosed} />}
      {notice !== null && <p className={`models-result ${notice.tone}`} role={notice.tone === 'problem' ? 'alert' : 'status'}>{notice.text}</p>}
      <section className="perf-section" aria-labelledby="storage-disks">
        <h3 id="storage-disks">{t( 'storage.disks' )}</h3>
        <ul className="storage-disks">
          {[ ...volumes.entries() ].map( ( [ volume, disk ] ) => (
            <li key={volume}>
              <meter min={0} max={disk.total} value={disk.total - disk.free} aria-label={t( 'storage.disk_used' )} />
              {' '}
              {t( 'storage.disk', { free: sizeText( disk.free ), total: sizeText( disk.total ),
                kinds: new Intl.ListFormat( document.documentElement.lang || undefined ).format( disk.kinds ) } )}
            </li>
          ) )}
        </ul>
      </section>
      <ul className="storage-list">
        {usage.categories.map( ( category ) => (
          <Row key={category.id} category={category} busy={working} onClean={clean}
            note={category.id === 'download_cache' && setupFreed !== null
              ? t( 'storage.download_cache.deleted', { size: sizeText( setupFreed ) } ) : null} />
        ) )}
      </ul>
      <CacheFolder usage={usage} onChanged={refresh} />
    </section>
  );
}
