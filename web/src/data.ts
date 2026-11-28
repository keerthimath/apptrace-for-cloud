import type { AllData, AppData } from './types';

declare global {
  interface Window {
    // An offline copy carries its data in the page instead of fetching it (see src/offline_copy.py).
    __APPTRACE_DATA__?: { all?: AllData; app?: AppData };
  }
}

export type Kind = 'all' | 'app';

export class NotSignedIn extends Error {}

export async function loadData<K extends Kind>(kind: K): Promise<K extends 'all' ? AllData : AppData> {
  const embedded = window.__APPTRACE_DATA__?.[kind];
  if (embedded) return { ...embedded, viewer: { role: 'owner', exports: true } } as never;
  const r = await fetch(`/api/data/${kind}`, { credentials: 'same-origin' });
  if (r.status === 401) throw new NotSignedIn();
  if (!r.ok) throw new Error(r.status === 404 ? 'not-found' : `HTTP ${r.status}`);
  return r.json();
}

export const isOffline = () => Boolean(window.__APPTRACE_DATA__);
