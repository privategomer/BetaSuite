// All Settings: every setting in the registry, searchable, filtered by
// tab, by what a change costs, or to the ones changed from their default.
import { useDeferredValue, useId, useMemo, useState } from 'react';
import type { OpenHelp } from '../help/location';
import { DraftBar } from '../settings/DraftBar';
import { t } from '../i18n/format';
import { byScreen, COST_ORDER, filterRows, NO_FILTERS, SCREENS, searchText, type Cost, type Filters, type Row, type Screen } from './model';
import { revealSettingsFocus } from './revealFocus';
import { SettingRows } from './SettingsFold';
import { SettingLink, useSettingLink } from './settingLink';
import { costTag, screenName, settingLabel, settingTip } from './text';
import { useSettings } from './useSettings';

interface AllSettingsProps {
  readonly initialQuery?: string;
  readonly onHelp: OpenHelp;
}

export function AllSettings( { initialQuery = '', onHelp }: AllSettingsProps ) {
  const { data, draft } = useSettings();
  const [ filters, setFilters ] = useState<Filters>( { ...NO_FILTERS, query: initialQuery } );
  const query = useDeferredValue( filters.query );
  const searchId = useId();
  const link = useSettingLink( data );
  const linkedPath = link.destination?.row.entry.path;

  const texts = useMemo( () => {
    const map = new Map<Row, string>();
    if ( data !== null ) {
      for ( const row of data.rows ) {
        map.set( row, searchText( row, settingLabel( row.entry ), settingTip( row.entry ), data.schema ) );
      }
    }
    return map;
  }, [ data ] );

  const groups = useMemo( () => {
    if ( data === null ) {
      return new Map<Screen, Row[]>();
    }
    const found = filterRows( data.rows, { ...filters, query }, ( row ) => texts.get( row ) ?? '', draft.saved?.values ?? data.values );
    const linked = data.rows.find( row => row.entry.path === linkedPath );
    if ( linked !== undefined && !found.includes( linked ) ) { found.push( linked ); }
    return byScreen( found );
  }, [ data, filters, query, texts, draft, linkedPath ] );

  if ( data === null ) {
    return (
      <div className="all-settings">
        {draft.loadError === null && <p className="settings-wait" role="status">{t( 'settings.loading' )}</p>}
        <DraftBar draft={draft} />
      </div>
    );
  }

  const count = [ ...groups.values() ].reduce( ( sum, rows ) => sum + rows.length, 0 );
  const set = ( change: Partial<Filters> ) => {
    link.clear();
    setFilters( ( previous ) => ( { ...previous, ...change } ) );
  };

  return (
    <>
      <div className="all-settings-view" onFocusCapture={revealSettingsFocus}>
        <div className="settings-search">
          <p className="settings-intro">{t( 'settings.all_intro' )}</p>
          <div className="settings-filters" role="search">
            <label htmlFor={searchId} className="visually-hidden">{t( 'settings.search_label' )}</label>
            <input
              id={searchId}
              type="search"
              placeholder={t( 'settings.search_placeholder' )}
              value={filters.query}
              onChange={( event ) => { set( { query: event.target.value } ); }}
            />
            <label className="filter">
              <input type="checkbox" checked={filters.changedOnly} onChange={( event ) => { set( { changedOnly: event.target.checked } ); }} />
              {t( 'settings.filter.changed' )}
            </label>
            <label className="filter">
              {t( 'settings.filter.screen' )}
              <select
                value={filters.screen ?? ''}
                onChange={( event ) => { set( { screen: event.target.value === '' ? null : event.target.value as Screen } ); }}
              >
                <option value="">{t( 'settings.filter.any' )}</option>
                {SCREENS.map( ( screen ) => <option key={screen} value={screen}>{screenName( screen )}</option> )}
              </select>
            </label>
            <label className="filter">
              {t( 'settings.filter.cost' )}
              <select
                value={filters.cost ?? ''}
                onChange={( event ) => { set( { cost: event.target.value === '' ? null : event.target.value as Cost } ); }}
              >
                <option value="">{t( 'settings.filter.any' )}</option>
                {COST_ORDER.map( ( cost ) => <option key={cost} value={cost}>{costTag( cost )}</option> )}
              </select>
            </label>
            <span className="settings-count" role="status">{t( 'settings.count', { count } )}</span>
          </div>
        </div>
        <div className="all-settings">
          <SettingLink.Provider value={link}>
            {count === 0 && <p className="settings-empty">{t( 'settings.none_found' )}</p>}
            {[ ...groups.entries() ].filter( ( [ , rows ] ) => rows.length > 0 ).map( ( [ screen, rows ] ) => (
              <section key={screen} className="settings-group" aria-label={screenName( screen )}>
                <h2>{screenName( screen )}</h2>
                <SettingRows rows={rows} data={data} onHelp={onHelp} />
              </section>
            ) )}
          </SettingLink.Provider>
        </div>
      </div>
      <DraftBar draft={draft} />
    </>
  );
}
