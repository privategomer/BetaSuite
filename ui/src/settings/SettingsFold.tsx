// Screen settings organized by topic, with the registry’s advanced rows in folds.
import { useContext, useId, useState } from 'react';
import type { OpenHelp } from '../help/location';
import { msgKey, t } from '../i18n/format';
import { nestByParent, type Row, type Screen } from './model';
import { SettingRow } from './SettingRow';
import { SettingLink } from './settingLink';
import type { Editing } from './draft';

interface SettingsFoldProps {
  readonly screen: Screen;
  readonly data: Editing;
  readonly onHelp: OpenHelp;
  // Paths the host screen shows itself.
  readonly omit?: readonly string[];
  // Every remaining setting behind "More options", simple or not.
  readonly folded?: boolean;
}

export function SettingRows( { rows, data, onHelp }: { rows: readonly Row[] } & Omit<SettingsFoldProps, 'screen'> ) {
  return (
    <>
      {nestByParent( rows ).map( ( { row, depth } ) => (
        <div key={row.entry.path} className="setting-nest" data-depth={Math.min( depth, 3 )}>
          <SettingRow row={row} data={data} onHelp={onHelp} />
        </div>
      ) )}
    </>
  );
}

function groupOf( { entry }: Row ): string {
  const { path, screen } = entry;
  switch ( screen ) {
    case 'run':
      if ( path.startsWith( 'preview_' ) ) { return 'preview'; }
      if ( path === 'force_structure_profile' ) { return 'video_types'; }
      return /^(encode_|ffmpeg_|enable_betasuite_watermark)/u.test( path ) ? 'encoding' : 'sampling';
    case 'library':
      return path.startsWith( 'profile_' ) ? 'video_types' : 'media';
    case 'resources':
      return /^(cache_dir|storage_)/u.test( path ) ? 'storage' : 'compute';
    case 'other':
      if ( /^(app_icon|tray_|check_updates_)/u.test( path ) ) { return 'appearance'; }
      if ( /^(log_|logging_|console_|debug_|stats_)/u.test( path ) ) { return 'logging'; }
      if ( path.includes( '.profiles.' ) || path === 'default_profile_enabled' ) { return 'video_types'; }
      if ( /^(detector_backend|global_min_prob|cross_size_dedup|default_(?:min_prob|.*area_fraction|.*aspect_ratio|geometry_action))/u.test( path ) ) { return 'detection'; }
      return 'tracking';
    default:
      return '';
  }
}

function SettingsGroup( { name, rows, data, onHelp, folded }: {
  readonly name: string;
  readonly rows: readonly Row[];
} & Omit<SettingsFoldProps, 'screen'> ) {
  const destination = useContext( SettingLink )?.destination;
  const panelId = useId();
  const simple = folded ? [] : rows.filter( ( row ) => row.entry.level === 'simple' );
  const advanced = folded ? rows : rows.filter( ( row ) => row.entry.level === 'advanced' );
  const linked = destination != null && advanced.some( row => row.entry.path === destination.row.entry.path );
  const [ fold, setFold ] = useState( { open: linked, destination } );
  const open = fold.open || ( linked && fold.destination !== destination );
  if ( fold.destination !== destination ) { setFold( { open, destination } ); }
  const title = name === '' ? null : t( msgKey( 'settings.group.', name ) );
  return (
    <section className="settings-fold" aria-labelledby={title === null ? undefined : `${panelId}-title`}>
      {title !== null && <h3 id={`${panelId}-title`}>{title}</h3>}
      <SettingRows rows={simple} data={data} onHelp={onHelp} />
      {advanced.length > 0 && (
        <>
          <button type="button" className="fold-toggle" aria-expanded={open} aria-controls={panelId} onClick={() => { setFold( { open: !open, destination } ); }}>
            {open ? t( 'settings.fold.advanced_open', { count: advanced.length } ) : t( 'settings.fold.advanced_closed', { count: advanced.length } )}
          </button>
          <div id={panelId} className="fold-panel" hidden={!open}>
            {open && <SettingRows rows={advanced} data={data} onHelp={onHelp} />}
          </div>
        </>
      )}
    </section>
  );
}

export function SettingsFold( { screen, data, onHelp, omit = [], folded = false }: SettingsFoldProps ) {
  const groups = new Map<string, Row[]>();
  for ( const row of data.rows ) {
    if ( row.entry.screen === screen && !omit.includes( row.entry.path ) ) {
      const name = folded ? '' : groupOf( row );
      const group = groups.get( name );
      if ( group === undefined ) {
        groups.set( name, [ row ] );
      } else {
        group.push( row );
      }
    }
  }
  return (
    <>
      {screen === 'other' && <p className="settings-intro">{t( 'settings.other_intro' )}</p>}
      {[ ...groups ].map( ( [ name, rows ] ) => (
        <SettingsGroup key={name} name={name} rows={rows} data={data} onHelp={onHelp} folded={folded} />
      ) )}
    </>
  );
}
