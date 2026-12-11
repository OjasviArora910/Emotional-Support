'use client';
import { useEffect, useState } from 'react';
import { SUPPORT_REGIONS } from '../../lib/supportResources';
import { useT } from '../../lib/i18n';

const STORAGE_KEY = 'buddy.supportRegion';

export function SupportResources() {
  const t = useT();
  const [regionId, setRegionId] = useState('');
  const region = SUPPORT_REGIONS.find((item) => item.id === regionId);

  useEffect(() => {
    try {
      setRegionId(window.localStorage.getItem(STORAGE_KEY) || '');
    } catch {
      // Storage can be blocked; the user can still choose a country each time.
    }
  }, []);

  function choose(id: string) {
    setRegionId(id);
    try {
      window.localStorage.setItem(STORAGE_KEY, id);
    } catch {
      // The choice then lasts only for this page.
    }
  }

  return (
    <section className="safety" aria-label={t('Support numbers')}>
      <strong>{t('If you can’t call emergency services yourself, ask someone nearby to call for you.')}</strong>
      <label className="supportRegion">
        {t('Your country')}
        <select value={regionId} onChange={(event) => choose(event.target.value)}>
          <option value="">{t('Choose your country')}</option>
          {SUPPORT_REGIONS.map((item) => <option key={item.id} value={item.id}>{t(item.name)}</option>)}
        </select>
      </label>
      {region ? (
        <ul>
          {region.contacts.map((contact) => (
            <li key={contact.number}>
              {t(contact.label)}: <a href={`tel:${contact.number.replace(/\s/g, '')}`}>{contact.number}</a>
              {contact.note ? ` (${t(contact.note)})` : ''}
            </li>
          ))}
        </ul>
      ) : (
        <p>{t('Choose a country to see its numbers. If yours is not listed, contact your local emergency services.')}</p>
      )}
    </section>
  );
}
