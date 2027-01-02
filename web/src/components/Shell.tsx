import { useEffect, useRef, useState, type ReactNode } from 'react';
import { isOffline } from '../data';
import type { Access, Header, Viewer } from '../types';
import { ViewerAccess } from './ViewerAccess';

export type Page = 'all' | 'app' | 'map';

// A cairn: stacked stones marking a trail. The stack is the app's resources; the small top stone is the app.
export function Logo() {
  return (
    <svg className="logo" viewBox="0 0 64 64" width="26" height="26" aria-hidden="true">
      <rect width="64" height="64" rx="15" fill="var(--accent)" />
      <rect x="13" y="42" width="38" height="9" rx="4.5" fill="var(--on-accent)" />
      <rect x="18" y="31" width="28" height="9" rx="4.5" fill="var(--on-accent)" opacity=".8" />
      <rect x="23" y="20" width="18" height="9" rx="4.5" fill="var(--on-accent)" opacity=".6" />
      <circle cx="32" cy="13" r="3" fill="var(--on-accent)" />
    </svg>
  );
}

export function pageHref(page: Page) {
  return isOffline() ? `#${page}` : `/ui/${page}`;
}

type Theme = 'light' | 'dark' | 'system';
const THEME_LABEL: Record<Theme, string> = { light: 'Light', dark: 'Dark', system: 'Follow the system' };

function readTheme(): Theme {
  try {
    const t = localStorage.getItem('ara-theme');
    return t === 'light' || t === 'dark' ? t : 'system';
  } catch { return 'system'; }
}

function applyTheme(t: Theme) {
  const root = document.documentElement;
  if (t === 'system') delete root.dataset.theme; else root.dataset.theme = t;
  try { if (t === 'system') localStorage.removeItem('ara-theme'); else localStorage.setItem('ara-theme', t); } catch { /* ignore */ }
}

// One open menu at a time, closed by a click outside or Escape.
function useMenu(): [boolean, (open: boolean) => void, React.RefObject<HTMLDivElement>] {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const click = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('click', click);
    document.addEventListener('keydown', key);
    return () => { document.removeEventListener('click', click); document.removeEventListener('keydown', key); };
  }, [open]);
  return [open, setOpen, ref];
}

function ThemeMenu() {
  const [theme, setTheme] = useState<Theme>(readTheme);
  const [open, setOpen, ref] = useMenu();
  const [systemDark, setSystemDark] = useState(() => matchMedia('(prefers-color-scheme: dark)').matches);
  useEffect(() => {
    const m = matchMedia('(prefers-color-scheme: dark)');
    const on = () => setSystemDark(m.matches);
    m.addEventListener('change', on);
    return () => m.removeEventListener('change', on);
  }, []);
  const choose = (t: Theme) => { applyTheme(t); setTheme(t); setOpen(false); };
  return (
    <div className="theme-menu" ref={ref}>
      <button className="theme-btn" type="button" aria-label="Theme" aria-haspopup="menu" aria-expanded={open}
              title={`Theme: ${THEME_LABEL[theme]}`} onClick={() => setOpen(!open)}>
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2.5v2.5M12 19v2.5M4.6 4.6l1.8 1.8M17.6 17.6l1.8 1.8M2.5 12H5M19 12h2.5M4.6 19.4l1.8-1.8M17.6 6.4l1.8-1.8" />
        </svg>
      </button>
      <div className="menu-pop theme-pop" role="menu" hidden={!open}>
        {(['light', 'dark', 'system'] as Theme[]).map(t => (
          <button key={t} type="button" role="menuitemradio" aria-checked={theme === t} onClick={() => choose(t)}>
            {t === 'system'
              ? <span>Follow the system <small style={{ color: 'var(--muted)', fontWeight: 400 }}>· {systemDark ? 'dark' : 'light'} now</small></span>
              : THEME_LABEL[t]}
          </button>
        ))}
      </div>
    </div>
  );
}

const OFFLINE_WARNING = 'The offline copy is one HTML file with this subscription\'s whole inventory (every resource, its '
  + 'settings, findings and tags). It opens without signing in. Download it only to share with people who may see all of it.';

interface Me { initials?: string; name?: string; email?: string; role?: string }

function ProfileMenu({ exports }: { exports: boolean }) {
  const [me, setMe] = useState<Me | null>(null);
  const [viewers, setViewers] = useState(false);
  const [open, setOpen, ref] = useMenu();
  useEffect(() => {
    if (isOffline()) return;
    fetch('/api/me', { credentials: 'same-origin' }).then(r => (r.ok ? r.json() : null)).then(setMe).catch(() => {});
  }, []);
  if (!me) return null;
  return (
    <div className="profile-menu" ref={ref}>
      <button className="avatar" type="button" aria-label="Account" aria-haspopup="menu" aria-expanded={open}
              title={me.name || me.email || 'Account'} onClick={() => setOpen(!open)}>{me.initials || '?'}</button>
      <div className="menu-pop profile-pop" role="menu" hidden={!open}>
        <div className="who"><b>{me.name || 'Signed in'}</b><span>{(me.role === 'owner' ? 'Owner · ' : '') + (me.email || '')}</span></div>
        <a role="menuitem" href="/readme">How AppTrace works</a>
        {me.role === 'owner' && <a role="menuitem" href="/">Settings</a>}
        {me.role === 'owner' && (
          <button type="button" role="menuitem" onClick={() => { setOpen(false); setViewers(true); }}>Share reports…</button>
        )}
        {me.role === 'person' && <a role="menuitem" href="/share">Share reports…</a>}
        {(me.role === 'owner' || (me.role === 'person' && exports)) && (
          <a role="menuitem" href="/api/offline-copy" onClick={e => { if (!confirm(OFFLINE_WARNING)) e.preventDefault(); }}>
            Download offline copy…
          </a>
        )}
        <a role="menuitem" href="/logout" className="signout">Sign out</a>
      </div>
      {viewers && <ViewerAccess onClose={() => setViewers(false)} />}
    </div>
  );
}

interface Audits { current: string | null; audits: { subscription: string; when: string; id?: string; at?: number }[] }

// Several audited subscriptions, or in hosted mode several reports: switch between them (the server remembers the choice in a cookie).
function SubscriptionPicker({ fallback }: { fallback: string }) {
  const [audits, setAudits] = useState<Audits | null>(null);
  useEffect(() => {
    if (isOffline()) return;
    fetch('/api/audits', { credentials: 'same-origin' }).then(r => (r.ok ? r.json() : null)).then(setAudits).catch(() => {});
  }, []);
  if (!audits || audits.audits.length < 2) return <span>· {fallback}</span>;
  return (
    <select className="audit-pick" aria-label={audits.audits[0].id ? 'Report to view' : 'Subscription to view'} value={audits.current || ''}
            onChange={e => {
              const key = audits.audits[0].id ? 'report' : 'subscription';
              location.href = `/view?${key}=${encodeURIComponent(e.target.value)}&next=${encodeURIComponent(location.pathname)}`;
            }}>
      {audits.audits.map(a => (
        <option key={a.id || a.subscription} value={a.id || a.subscription}>
          {a.subscription} · {a.at ? new Date(a.at * 1000).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : a.when}
        </option>
      ))}
    </select>
  );
}

export function AccessNote({ access }: { access?: Access }) {
  if (!access) return null;
  const when = (iso: string) => new Date(iso).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  return (
    <div className="wrap" style={{ paddingBottom: 0 }}>
      <div className={`notice ${access.wholeSubscription ? 'info' : 'warn'}`}>
        Made with {access.by}'s Azure access on {when(access.made)}.
        {!isOffline() && <> Deleted by {when(access.expires)}.</>}
        {!access.wholeSubscription && <> It covers only what that account can read in this subscription, so resources may be
          missing, and so may roles granted on the whole subscription.</>}
        {!access.appSettings && <> App settings were not read.</>}
      </div>
    </div>
  );
}

interface ShellProps { header: Header; active: Page; hasApp: boolean; access?: Access; viewer?: Viewer; children: ReactNode }

export function Shell({ header, active, hasApp, access, viewer, children }: ShellProps) {
  const links: [Page | 'home' | 'audit', string, string][] = [];
  if (!isOffline()) links.push(['home', viewer?.hosted ? 'Reports' : 'Home', '/']);
  if (!isOffline() && viewer?.hosted) links.push(['audit', 'New audit', '/audit']);
  links.push(['all', 'Full inventory', pageHref('all')]);
  if (hasApp) {
    links.push(['app', 'Application inventory', pageHref('app')]);
    links.push(['map', 'Dependency map', pageHref('map')]);
  }
  return (
    <>
      <nav className="topnav" aria-label="Dashboards">
        <div className="in">
          <a className="brand" href={pageHref('all')}><Logo /><b>AppTrace</b> <small>for Cloud</small></a>
          <SubscriptionPicker fallback={header.subscription} />
          <ThemeMenu />
          <ProfileMenu exports={Boolean(viewer?.exports)} />
        </div>
        <div className="in tabs">
          <div className="navlinks">
            {links.map(([key, label, href]) => (
              <a key={key} href={href} aria-current={key === active ? 'page' : undefined}>{label}</a>
            ))}
          </div>
        </div>
      </nav>
      {isOffline() && (
        <div className="wrap" style={{ paddingBottom: 0 }}><div className="notice warn">Offline copy: it holds the whole inventory of this subscription. Share it only with people who may see all of it.</div></div>
      )}
      <AccessNote access={access} />
      {children}
    </>
  );
}
