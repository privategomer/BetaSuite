// The settings that belong with running and with the library (registry
// screens "run" and "library"), folded under the queue as M9 left room
// for: each shows its cost before it applies, as everywhere else. While a
// job holds the queue the engine refuses changes (config.busy), and each
// row says so.
import type { OpenHelp } from '../help/location';
import { DraftBar } from '../settings/DraftBar';
import { t } from '../i18n/format';
import { SettingsFold } from '../settings/SettingsFold';
import { useSettings } from '../settings/useSettings';

export function LibraryOptions( { onHelp }: { onHelp: OpenHelp } ) {
  const { data, draft } = useSettings();
  if ( data === null ) {
    return <DraftBar draft={draft} />;
  }
  return (
    <>
      <section className="queue" aria-labelledby="run-options-title">
        <h3 id="run-options-title">{t( 'library.run_options' )}</h3>
        <SettingsFold screen="run" data={data} onHelp={onHelp} />
      </section>
      <section className="queue" aria-labelledby="library-options-title">
        <h3 id="library-options-title">{t( 'library.library_options' )}</h3>
        <SettingsFold screen="library" data={data} onHelp={onHelp} />
      </section>
      <DraftBar draft={draft} />
    </>
  );
}
