// Expand in place so edits and keyboard focus stay live. Only an open
// comparison asks for saved pixels, using the exact same art and seed.
import { useId, useState } from 'react';
import { errorText } from '../i18n/errors';
import { t } from '../i18n/format';
import type { PreviewRequest } from './api';
import { usePreviews, type Previews } from './usePreviews';

export function PreviewError( { previews }: { previews: Previews } ) {
  const error = previews.error;
  if ( error === null ) { return null; }
  return (
    <div className="hide-notice" role="status">
      {error === 'unknown' ? t( 'hide.preview.failed' ) : error.code === 'config.busy' ? t( 'hide.preview.busy' ) : errorText( error )}
      {' '}<button type="button" onClick={previews.retry}>{t( 'settings.retry' )}</button>
    </div>
  );
}

export interface Sample {
  readonly request: PreviewRequest;
  readonly savedRequest?: PreviewRequest;
  readonly proposed: Previews;
  readonly id: string;
  readonly baseline?: object;
  readonly refresh?: string;
}

function Picture( { previews, id, caption, alt }: {
  previews: Previews; id: string; caption: string; alt: string;
} ) {
  const drawn = previews.drawn.get( id );
  return (
    <figure aria-busy={previews.busy}>
      <figcaption>{caption}</figcaption>
      {drawn !== undefined ? <img src={drawn.url} alt={alt} />
        : previews.error !== null ? <PreviewError previews={previews} />
          : <span role="status">{previews.busy ? t( 'hide.preview.drawing' ) : t( 'hide.tile.no_art' )}</span>}
    </figure>
  );
}

export function Comparison( { sample, alt, compact = false }: { sample: Sample; alt: string; compact?: boolean } ) {
  const { request, id, proposed, baseline, savedRequest = request } = sample;
  const caption = ( title: string, input: PreviewRequest ) => compact
    ? t( 'hide.preview.mode', { title, mode: input.mode ?? 'normal' } ) : title;
  const [ expanded, setExpanded ] = useState( false );
  const panel = useId();
  const saved = usePreviews( new Map( [ [ id, savedRequest ] ] ), {}, expanded, [], baseline, sample.refresh );
  return (
    <div className="look-comparison">
      <button type="button" aria-expanded={expanded} aria-controls={panel} onClick={() => { setExpanded( !expanded ); }}>
        {expanded ? t( 'hide.preview.close' ) : t( 'hide.preview.compare' )}
      </button>
      {request.labels && <p className="hide-hint">{t( 'hide.preview.forced' )}</p>}
      {request.frame === 'on' && <p className="hide-hint">{t( 'hide.preview.forced_reverse' )}</p>}
      <div id={panel} className={expanded ? 'comparison-pair' : 'style-preview'} hidden={compact && !expanded}>
        {expanded && <Picture previews={saved} id={id} alt={alt} caption={caption( t( 'hide.preview.saved' ), savedRequest )} />}
        {( expanded || !compact ) && <Picture previews={proposed} id={id} alt={alt} caption={caption( t( 'hide.preview.proposed' ), request )} />}
      </div>
    </div>
  );
}
