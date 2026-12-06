import { convertFileSrc } from '@tauri-apps/api/core';
import { useEffect, useState } from 'react';
import { engineRequest, isEngineError } from '../engine/client';
import { useEngineStatus } from '../engine/status';
import { errorText } from '../i18n/errors';
import { t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { openVideo, pickFiles } from '../library/api';
import { describeError, log } from '../log';

interface Sticker {
  readonly hash: string;
  readonly name: string;
  readonly path: string;
  readonly labels: readonly string[];
}

interface Library {
  readonly stickers: readonly Sticker[];
  readonly labels: readonly string[];
}

interface Migration {
  readonly imported: number;
  readonly already: number;
  readonly folders: readonly { readonly path: string; readonly files: number }[];
  readonly failed: readonly { readonly path: string; readonly code: string }[];
  readonly config: readonly { readonly path: string; readonly label: string }[];
  readonly backup: string | null;
}

function requestError( error: unknown ): string {
  return isEngineError( error ) ? errorText( error ) : t( 'stickers.request_failed' );
}

async function list(): Promise<Library> {
  return await engineRequest( 'stickers.list' ) as Library;
}

function Thumbnail( { sticker }: { readonly sticker: Sticker } ) {
  const [ url, setUrl ] = useState<string | null>( null );
  const [ failed, setFailed ] = useState( false );

  useEffect( () => {
    let current = true;
    void openVideo( sticker.path ).then(
      ( image ) => { if ( current ) { setUrl( image.file_url ?? convertFileSrc( image.path ) ); } },
      () => { if ( current ) { setFailed( true ); } },
    );
    return () => { current = false; };
  }, [ sticker.path ] );

  return (
    <div className="sticker-thumbnail">
      {failed ? <span>{t( 'stickers.thumbnail_failed' )}</span>
        : url !== null && <img src={url} alt="" onError={() => { setFailed( true ); }} />}
    </div>
  );
}

function MigrationReport( { dryRun, report }: { readonly dryRun: boolean; readonly report: Migration } ) {
  const totals = { imported: report.imported, already: report.already, styles: report.config.length };
  return (
    <div>
      <p role="status">{dryRun ? t( 'stickers.migrate.plan', totals ) : t( 'stickers.migrate.done', totals )}</p>
      {report.folders.length > 0 && (
        <ul>
          {report.folders.map( ( folder ) => (
            <li key={folder.path}>{t( 'stickers.migrate.folder', { path: folder.path, count: folder.files } )}</li>
          ) )}
        </ul>
      )}
      {report.config.length > 0 && (
        <ul>
          {report.config.map( ( item ) => (
            <li key={item.path}>{t( 'stickers.migrate.style', { label: labelName( item.label ), path: item.path } )}</li>
          ) )}
        </ul>
      )}
      {report.failed.length > 0 && (
        <ul>
          {report.failed.map( ( failure ) => (
            <li key={failure.path}>
              {t( 'stickers.migrate.failure', {
                path: failure.path,
                reason: errorText( { code: failure.code, params: { name: failure.path.split( /[\\/]/u ).at( -1 ) ?? failure.path } } ),
              } )}
            </li>
          ) )}
        </ul>
      )}
      {report.backup !== null && <p>{t( 'stickers.migrate.backup', { path: report.backup } )}</p>}
    </div>
  );
}

export function StickersView() {
  const engine = useEngineStatus();
  const [ library, setLibrary ] = useState<Library | null>( null );
  const [ busy, setBusy ] = useState( false );
  const [ label, setLabel ] = useState( '' );
  const [ problems, setProblems ] = useState<readonly string[]>( [] );
  const [ files, setFiles ] = useState<readonly string[]>( [] );
  const [ moving, setMoving ] = useState( false );
  const [ removing, setRemoving ] = useState<Sticker | null>( null );
  const [ migration, setMigration ] = useState<{ dryRun: boolean; report: Migration } | null>( null );
  const blocked = busy || engine.state !== 'ready';

  useEffect( () => {
    if ( engine.state !== 'ready' ) { return; }
    let current = true;
    void list().then(
      ( result ) => { if ( current ) { setLibrary( result ); setProblems( [] ); } },
      ( error: unknown ) => { if ( current ) { setProblems( [ requestError( error ) ] ); } },
    );
    return () => { current = false; };
  }, [ engine.state ] );

  async function run( action: () => Promise<void> ) {
    setBusy( true );
    setProblems( [] );
    try {
      await action();
    } catch ( error: unknown ) {
      log.warn( `sticker operation failed: ${describeError( error )}` );
      setProblems( [ requestError( error ) ] );
    } finally {
      setBusy( false );
    }
  }

  function chooseFiles() {
    void run( async () => {
      setFiles( await pickFiles( t( 'stickers.import' ), t( 'stickers.file_filter' ), [ 'png', 'webp' ] ) );
      setMoving( false );
    } );
  }

  function importFiles( move: boolean ) {
    void run( async () => {
      const errors: string[] = [];
      for ( const path of files ) {
        try {
          await engineRequest( 'stickers.import', { path, move } );
        } catch ( error: unknown ) {
          errors.push( requestError( error ) );
        }
      }
      setFiles( [] );
      setMoving( false );
      setMigration( null );
      setLibrary( await list() );
      setProblems( errors );
    } );
  }

  function migrate( dryRun: boolean ) {
    void run( async () => {
      const report = await engineRequest( 'stickers.migrate', { dry_run: dryRun } ) as Migration;
      setMigration( { dryRun, report } );
      if ( !dryRun ) { setLibrary( await list() ); }
    } );
  }

  const stickers = library?.stickers.filter( ( sticker ) => label === '' || sticker.labels.includes( label ) );
  return (
    <section className="view stickers-view" aria-labelledby="stickers-title">
      <h2 className="stickers-title" id="stickers-title">{t( 'nav.stickers' )}</h2>
      <div className="stickers-toolbar">
        <button type="button" disabled={blocked} onClick={chooseFiles}>{t( 'stickers.import' )}</button>
        <label>
          {t( 'stickers.filter' )}
          <select value={label} onChange={( event ) => { setLabel( event.target.value ); }}>
            <option value="">{t( 'stickers.all_labels' )}</option>
            {library?.labels.map( ( id ) => <option key={id} value={id}>{labelName( id )}</option> )}
          </select>
        </label>
      </div>
      {files.length > 0 && (
        <div className="stickers-action">
          <p>{moving ? t( 'stickers.move_confirm', { count: files.length } ) : t( 'stickers.import_selected', { count: files.length } )}</p>
          {moving
            ? <button type="button" disabled={blocked} onClick={() => { importFiles( true ); }}>{t( 'stickers.move_confirm_button' )}</button>
            : <>
                <button type="button" disabled={blocked} onClick={() => { importFiles( false ); }}>{t( 'stickers.copy' )}</button>
                <button type="button" disabled={blocked} onClick={() => { setMoving( true ); }}>{t( 'stickers.move' )}</button>
              </>}
          <button type="button" disabled={busy} onClick={() => { setFiles( [] ); setMoving( false ); }}>{t( 'stickers.cancel' )}</button>
        </div>
      )}
      {removing !== null && (
        <div className="stickers-action">
          <p>{t( 'stickers.remove_confirm', { name: removing.name } )}</p>
          <button type="button" disabled={blocked} onClick={() => {
            void run( async () => {
              await engineRequest( 'stickers.remove', { hash: removing.hash } );
              setRemoving( null );
              setMigration( null );
              setLibrary( await list() );
            } );
          }}>{t( 'stickers.remove' )}</button>
          <button type="button" disabled={busy} onClick={() => { setRemoving( null ); }}>{t( 'stickers.cancel' )}</button>
        </div>
      )}
      {problems.length > 0 && <div role="alert">{problems.map( ( problem, index ) => <p key={index}>{problem}</p> )}</div>}
      {stickers?.length === 0 && <p>{label === '' ? t( 'stickers.empty' ) : t( 'stickers.no_match' )}</p>}
      <ul className="sticker-grid">
        {stickers?.map( ( sticker ) => (
          <li key={sticker.hash} className="sticker-card">
            <Thumbnail key={sticker.path} sticker={sticker} />
            <strong>{sticker.name}</strong>
            <details>
              <summary>{t( 'stickers.tags', { count: sticker.labels.length } )}</summary>
              <fieldset disabled={blocked} aria-label={t( 'stickers.tag_labels', { name: sticker.name } )}>
                {library?.labels.map( ( id ) => (
                  <label key={id}>
                    <input type="checkbox" checked={sticker.labels.includes( id )} onChange={( event ) => {
                      const checked = event.target.checked;
                      void run( async () => {
                        await engineRequest( checked ? 'stickers.tag' : 'stickers.untag', { hash: sticker.hash, label: id } );
                        setMigration( null );
                        setLibrary( await list() );
                      } );
                    }} />
                    {labelName( id )}
                  </label>
                ) )}
              </fieldset>
            </details>
            <button type="button" disabled={blocked || removing !== null} onClick={() => { setRemoving( sticker ); }}>
              {t( 'stickers.remove' )}
            </button>
          </li>
        ) )}
      </ul>
      <div className="stickers-action">
        <h3>{t( 'stickers.migrate.title' )}</h3>
        <button type="button" disabled={blocked} onClick={() => { migrate( true ); }}>{t( 'stickers.migrate.preview' )}</button>
        {migration !== null && (
          <>
            <MigrationReport dryRun={migration.dryRun} report={migration.report} />
            {migration.dryRun && migration.report.folders.some( ( folder ) => folder.files > 0 ) && (
              <button type="button" disabled={blocked} onClick={() => { migrate( false ); }}>{t( 'stickers.migrate.apply' )}</button>
            )}
          </>
        )}
      </div>
    </section>
  );
}
