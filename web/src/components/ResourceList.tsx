import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { Resource, ResourceList as ListData } from '../types';
import { copyText } from '../util/clipboard';
import { downloadCSV, findingRows, resourceRows } from '../util/csv';
import {
  benchFor, ENV_COLOR, ENV_ORDER, EVIDENCE_LABEL, isChanged, LINK_ORDER, plural, SEV_ORDER, shortType, slug,
} from '../util/format';

type Sev = 'bad' | 'warn' | 'new' | 'external' | null;
const GROUP_LABEL: Record<string, string> = { category: 'Category', env: 'Environment', rg: 'Resource group', link: 'How linked' };

function storedSet(key: string): Set<string> {
  try { return new Set(JSON.parse(localStorage.getItem(key) || '[]')); } catch { return new Set(); }
}
function store(key: string, value: unknown) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ }
}

function Bench({ text, bench, urls }: { text: string; bench: Record<string, string>; urls: Record<string, string> }) {
  const c = benchFor(bench, text);
  if (!c) return null;
  return <a className="bench" href={urls[c]} target="_blank" rel="noopener" title={`Microsoft cloud security benchmark ${c}`}
            onClick={e => e.stopPropagation()}>MCSB {c}</a>;
}

function Dot({ env }: { env: string }) {
  return <i className="dot" style={{ background: ENV_COLOR[env] }} />;
}

function Summary({ resources }: { resources: Resource[] }) {
  const own = resources.filter(r => !r.external);  // dependencies outside the subscription aren't its resources
  const total = own.length;
  const count = (f: (r: Resource) => string) => new Set(own.map(f)).size;
  const untagged = own.filter(r => !Object.keys(r.tags).length).length;
  const envs: Record<string, number> = {};
  own.forEach(r => { envs[r.env] = (envs[r.env] || 0) + 1; });
  const stats: [number, string, string][] = [[total, 'Resources', ''], [count(r => r.type), 'Resource types', ''],
    [count(r => r.rg.toLowerCase()), 'Resource groups', ''], [count(r => r.location), 'Regions', ''],
    [untagged, 'Untagged', untagged ? 'warn' : '']];
  const present = ENV_ORDER.filter(e => envs[e]);
  return (
    <section className="panelbox summary" aria-label="Summary">
      {stats.map(([v, l, c]) => <div key={l} className={`stat ${c}`}><div className="v">{v}</div><div className="l">{l}</div></div>)}
      <div className="envbar">
        <div className="bar" role="img" aria-label="Resources by environment">
          {present.map(e => <span key={e} style={{ width: `${(envs[e] / total) * 100}%`, background: ENV_COLOR[e] }} title={`${e}: ${envs[e]}`} />)}
        </div>
        <div className="legend">{present.map(e => <span key={e}><Dot env={e} />{e} <b>{envs[e]}</b></span>)}</div>
      </div>
    </section>
  );
}

const SOURCES: [string, string, string][] = [['builtin', 'Built-in checks', ''], ['defender', 'Defender for Cloud', 'Defender: '], ['policy', 'Azure Policy', 'Policy: ']];
const srcOf = (t: string) => (t.startsWith('Defender: ') ? 'defender' : t.startsWith('Policy: ') ? 'policy' : 'builtin');
const TRIM = 6;

function Findings({ list, finding, setFinding, onCsv, exports }: {
  list: ListData; finding: string | null; setFinding: (f: string | null) => void; onCsv: () => void; exports: boolean;
}) {
  const [showAll, setShowAll] = useState<Set<string>>(new Set());
  const items = useMemo(() => {
    const agg = new Map<string, { lvl: string; text: string; n: number }>();
    list.resources.forEach(r => r.findings.forEach(([lvl, text]) => {
      const k = lvl + '|' + text;
      agg.set(k, { lvl, text, n: (agg.get(k)?.n || 0) + 1 });
    }));
    return [...agg.values()].sort((a, b) => SEV_ORDER[a.lvl] - SEV_ORDER[b.lvl] || b.n - a.n);
  }, [list.resources]);
  const present = SOURCES.filter(([k]) => items.some(f => srcOf(f.text) === k));
  const cats = useMemo(() => {
    const c: Record<string, number> = {};
    list.resources.forEach(r => { c[r.category] = (c[r.category] || 0) + 1; });
    return Object.entries(c).sort((a, b) => b[1] - a[1]);
  }, [list.resources]);
  const max = cats.length ? cats[0][1] : 1;
  return (
    <div className="insights">
      <section className="panelbox">
        <h2 className="with-actions">Findings {exports && <button type="button" className="mini" id="findingsCsv" title="Download findings as CSV" onClick={onCsv}>CSV</button>}</h2>
        <div className="findlist">
          {!items.length ? <p className="empty">No findings in this audit.</p> : present.map(([k, label, prefix]) => {
            const mine = items.filter(f => srcOf(f.text) === k);
            const open = k === 'builtin' || showAll.has(k);
            const shown = open ? mine : mine.slice(0, TRIM);
            return (
              <div key={k}>
                {present.length > 1 && <div className="find-src">{label} <span>{mine.length}</span></div>}
                {shown.map(f => {
                  const key = f.lvl + '|' + f.text;
                  return (
                    <button key={key} type="button" className="find" aria-pressed={finding === key}
                            onClick={() => setFinding(finding === key ? null : key)}>
                      <i className={`sev ${f.lvl}`} />
                      <span>{prefix ? f.text.slice(prefix.length) : f.text} <Bench text={f.text} bench={list.benchmark} urls={list.benchmarkUrls} /></span>
                      <span className="c">{f.n}</span>
                    </button>
                  );
                })}
                {mine.length > TRIM && k !== 'builtin' && (
                  <button type="button" className="find-more" onClick={() => {
                    const s = new Set(showAll);
                    if (s.has(k)) s.delete(k); else s.add(k);
                    setShowAll(s);
                  }}>{open ? 'Show fewer' : `Show all ${mine.length}`}</button>
                )}
              </div>
            );
          })}
        </div>
      </section>
      <section className="panelbox">
        <h2>By category</h2>
        <div className="bars">
          {cats.map(([c, n]) => (
            <div key={c} className="barrow"><span className="lbl" title={c}>{c}</span>
              <span className="track"><span className="fill" style={{ display: 'block', width: `${(n / max) * 100}%` }} /></span><span className="c">{n}</span></div>
          ))}
        </div>
      </section>
    </div>
  );
}

function Flags({ r }: { r: Resource }) {
  const bad = r.findings.filter(f => f[0] === 'bad').length;
  const warn = r.findings.filter(f => f[0] === 'warn').length;
  const untagged = !Object.keys(r.tags).length && !r.fromBilling && !r.external;
  return (
    <span className="flags">
      {bad > 0 && <span className="flag bad">{bad} critical</span>}
      {warn > 0 && <span className="flag warn">{warn} to review</span>}
      {!bad && !warn && r.config.length > 0 && !r.fromBilling && !r.external && <span className="flag ok">No issues</span>}
      {r.external && <span className="flag info">Outside this subscription</span>}
      {r.fromBilling && <span className="flag info">From billing</span>}
      {untagged && <span className="flag info">Untagged</span>}
      {r.link === 'Name match only' && <span className="flag info">Name match only</span>}
      {r.isNew ? <span className="flag new">New</span> : r.joinedApp ? <span className="flag new">Joined app</span> : null}
      {!r.isNew && (r.newFindings || []).length > 0 && <span className="flag new">{r.newFindings!.length} new</span>}
    </span>
  );
}

function KV({ rows }: { rows: [string, unknown, (string | null)?, boolean?][] }) {
  return (
    <>
      {rows.filter(([, v]) => v !== null && v !== undefined && v !== '').map(([k, v, f, mono], i) => (
        <div key={i} style={{ display: 'contents' }}>
          <dt>{k}</dt>
          <dd className={`${f || ''}${mono ? ' mono' : ''}`}>{f ? <i className="st" /> : null}{String(v)}</dd>
        </div>
      ))}
    </>
  );
}

const looksMono = (v: string) => /^(https?:\/\/|[0-9a-f]{8}-)/i.test(v) || /\.(net|com|io)\/?$/.test(v);

function Panel({ r, list }: { r: Resource; list: ListData }) {
  const [copyLabel, setCopyLabel] = useState('Copy ID');
  const idRef = useRef<HTMLElement>(null);
  const issues = r.findings.filter(f => f[0] !== 'info');
  const tags = Object.entries(r.tags);
  const openHref = r.openUrl || `https://portal.azure.com/#resource${r.id}`;
  const copy = async () => {
    const msg = await copyText(r.id, idRef.current);
    if (msg !== 'Copied' && idRef.current) getSelection()?.selectAllChildren(idRef.current);
    setCopyLabel(msg);
    setTimeout(() => setCopyLabel('Copy ID'), 1800);
  };
  return (
    <div className="panel">
      <div className="cols">
        <div className="box"><h3>Overview</h3><dl><KV rows={[
          ['Name', r.name, null, true], ['Type', r.type, null, true], ['Category', r.category], ['Workspace', r.parent],
          ['Resource group', r.rg], ['Location', r.location], ['Environment', r.env], ['Kind', r.kind], ['SKU', r.sku],
          ['Provisioning', r.state], ['Created', r.created], ['Last changed', r.changed]]} /></dl></div>
        <div className="box"><h3>Configuration</h3>
          {r.config.length
            ? <dl><KV rows={r.config.map(([k, v, f]) => [k, v, f as string | null, looksMono(String(v))])} /></dl>
            : <p className="empty">The audit doesn't collect settings for {shortType(r.type).toLowerCase()} resources.</p>}
        </div>
        <div className="stack">
          {r.evidence && (
            <div className="box"><h3>Why it's in this app</h3><div className="evidence">
              {r.evidence.map(([k, t], i) => <div key={i}><span className="ek">{EVIDENCE_LABEL[k] || k}</span><span>{t}</span></div>)}
            </div></div>
          )}
          <div className="box"><h3>Findings · {issues.length}</h3>
            {issues.length
              ? <div className="findings-mini">{issues.map(([l, t], i) => (
                  <div key={i}><i className={`sev ${l}`} /><span>{t} <Bench text={t} bench={list.benchmark} urls={list.benchmarkUrls} />
                    {(r.newFindings || []).includes(t) && <> <span className="flag new">New</span></>}</span></div>))}</div>
              : <p className="empty">{r.config.length ? 'Nothing flagged.' : 'No settings to check.'}</p>}
          </div>
          <div className="box"><h3>Tags · {tags.length}</h3>
            {tags.length
              ? <div className="tags">{tags.map(([k, v]) => <span key={k} className="tag"><b>{k}</b> {v}</span>)}</div>
              : <p className="empty warn">No tags. Add owner, environment and cost-center tags.</p>}
          </div>
          {r.roles
            ? <div className="box"><h3>Role assignments</h3><dl><KV rows={[['On this resource', String(r.roles.resource)],
                ['On resource group', String(r.roles.group)], ['From subscription', String(r.roles.subscription)]]} /></dl></div>
            : r.parent ? <div className="box"><h3>Access</h3><p className="empty">Managed with Databricks permissions inside {r.parent}, not Azure roles.</p></div> : null}
        </div>
      </div>
      <div className="idline">
        <code ref={idRef}>{r.id}</code>
        <button className="btn copy" type="button" onClick={copy}>{copyLabel}</button>
        {r.openUrl && r.openLabel === 'Open workspace' && (
          <a className="btn" href={`https://portal.azure.com/#resource${r.id}`} target="_blank" rel="noopener">Open in Azure portal</a>
        )}
        <a className="btn primary" href={openHref} target="_blank" rel="noopener">{r.openLabel || 'Open in Azure portal'}</a>
      </div>
    </div>
  );
}

function Row({ r, open, toggle, list }: { r: Resource; open: boolean; toggle: () => void; list: ListData }) {
  const id = `d-${slug(r.id)}`;
  return (
    <div className={`item ${open ? 'open' : ''}`}>
      <button className="row" type="button" aria-expanded={open} aria-controls={id} onClick={toggle}>
        <svg className="chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg>
        <span className="name">
          {r.display
            ? <><span className="n friendly" title={r.display}>{r.display}</span><span className="t">{r.name} · {shortType(r.type)}</span></>
            : r.parent
              ? <><span className="n" title={r.name}>{r.name}</span><span className="t">{(r.kind || '').replace(/^./, c => c.toUpperCase())} · {r.parent}</span></>
              : <><span className="n" title={r.name}>{r.name}</span><span className="t">{shortType(r.type)}{r.kind ? ` · ${r.kind}` : ''}</span></>}
        </span>
        <span className="env pill"><Dot env={r.env} />{r.env}</span>
        <span className="cell rg" title={r.rg}>{r.rg}</span>
        <span className="cell loc">{r.location}</span>
        <Flags r={r} />
      </button>
      <div className="detail" id={id}><div>{open && <Panel r={r} list={list} />}</div></div>
    </div>
  );
}

const TOOL_ICONS: Record<string, ReactNode> = {
  unfold: <path d="m7 9 5-5 5 5M7 15l5 5 5-5" />,
  fold: <path d="m7 4 5 5 5-5M7 20l5-5 5 5" />,
  rowsMore: <><path d="M4 6h10M4 12h10M4 18h10" /><path d="M19 9v6M16 12h6" /></>,
  rowsLess: <><path d="M4 6h10M4 12h10M4 18h10" /><path d="M16 12h6" /></>,
  csv: <><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5" /><path d="M4 17v2.5h16V17" /></>,
  pdf: <><path d="M7 9V3.5h10V9" /><rect x="3.5" y="9" width="17" height="8" rx="2" /><path d="M7 14.5h10v6H7z" /></>,
};

function Tool({ id, label, icon, onClick }: { id?: string; label: string; icon: string; onClick: () => void }) {
  return (
    <button className="tool" id={id} type="button" title={label} aria-label={label} onClick={onClick}>
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{TOOL_ICONS[icon]}</svg>
    </button>
  );
}

export function ResourceList({ list, page, exports, footer, between }: {
  list: ListData; page: string; exports: boolean; footer?: ReactNode; between?: ReactNode;
}) {
  const res = list.resources;
  const collapseKey = `ara-collapsed:${page}`;
  const [q, setQ] = useState('');
  const [env, setEnv] = useState('All');
  const [sev, setSev] = useState<Sev>(null);
  const [finding, setFinding] = useState<string | null>(null);
  const [group, setGroup] = useState(() => (list.groupOptions.some(g => g.key === list.defaultGroup) ? list.defaultGroup : 'category'));
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [collapsed, setCollapsed] = useState<Set<string>>(() => {
    const s = storedSet(collapseKey);
    // Groups that start folded (long lists of jobs): applied once per group, then the viewer's choice sticks.
    const appliedKey = `ara-default-folded:${page}`;
    const applied = [...storedSet(appliedKey)];
    const fresh = (list.defaultCollapsed || []).filter(k => !applied.includes(k));
    fresh.forEach(k => s.add('category|' + k));
    if (fresh.length) { store(collapseKey, [...s]); store(appliedKey, applied.concat(fresh)); }
    return s;
  });
  const [printKeys, setPrintKeys] = useState<string[] | null>(null);
  const resourcesRef = useRef<HTMLDivElement>(null);

  const updateCollapsed = (s: Set<string>) => { setCollapsed(s); store(collapseKey, [...s]); };
  const groupKey = (k: string) => group + '|' + k;

  const matches = (r: Resource) => {
    if (env !== 'All' && r.env !== env) return false;
    if (sev === 'new' && !isChanged(r)) return false;
    if (sev === 'external' && !r.external) return false;
    if ((sev === 'bad' || sev === 'warn') && !r.findings.some(f => f[0] === sev)) return false;
    if (finding && !r.findings.some(([l, t]) => l + '|' + t === finding)) return false;
    if (!q) return true;
    const hay = [r.name, r.display, r.type, r.rg, r.location, r.kind, r.category, r.link, r.parent, r.search,
      ...(r.evidence || []).map(e => e[1]), ...Object.entries(r.tags).flat()].join(' ').toLowerCase();
    return q.toLowerCase().split(/\s+/).every(w => hay.includes(w));
  };

  const filtered = res.filter(matches);
  const keyOf: Record<string, (r: Resource) => string> = {
    category: r => r.category, env: r => r.env, rg: r => r.rg, link: r => r.link || 'Name match only',
  };
  const groups = new Map<string, Resource[]>();
  filtered.forEach(r => {
    const k = (keyOf[group] || keyOf.category)(r);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k)!.push(r);
  });
  const order = ({ env: ENV_ORDER, link: LINK_ORDER } as Record<string, string[]>)[group];
  const keys = [...groups.keys()].sort(order
    ? (a, b) => order.indexOf(a) - order.indexOf(b)
    : (a, b) => groups.get(b)!.length - groups.get(a)!.length || a.localeCompare(b));
  groups.forEach(g => g.sort((a, b) => (a.display || a.name).localeCompare(b.display || b.name)));

  const rowsOpen = filtered.length > 0 && filtered.every(r => open.has(r.id));
  const groupsShut = keys.length > 0 && keys.every(k => collapsed.has(groupKey(k)));

  // What exports cover: the expanded groups, in the order shown; everything shown when all are collapsed.
  const exportGroups = () => {
    const openKeys = keys.filter(k => !collapsed.has(groupKey(k)));
    return { keys: openKeys.length ? openKeys : keys, all: !openKeys.length || openKeys.length === keys.length };
  };
  const exportCSV = () => {
    const { keys: ks, all } = exportGroups();
    const rows = resourceRows(ks.flatMap(k => groups.get(k)!), list.benchmark);
    const label = GROUP_LABEL[group] || 'Group';
    let i = 0;
    const grouped = [[`Group (${label})`, ...rows[0]], ...ks.flatMap(k => groups.get(k)!.map(() => [k, ...rows[++i]]))];
    downloadCSV(grouped, page, `by-${slug(label)}${all ? '' : '-' + (ks.length === 1 ? slug(ks[0]) : 'expanded')}`);
  };
  const printPage = () => setPrintKeys(exportGroups().keys);
  useEffect(() => {
    if (!printKeys) return;
    const done = () => setPrintKeys(null);
    window.addEventListener('afterprint', done, { once: true });
    window.print();
    return () => window.removeEventListener('afterprint', done);
  }, [printKeys]);

  const inEnv = res.filter(r => env === 'All' || r.env === env);
  const envs = ENV_ORDER.filter(e => res.some(r => r.env === e));
  const sevChip = (value: Exclude<Sev, null>, cls: string, label: string, n: number) => (n || sev === value) ? (
    <button key={value} type="button" className={`chip sev-chip ${cls}`} aria-pressed={sev === value} onClick={() => setSev(sev === value ? null : value)}>
      <i className={`sev ${cls}`} />{label} · {n}
    </button>
  ) : null;

  const chooseFinding = (f: string | null) => {
    setFinding(f);
    if (f) resourcesRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <>
      <Summary resources={res} />
      <Findings list={list} finding={finding} setFinding={chooseFinding} exports={exports}
                onCsv={() => downloadCSV(findingRows(res, list.benchmark), page, 'findings')} />
      {between}
      <div className="toolbar stacked" ref={resourcesRef}>
        <label className="search">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
          <input type="search" placeholder="Search name, type, resource group, tag…" aria-label="Search resources"
                 value={q} onChange={e => setQ(e.target.value.trim())} />
        </label>
        <div className="chips" role="group" aria-label="Filters">
          {['All', ...envs].map(e => (
            <button key={e} type="button" className="chip" aria-pressed={env === e} onClick={() => setEnv(e)}>
              {e === 'All' ? 'All environments' : <><Dot env={e} />{e}</>}
            </button>
          ))}
          {sevChip('bad', 'bad', 'Critical', inEnv.filter(r => r.findings.some(f => f[0] === 'bad')).length)}
          {sevChip('warn', 'warn', 'To review', inEnv.filter(r => r.findings.some(f => f[0] === 'warn')).length)}
          {list.hasPrevious && sevChip('new', 'new', 'New since last audit', inEnv.filter(isChanged).length)}
          {sevChip('external', 'ext', 'Outside this subscription', inEnv.filter(r => r.external).length)}
          {finding && (
            <button type="button" className="chip" aria-pressed="true" onClick={() => setFinding(null)}>
              {finding.split('|')[1]}<span className="x" aria-hidden="true">×</span><span className="sr" hidden>Clear finding filter</span>
            </button>
          )}
        </div>
      </div>
      <div className="toolbar">
        <span className="tb-label">Group by</span>
        <div className="seg" role="group" aria-label="Group by">
          {list.groupOptions.map(g => <button key={g.key} type="button" aria-pressed={group === g.key} onClick={() => setGroup(g.key)}>{g.label}</button>)}
        </div>
        <span className="count">{filtered.length === res.length ? plural(res.length, 'resource') : `${filtered.length} of ${res.length} resources`}</span>
        <span className="spacer" />
        <span className="icon-tools">
          {exports && <Tool id="exportCsv" label="Export CSV: the expanded groups, grouped as shown (every group when all are collapsed)" icon="csv" onClick={exportCSV} />}
          {exports && <Tool id="exportPdf" label="Save as PDF: the expanded groups, grouped as shown (every group when all are collapsed)" icon="pdf" onClick={printPage} />}
          <Tool label={groupsShut ? 'Expand all groups' : 'Collapse all groups'} icon={groupsShut ? 'unfold' : 'fold'} onClick={() => {
            const s = new Set(collapsed);
            keys.forEach(k => (groupsShut ? s.delete(groupKey(k)) : s.add(groupKey(k))));
            updateCollapsed(s);
          }} />
          <Tool label={rowsOpen ? 'Collapse all rows' : 'Expand all rows'} icon={rowsOpen ? 'rowsLess' : 'rowsMore'} onClick={() => {
            const o = new Set(open);
            filtered.forEach(r => (rowsOpen ? o.delete(r.id) : o.add(r.id)));
            setOpen(o);
            if (!rowsOpen) { const s = new Set(collapsed); keys.forEach(k => s.delete(groupKey(k))); updateCollapsed(s); }
          }} />
        </span>
      </div>
      <div className="groups">
        {!filtered.length ? <div className="panelbox noresults">No resources match these filters.</div> : (
          <>
            {!keys.every(k => collapsed.has(groupKey(k))) && (
              <div className="colhead"><span /><span>Name</span><span>Environment</span><span>Resource group</span><span>Region</span><span>Status</span></div>
            )}
            {keys.map(k => {
              const shut = collapsed.has(groupKey(k)) && !(printKeys && printKeys.includes(k));
              const skip = printKeys !== null && !printKeys.includes(k);
              return (
                <section key={k} className={`grp${shut ? ' collapsed' : ''}${skip ? ' print-skip' : ''}`}>
                  <h2 className="section-title">
                    <button type="button" className="grp-toggle" aria-expanded={!shut} onClick={() => {
                      const s = new Set(collapsed);
                      if (s.has(groupKey(k))) s.delete(groupKey(k)); else s.add(groupKey(k));
                      updateCollapsed(s);
                    }}>
                      <svg className="gchev" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg>
                      {group === 'env' && <Dot env={k} />}{k} <span className="n">{groups.get(k)!.length}</span>
                    </button>
                  </h2>
                  {!shut && (
                    <div className="panelbox list">
                      {groups.get(k)!.map(r => (
                        <Row key={r.id} r={r} list={list} open={open.has(r.id)} toggle={() => {
                          const o = new Set(open);
                          if (o.has(r.id)) o.delete(r.id); else o.add(r.id);
                          setOpen(o);
                        }} />
                      ))}
                    </div>
                  )}
                </section>
              );
            })}
          </>
        )}
      </div>
      {footer && <div className="footer">{footer}</div>}
    </>
  );
}
