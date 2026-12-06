// Shows one local photo, the still sibling of the player's video. On a
// result it can switch to the original and back: the original is the
// result's item's file where it is now (the engine names the item; the
// shell allows that one file, as for any file the player opens). Feedback
// sits under it as under a video, with no time (../feedback).
import { convertFileSrc } from '@tauri-apps/api/core';
import { useEffect, useState } from 'react';
import { FeedbackPanel } from '../feedback/FeedbackPanel';
import { listMarks } from '../feedback/api';
import { t } from '../i18n/format';
import { describeError, log } from '../log';
import { getItem, openVideo } from '../library/api';
import type { PlayableVideo } from '../shell';

function source( file: PlayableVideo ): string {
  return file.file_url ?? convertFileSrc( file.path );
}

// The original of a result: its item's first present file, allowed for viewing; null for any other file.
async function originalOf( path: string ): Promise<PlayableVideo | null> {
  const marks = await listMarks( path );
  if ( marks.result === null ) {
    return null;
  }
  const detail = await getItem( marks.result.item );
  const found = detail.locations.find( ( location ) => location.availability === 'present' );
  return found === undefined ? null : await openVideo( found.path );
}

interface PhotoViewerProps {
  readonly photo: PlayableVideo;
}

export function PhotoViewer( { photo }: PhotoViewerProps ) {
  const [ original, setOriginal ] = useState<PlayableVideo | null>( null );
  const [ showOriginal, setShowOriginal ] = useState( false );
  const [ failed, setFailed ] = useState( false );

  // The player keys this viewer by path, so a new photo starts with fresh state.
  useEffect( () => {
    let live = true;
    originalOf( photo.path ).then( ( found ) => {
      if ( live ) {
        setOriginal( found );
      }
    }, ( reason: unknown ) => {
      // No switch then: the result is still shown.
      log.warn( `finding the original of ${photo.name} failed: ${describeError( reason )}` );
    } );
    return () => { live = false; };
  }, [ photo ] );

  const shown = showOriginal && original !== null ? original : photo;
  useEffect( () => {
    log.info( `showing ${shown.name}` );
  }, [ shown ] );

  return (
    <>
      <div className="player-stage">
        {failed
          ? <p className="player-error" role="alert">{t( 'photo.error' )}</p>
          : (
            <div className="player-frame">
              <img
                key={shown.path}
                className="photo"
                src={source( shown )}
                alt={showOriginal ? t( 'photo.alt_original', { name: shown.name } ) : t( 'photo.alt', { name: shown.name } )}
                onLoad={() => { log.debug( `photo shown at ${Math.round( performance.now() ).toString()} ms` ); }}
                onError={() => {
                  log.warn( `cannot show ${shown.name}` );
                  setFailed( true );
                }}
              />
            </div>
          )}
      </div>
      {original !== null && (
        <div className="player-controls" role="group" aria-label={t( 'photo.controls' )}>
          <button type="button" aria-pressed={showOriginal} onClick={() => {
            setFailed( false );
            setShowOriginal( !showOriginal );
          }}>{showOriginal ? t( 'photo.show_result' ) : t( 'photo.show_original' )}</button>
        </div>
      )}
      <FeedbackPanel key={photo.path} path={photo.path} now={() => 0} pause={() => undefined} seek={() => undefined} />
    </>
  );
}
