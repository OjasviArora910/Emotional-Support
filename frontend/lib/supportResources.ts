// Crisis and emergency numbers shown by the app itself, never by the model.
// The user chooses the country; it is never inferred from location, language or IP.
// Checked on 2026-12-11 against search results from the official domains listed in `source`.
// Re-check them before each release, and add a country only with an official source.

export type SupportContact = { label: string; number: string; note?: string };
export type SupportRegion = { id: string; name: string; contacts: SupportContact[]; sources: string[] };

export const SUPPORT_REGIONS: SupportRegion[] = [
  {
    id: 'IN',
    name: 'India',
    contacts: [
      { label: 'Emergency services', number: '112' },
      { label: 'Tele-MANAS mental health helpline', number: '14416', note: 'Free, 24 hours' },
    ],
    sources: ['https://112.gov.in/', 'https://telemanas.mohfw.gov.in/'],
  },
  {
    id: 'US',
    name: 'United States',
    contacts: [
      { label: 'Emergency services', number: '911' },
      { label: 'Suicide & Crisis Lifeline (call or text)', number: '988', note: 'Free, 24 hours' },
    ],
    sources: ['https://www.samhsa.gov/mental-health/988', 'https://988lifeline.org/'],
  },
  {
    id: 'CA',
    name: 'Canada',
    contacts: [
      { label: 'Emergency services', number: '911' },
      { label: 'Suicide Crisis Helpline (call or text)', number: '988', note: 'Free, 24 hours' },
    ],
    sources: ['https://988.ca/', 'https://www.canada.ca/en/public-health/services/mental-health-services/mental-health-get-help.html'],
  },
  {
    id: 'GB',
    name: 'United Kingdom',
    contacts: [
      { label: 'Emergency services', number: '999' },
      { label: 'Samaritans', number: '116 123', note: 'Free, 24 hours' },
    ],
    sources: ['https://www.samaritans.org/how-we-can-help/contact-samaritan/', 'https://www.nhs.uk/every-mind-matters/urgent-support/'],
  },
  {
    id: 'AU',
    name: 'Australia',
    contacts: [
      { label: 'Emergency services', number: '000' },
      { label: 'Lifeline', number: '13 11 14', note: '24 hours' },
    ],
    sources: ['https://www.lifeline.org.au/131114', 'https://www.healthdirect.gov.au/mental-health-helplines'],
  },
];
