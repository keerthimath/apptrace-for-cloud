import type { Resource } from '../types';

export const ENV_COLOR: Record<string, string> = {
  Production: 'var(--env-prod)',
  Staging: 'var(--env-stage)',
  Development: 'var(--env-dev)',
  Test: 'var(--env-test)',
  Unclassified: 'var(--env-none)',
};
export const ENV_ORDER = Object.keys(ENV_COLOR);
export const SEV_ORDER: Record<string, number> = { bad: 0, warn: 1, info: 2 };
export const LINK_ORDER = ['Tagged for the app', 'Referenced in code', 'Used by the app', 'Deployed with the app',
  'Mentioned in app docs', 'Name match only', 'Outside this subscription'];
export const EVIDENCE_LABEL: Record<string, string> = {
  tag: 'Tag', code: 'Code', config: 'Config', identity: 'Identity', network: 'Network', deployment: 'Deployment',
  docs: 'Docs', name: 'Name', runtime: 'Runtime',
};

export const shortType = (t: string) => {
  const p = t.split('/');
  return p[p.length - 1].replace(/([a-z])([A-Z])/g, '$1 $2').replace(/^./, c => c.toUpperCase());
};
export const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? '' : 's'}`;
export const slug = (t: string) => String(t).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'all';
export const today = () => new Date().toISOString().slice(0, 10);

export const isChanged = (r: Resource) => Boolean(r.isNew || r.joinedApp || (r.newFindings || []).length);

export function stamp(iso: string | null | undefined) {
  if (!iso) return 'Unknown date';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const month = d.toLocaleString('en-GB', { month: 'short' });
  return `${d.getDate()} ${month} ${d.getFullYear()}, ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

export function benchFor(bench: Record<string, string>, text: string): string | null {
  for (const k in bench) if (text.startsWith(k)) return bench[k];
  return null;
}
