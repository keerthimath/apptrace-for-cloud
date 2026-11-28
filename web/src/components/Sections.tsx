import { useState } from 'react';
import type { Changes, Docs, Repos, Selection } from '../types';
import { stamp } from '../util/format';
import { Text } from './Text';

const LIMIT = 50;

export function ChangesPanel({ changes }: { changes: Changes | null }) {
  const [openIndex, setOpenIndex] = useState<number | null>(null);
  if (!changes) return null;
  const any = changes.groups.some(g => g.items.length);
  const shown = openIndex === null ? null : changes.groups[openIndex];
  return (
    <section className="panelbox changes" style={{ padding: '14px 16px' }}>
      <h2 style={{ margin: '0 0 10px', fontSize: 11.5, fontWeight: 600, letterSpacing: '.06em', textTransform: 'uppercase', color: 'var(--muted)' }}>
        Since the last audit · {changes.previousTime ? stamp(changes.previousTime) : changes.previous}
      </h2>
      <div className="counts">
        {changes.groups.map((g, i) => g.items.length
          ? <button key={i} type="button" aria-expanded={openIndex === i} onClick={() => setOpenIndex(openIndex === i ? null : i)}><b>{g.items.length}</b><span>{g.label}</span></button>
          : <div key={i}><b>0</b><span>{g.label}</span></div>)}
      </div>
      {!any && <p className="empty">Nothing changed: same resources, same findings.</p>}
      {shown && (
        <div>
          <div className="lists">
            {shown.items.slice(0, LIMIT).map((t, i) => <div key={i}><span className={`k ${shown.kind}`}>&bull;</span><span title={t}>{t}</span></div>)}
          </div>
          {shown.items.length > LIMIT && <p className="empty" style={{ marginTop: 6 }}>and {shown.items.length - LIMIT} more; use the New since last audit filter.</p>}
        </div>
      )}
    </section>
  );
}

function SelBox({ title, values }: { title: string; values: string[] }) {
  return (
    <div className="sel-box">
      <div className="h">{title}<small>any of</small></div>
      <div className="v">{values.map(v => <code key={v}>{v}</code>)}</div>
    </div>
  );
}

export function SelectionPanel({ selection }: { selection: Selection | null }) {
  if (!selection) return null;
  const { chain, plus } = selection;
  return (
    <section className="panelbox" style={{ padding: '14px 16px' }}>
      <h2 className="insights-h">How resources are chosen</h2>
      <div className="sel-flow">
        {chain.length > 0 && (
          <div className="sel-part">
            <div className="sel-cap">{chain.length > 1 ? 'Tagged resources: must match every box' : 'Tagged resources'}</div>
            <div className="sel-row">
              {chain.map((b, i) => <span key={b.title} style={{ display: 'contents' }}>{i > 0 && <span className="sel-and">AND</span>}<SelBox {...b} /></span>)}
            </div>
          </div>
        )}
        {plus.length > 0 && (
          <div className="sel-part sel-plus">
            <div className="sel-cap">{chain.length ? 'Plus' : 'Resources'}</div>
            <div className="sel-row">{plus.map(b => <SelBox key={b.title} {...b} />)}</div>
          </div>
        )}
      </div>
      <p className="hint" style={{ margin: '8px 0 0', color: 'var(--faint)', fontSize: 12.5 }}>
        Plus everything their settings, identities, network, deployments and code point at.
      </p>
    </section>
  );
}

export function AccessGaps({ notices }: { notices: string[] }) {
  if (!notices.length) return null;
  return (
    <details className="gaps">
      <summary>{notices.length} access {notices.length === 1 ? 'gap limits' : 'gaps limit'} what this page can show</summary>
      {notices.map((n, i) => <div key={i} className="notice warn"><Text>{n}</Text></div>)}
    </details>
  );
}

function Added({ items }: { items?: { count: number; label: string }[] }) {
  return items && items.length
    ? <div className="docs-value">{items.map(x => <div key={x.label}><b>{x.count}</b><span>{x.label}</span></div>)}</div>
    : <p className="hint" style={{ margin: 0 }}>Nothing yet.</p>;
}

export function DocsPanel({ docs }: { docs: Docs | null }) {
  if (!docs) return null;
  if (docs.state !== 'scanned') return <div className="notice warn">{docs.message}</div>;
  return (
    <section className="panelbox" style={{ padding: '14px 16px' }}>
      <h2 className="insights-h">Confluence</h2>
      <p className="hint" style={{ margin: '0 0 10px', color: 'var(--faint)', fontSize: 12.5 }}>
        {docs.pageCount} pages scanned on {docs.site} · {(docs.scannedAt || '').replace('T', ' ')} UTC
      </p>
      {docs.problems && docs.problems.length > 0 && <div className="notice warn" style={{ marginBottom: 10 }}>Couldn't read: {docs.problems.join('; ')}</div>}
      <h3 className="docs-h">What the docs added</h3>
      <Added items={docs.added} />
      <h3 className="docs-h">Pages · {docs.pageCount}</h3>
      <div className="unres">
        {docs.pages && docs.pages.length
          ? docs.pages.map((p, i) => (
              <div key={i}>{p.url ? <a href={p.url} target="_blank" rel="noopener">{p.title}</a> : p.title}<span>{p.detail}</span></div>))
          : <p className="empty">No pages were scanned.</p>}
      </div>
      {docs.undocumented && (
        <details className="docs-und">
          <summary><h3 className="docs-h">Not mentioned on any page · {docs.undocumented.count} of {docs.undocumented.of} app resources</h3></summary>
          <div className="sel-box" style={{ background: 'none', border: 0, padding: '6px 0' }}>
            <div className="v">
              {docs.undocumented.names.length
                ? docs.undocumented.names.map(n => <code key={n.name}>{n.name}{n.times > 1 ? ` ×${n.times}` : ''}</code>)
                : <p className="empty">Every app resource is mentioned somewhere.</p>}
            </div>
          </div>
        </details>
      )}
    </section>
  );
}

export function ReposPanel({ repos }: { repos: Repos }) {
  if (repos.state === 'none') {
    return <div className="notice warn" style={{ background: 'var(--surface-2)', color: 'var(--muted)' }}>{repos.message}</div>;
  }
  if (repos.state !== 'scanned') return <div className="notice warn">{repos.message}</div>;
  return (
    <section className="panelbox" style={{ padding: '14px 16px' }}>
      <h2 className="insights-h">Code repositories</h2>
      <h3 className="docs-h">What the code added</h3>
      <Added items={repos.added} />
      <h3 className="docs-h">Repositories · {repos.repositories?.length || 0}</h3>
      <div className="unres">{(repos.repositories || []).map(r => <div key={r.repo}><code>{r.repo}</code><span>{r.detail}</span></div>)}</div>
    </section>
  );
}
