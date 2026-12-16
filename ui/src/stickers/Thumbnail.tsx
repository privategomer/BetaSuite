import { convertFileSrc } from '@tauri-apps/api/core';
import { useEffect, useState } from 'react';
import { t } from '../i18n/format';
import { openVideo } from '../library/api';

export function Thumbnail( { path, alt }: { readonly path: string; readonly alt: string } ) {
  const [ url, setUrl ] = useState<string | null>( null );
  const [ failed, setFailed ] = useState( false );

  useEffect( () => {
    let current = true;
    void openVideo( path ).then(
      image => { if ( current ) { setUrl( image.file_url ?? convertFileSrc( image.path ) ); } },
      () => { if ( current ) { setFailed( true ); } },
    );
    return () => { current = false; };
  }, [ path ] );

  return (
    <div className="sticker-thumbnail">
      {failed ? <span>{t( 'stickers.thumbnail_failed' )}</span>
        : url !== null && <img src={url} alt={alt} onError={() => { setFailed( true ); }} />}
    </div>
  );
}
