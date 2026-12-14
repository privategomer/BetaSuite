import { hasMessage, msgKey, t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { typeName } from '../library/names';
import { isPlaceholder, segments, type FieldSchema, type SettingSchema } from './model';
import { noneMeaning } from './text';

type ValueSchema = FieldSchema | SettingSchema;

const NUMERIC_UNITS = {
  seconds: /(?:_seconds$|^interpolation_max_gap$|^paired_style_max_age$|^shot_cut_burst_(?:window|max_span)$|^time_safety$|^track_max_gap$)/u,
  fps: /video_censor_fps$/u,
  pixels: /^(?:native_size|person_picture_size|blur_approximation_min_kernel)$/u,
  frames: /^detection_(?:checkpoint|prefetch)_frames$/u,
  percent: /_pct$/u,
  mb: /^render_memory_reserve_mb$/u,
  mb_per_megapixel: /^render_worker_mb_per_megapixel$/u,
  cuts_per_minute: /^profile_min_cuts_per_min$/u,
  multiplier: /^(?:match_distance_multiplier|paired_style_max_distance|aspect_ratio|render_motion_collapse_max_growth|governor_detection_pace_max)$/u,
  box_fraction: /^(?:area_safety|style_area_safety|style_bar_thickness|style_sticker_scale)$/u,
} as const;

function family( field: ValueSchema ): string {
  return field.label.replace( /^setting\.|\.label$/gu, '' );
}

export function numericLimits( field: ValueSchema ): string {
  const { minimum, maximum, min_open, max_open } = field;
  return minimum === undefined
    ? ( maximum === undefined ? '' : t( 'settings.guidance.maximum', { maximum, open: max_open ? 'open' : 'closed' } ) )
    : ( maximum === undefined ? t( 'settings.guidance.minimum', { minimum, open: min_open ? 'open' : 'closed' } )
      : t( 'settings.guidance.range', { minimum, maximum, ends: `${min_open ? 'open' : 'closed'}_${max_open ? 'open' : 'closed'}` } ) );
}

export function numericGuidance( field: ValueSchema ): string {
  const { minimum, maximum } = field;
  const kind = field.kind === 'int' ? ( 'odd' in field && field.odd === true ? 'odd' : 'whole' ) : 'decimal';
  const unit = Object.entries( NUMERIC_UNITS ).find( ( [ , pattern ] ) => pattern.test( family( field ) ) )?.[ 0 ]
    ?? ( minimum === 0 && maximum === 1 ? 'fraction' : 'none' );
  const limits = numericLimits( field );
  return t( 'settings.guidance.numeric', { kind, unit, limits } ).trim();
}

export function friendlyName( value: string ): string {
  const known = [ msgKey( 'look.kind.', value ), msgKey( 'settings.choice.', value ) ].find( hasMessage );
  return known === undefined ? value.replace( /_/gu, ' ' ) : t( known );
}

export function instanceLabel( pattern: string, concrete: string ): string {
  const values = segments( concrete );
  const labels = segments( pattern ).flatMap( ( part, index ) => {
    const value = values[ index ];
    if ( !isPlaceholder( part ) || value === undefined ) {
      return [];
    }
    switch ( part ) {
      case '<label>': return [ labelName( value ) ];
      case '<profile>':
      case '<folder>': {
        const name = typeName( value );
        return [ name !== value ? name : part === '<folder>' ? value : friendlyName( value ) ];
      }
      default: return [ friendlyName( value ) ];
    }
  } );
  return new Intl.ListFormat( document.documentElement.lang, { type: 'unit' } ).format( labels ) || concrete;
}

export function isVideoType( path: string ): boolean {
  return path === 'force_structure_profile' || path.startsWith( 'profile_by_source_dir.' ) || path.endsWith( '.profiles.default' );
}

export function startingValue( entry: SettingSchema, value: unknown, path: string ): string {
  if ( value === undefined ) {
    return t( 'settings.guidance.inherit' );
  }
  if ( value === null ) {
    return t( 'settings.guidance.start', { value: noneMeaning( entry ) ?? t( 'settings.editor.none' ) } );
  }
  if ( typeof value === 'boolean' || entry.path === 'gpu_enabled' ) {
    return t( 'settings.guidance.start_toggle', { on: value === true || value === 1 ? 'yes' : 'no' } );
  }
  if ( typeof value === 'number' ) {
    return t( 'settings.guidance.start_number', { value } );
  }
  if ( typeof value === 'string' ) {
    return t( 'settings.guidance.start', { value: isVideoType( path ) ? typeName( value ) : entry.kind === 'choice' ? friendlyName( value ) : value } );
  }
  if ( Array.isArray( value ) && value.length === 0 ) {
    return t( 'settings.guidance.start_empty' );
  }
  if ( Array.isArray( value ) && value.every( ( item ) => typeof item === 'string' || typeof item === 'number' ) ) {
    const number = new Intl.NumberFormat( document.documentElement.lang );
    const items = value.map( ( item: string | number ) => typeof item === 'number' ? number.format( item )
      : entry.kind === 'labels' ? labelName( item ) : item );
    return t( 'settings.guidance.start', { value: new Intl.ListFormat( document.documentElement.lang ).format( items ) } );
  }
  return t( 'settings.guidance.start_structured' );
}

export function validValues( field: ValueSchema, path = '' ): string {
  if ( isVideoType( path ) ) {
    return t( 'settings.guidance.video_type' );
  }
  if ( field.kind === 'sizes' ) {
    if ( path.includes( '.nudenet_v3.' ) ) {
      return t( 'settings.guidance.sizes_nudenet' );
    }
    if ( path.includes( '.retinanet_v2.' ) ) {
      return t( 'settings.guidance.sizes_retinanet' );
    }
    return t( 'settings.guidance.sizes_shared' );
  }
  if ( field.kind === 'int' || field.kind === 'number' ) {
    return numericGuidance( field );
  }
  const key = msgKey( 'settings.guidance.kind.', field.kind );
  return hasMessage( key ) ? t( key ) : '';
}

export function fieldStartingPoint( field: FieldSchema, styleType?: string ): string {
  const key = msgKey( 'settings.guidance.field.', family( field ) );
  if ( family( field ) === 'style_strength' ) {
    return t( 'settings.guidance.strength', { type: styleType ?? 'blur' } );
  }
  return hasMessage( key ) ? t( key ) : '';
}
