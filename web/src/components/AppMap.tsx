import cytoscape, { type Core, type ElementDefinition, type StylesheetStyle } from 'cytoscape';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { MapData, MapNode } from '../types';

const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const kindColor = (): Record<string, string> => ({
  config: css('--accent'), identity: '#8b6fd6', network: css('--muted'), hosting: css('--ink'), logs: css('--faint'),
  contains: css('--faint'), serves: '#2f9e8f', code: '#3a8d4f', external: css('--muted'), guess: css('--faint'),
  docs: '#b06fb0', runtime: '#d9822b',
});
const DASHED = ['guess', 'external', 'docs'];

function style(): StylesheetStyle[] {
  const K = kindColor();
  const edgeColor = (e: cytoscape.EdgeSingular) => K[e.data('kind')] || css('--muted');
  return [
    { selector: 'node.res', style: { shape: 'round-rectangle', width: 176, height: 40, 'background-color': css('--surface'),
      'border-width': 1.5, 'border-color': css('--line'), label: 'data(label)', color: css('--ink'), 'text-wrap': 'wrap',
      'text-max-width': '164', 'font-size': 11.5, 'text-valign': 'center', 'text-halign': 'center', 'font-family': css('--sans') } },
    { selector: 'node.res.warn', style: { 'border-color': css('--warn'), 'border-width': 2.5 } },
    { selector: 'node.res.bad', style: { 'border-color': css('--bad'), 'border-width': 2.5 } },
    { selector: 'node.res.external', style: { 'border-style': 'dashed', 'background-color': css('--surface-2') } },
    { selector: 'node.res.virtual', style: { shape: 'tag', 'background-color': css('--surface-2') } },
    { selector: 'node.res.other-env', style: { 'background-color': css('--bad-soft') } },
    { selector: 'node.lane', style: { shape: 'round-rectangle', 'background-color': css('--surface-2'), 'background-opacity': 0.55,
      'border-width': 0, label: 'data(label)', 'text-valign': 'top', 'text-halign': 'center', 'font-size': 12, 'font-weight': 600,
      color: css('--muted'), padding: '18', 'text-margin-y': -6, events: 'no' } },
    { selector: 'edge', style: { width: 1.6, 'curve-style': 'bezier', 'target-arrow-shape': 'triangle', 'arrow-scale': 0.8,
      'line-color': edgeColor, 'target-arrow-color': edgeColor, opacity: 0.8, 'font-size': 10, color: css('--muted'),
      'text-background-color': css('--surface'), 'text-background-opacity': 0.9, 'text-background-padding': '2', 'text-rotation': 'autorotate' } },
    { selector: 'edge[kind = "guess"], edge[kind = "external"], edge[kind = "docs"]', style: { 'line-style': 'dashed' } },
    { selector: 'edge[kind = "contains"]', style: { 'target-arrow-shape': 'none', width: 1 } },
    { selector: 'edge.cross', style: { 'line-color': css('--bad'), 'target-arrow-color': css('--bad'), width: 2.6, opacity: 1,
      'line-style': 'solid', label: 'data(cross)', color: css('--bad'), 'font-weight': 600,
      'z-compound-depth': 'top' } },  // its label is wider than the gap between two lanes: draw it on top
    { selector: 'edge.show', style: { label: 'data(label)', width: 2.4, opacity: 1 } },
    { selector: '.faded', style: { opacity: 0.12 } },
    { selector: 'node.res:selected, node.res.hit', style: { 'border-color': css('--accent'), 'border-width': 3 } },
  ] as StylesheetStyle[];
}

function nodeLabel(n: MapNode, envShort: Record<string, string>, other: boolean) {
  const name = n.name.length > 27 ? n.name.slice(0, 26) + '…' : n.name;
  const kind = (n.kind || '').replace(/^./, c => c.toUpperCase());
  return name + '\n' + (other ? `${envShort[n.env]} · ${kind}` : kind);
}

function Panel({ data, id, onNode, onClose }: { data: MapData; id: string; onNode: (id: string) => void; onClose: () => void }) {
  const n = data.nodes[id];
  if (!n) return null;
  const conns = data.edges.filter(e => e.from === id || e.to === id);
  const link = (oid: string) => <a className="node-link" role="button" tabIndex={0} onClick={() => onNode(oid)}>{data.nodes[oid] ? data.nodes[oid].name : oid}</a>;
  const rows = ([['Type', n.type], ['Environment', n.env], [n.external ? 'Where' : 'Resource group', n.rg]] as [string, string][])
    .filter(r => r[1])
    .concat(n.config.filter(c => c[0] !== 'Where').slice(0, 10).map(c => [c[0], c[1]] as [string, string]));
  return (
    <aside className="map-panel panelbox">
      <button type="button" className="map-close" aria-label="Close" onClick={onClose}>×</button>
      <div>
        <h2>{n.name}</h2>
        <p className="sub">{n.kind}{n.lane ? ` · ${n.lane}` : ''}</p>
        {n.findings.length > 0 && <><h3>Findings</h3><ul>{n.findings.map((f, i) => <li key={i}><i className={`sev ${f[0]}`} /> {f[1]}</li>)}</ul></>}
        <h3>Connections · {conns.length}</h3>
        {conns.length ? (
          <ul>
            {conns.filter(e => e.from === id).map((e, i) => <li key={'o' + i}>→ {link(e.to)} <span style={{ color: 'var(--muted)' }}>{e.label}</span></li>)}
            {conns.filter(e => e.to === id).map((e, i) => <li key={'i' + i}>← {link(e.from)} <span style={{ color: 'var(--muted)' }}>{e.label}</span></li>)}
          </ul>
        ) : <p className="empty">None found.</p>}
        {n.evidence.length > 0 && <><h3>Why it's in the app</h3><ul>{n.evidence.slice(0, 6).map((e, i) => <li key={i}>{e[1]}</li>)}</ul></>}
        <h3>Details</h3>
        <dl>{rows.map(([k, v], i) => <div key={i} style={{ display: 'contents' }}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
        {n.openUrl && <p style={{ marginTop: 12 }}><a href={n.openUrl} target="_blank" rel="noopener">Open ↗</a></p>}
      </div>
    </aside>
  );
}

export function AppMap({ data, exports, graphLinks }: { data: MapData; exports: boolean; graphLinks: boolean }) {
  const envs = Object.keys(data.views);
  const [env, setEnv] = useState(() => {
    let e = envs.includes('Production') ? 'Production' : envs[0];
    try { const saved = localStorage.getItem('ara-map-env'); if (saved && envs.includes(saved)) e = saved; } catch { /* ignore */ }
    return e;
  });
  const [selected, setSelected] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [themeTick, setThemeTick] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const view = data.views[env];

  const sizeToGraph = useCallback(() => {
    const cy = cyRef.current, el = box.current;
    if (!cy || !el) return;
    const bb = cy.elements().boundingBox();
    const scale = Math.min(1, (el.clientWidth - 60) / Math.max(bb.w, 1));
    el.style.height = Math.round(Math.min(window.innerHeight * 0.78, Math.max(380, bb.h * scale + 70))) + 'px';
    cy.resize();
    cy.fit(undefined, 30);
  }, []);

  // Create Cytoscape once; redraw when the environment changes.
  useEffect(() => {
    if (!box.current) return;
    const cy = cytoscape({ container: box.current, style: style(), wheelSensitivity: 0.25, minZoom: 0.15, maxZoom: 2.5, boxSelectionEnabled: false });
    cyRef.current = cy;
    cy.on('tap', 'node.res', ev => setSelected(ev.target.id()));
    cy.on('tap', ev => { if (ev.target === cy) setSelected(null); });
    cy.on('mouseover', 'edge', ev => ev.target.addClass('show'));
    cy.on('mouseout', 'edge', ev => { if (!ev.target.connectedNodes().some((n: cytoscape.NodeSingular) => n.selected())) ev.target.removeClass('show'); });
    let t: number | undefined;
    const onResize = () => { clearTimeout(t); t = window.setTimeout(sizeToGraph, 150); };
    window.addEventListener('resize', onResize);
    const observer = new MutationObserver(() => setThemeTick(x => x + 1));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    const media = matchMedia('(prefers-color-scheme: dark)');
    const onMedia = () => setThemeTick(x => x + 1);
    media.addEventListener('change', onMedia);
    return () => { window.removeEventListener('resize', onResize); observer.disconnect(); media.removeEventListener('change', onMedia); cy.destroy(); cyRef.current = null; };
  }, [sizeToGraph]);

  useEffect(() => { cyRef.current?.style(style()); }, [themeTick]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy || !view) return;
    cy.elements().remove();
    const lanes = [...new Set(view.nodes.map(id => data.nodes[id].lane))];
    const els: ElementDefinition[] = lanes.map(l => ({ group: 'nodes', data: { id: 'lane:' + l, label: l }, classes: 'lane' }));
    view.nodes.forEach(id => {
      const n = data.nodes[id], [x, y] = view.positions[id];
      const other = !n.external && !['Repository', 'Confluence page'].includes(n.type) && n.env !== env && n.env in data.envShort;
      const cls = ['res', n.bad ? 'bad' : n.warn ? 'warn' : '', n.external ? 'external' : '', n.virtual ? 'virtual' : '', other ? 'other-env' : ''];
      els.push({ group: 'nodes', data: { id, label: nodeLabel(n, data.envShort, other), parent: 'lane:' + n.lane }, position: { x, y }, classes: cls.join(' ') });
    });
    view.edges.forEach(i => {
      const e = data.edges[i];
      els.push({ group: 'edges', data: { id: 'e' + i, source: e.from, target: e.to, kind: e.kind, label: e.label, cross: e.cross || '' }, classes: e.cross ? 'cross' : '' });
    });
    cy.add(els);
    sizeToGraph();
    setSelected(null);
  }, [data, env, view, sizeToGraph]);

  // Focus: fade everything but the selected node's neighbourhood.
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.elements().removeClass('faded show');
    if (!selected) return;
    const node = cy.getElementById(selected);
    if (node.nonempty()) {
      cy.elements('node.res, edge').not(node.closedNeighborhood()).addClass('faded');
      node.connectedEdges().addClass('show');
      // On a small screen the details cover the lower half: scroll until the resource is above them.
      if (box.current && matchMedia('(max-width: 900px)').matches) {
        const y = box.current.getBoundingClientRect().top + node.renderedPosition().y;
        if (y > window.innerHeight * 0.4) window.scrollBy({ top: y - window.innerHeight * 0.3, behavior: 'smooth' });
      }
    }
  }, [selected]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.nodes('.res').removeClass('hit');
    const q = search.trim().toLowerCase();
    if (!q) return;
    const hits = cy.nodes('.res').filter(n => (data.nodes[n.id()]?.name || '').toLowerCase().includes(q));
    hits.addClass('hit');
    if (hits.nonempty()) cy.animate({ fit: { eles: hits, padding: 80 } }, { duration: 250 });
  }, [search, data.nodes, env]);

  const goTo = (id: string) => {
    const node = cyRef.current?.getElementById(id);
    if (node && node.nonempty()) cyRef.current!.animate({ center: { eles: node }, zoom: Math.max(cyRef.current!.zoom(), 0.9) }, { duration: 250 });
    setSelected(id);
  };

  const chooseEnv = (e: string) => { setEnv(e); try { localStorage.setItem('ara-map-env', e); } catch { /* ignore */ } };

  const goToCross = (edgeIndex: number) => {
    const c = data.cross.find(x => x.edge === edgeIndex)!;
    const target = [c.fromEnv, c.toEnv].find(e => data.views[e] && data.views[e].edges.includes(c.edge));
    if (target && target !== env) chooseEnv(target);
    setTimeout(() => {
      const edge = cyRef.current?.getElementById('e' + c.edge);
      setSelected(c.from);
      if (edge && edge.nonempty()) cyRef.current!.animate({ fit: { eles: edge.connectedNodes(), padding: 120 } }, { duration: 250 });
    }, 0);
  };

  const savePng = () => {
    const cy = cyRef.current;
    if (!cy) return;
    const a = document.createElement('a');
    a.href = cy.png({ full: true, scale: 2, bg: css('--bg') });
    a.download = `app-map-${env.toLowerCase()}.png`;
    a.click();
  };

  const legend = useMemo(() => {
    const used = new Set(data.edges.map(e => e.kind));
    return data.edgeKinds.filter(([k]) => used.has(k));
  }, [data]);
  const K = kindColor();  // read on every render, so a theme change (themeTick) recolours the legend
  const here = new Set(view?.edges || []);

  return (
    <>
      <div className="map-tools">
        <div className="chips" role="group" aria-label="Environment">
          {envs.map(e => <button key={e} type="button" className="chip" aria-pressed={e === env} onClick={() => chooseEnv(e)}>{e} · {data.views[e].own}</button>)}
        </div>
        <div className="map-actions">
          <input type="search" placeholder="Find a resource" aria-label="Find a resource" value={search} onChange={e => setSearch(e.target.value)} />
          <button type="button" className="btn" onClick={sizeToGraph}>Fit</button>
          {exports && <button type="button" className="btn" id="pngBtn" onClick={savePng}>Save as PNG</button>}
          {exports && graphLinks && (
            <span className="map-export" id="graphExport">Graph:
              <a className="btn" href="/api/graph/app-graph.json" download>JSON</a>
              <a className="btn" href="/api/graph/app-graph.graphml" download>GraphML</a>
              <a className="btn" href="/api/graph/app-graph.mmd" download>Mermaid</a>
            </span>
          )}
        </div>
      </div>
      <div className="map-legend">
        {legend.map(([k, l]) => <span key={k}><i className={DASHED.includes(k) ? 'dash' : ''} style={{ borderColor: K[k] }} />{l}</span>)}
        <span><i style={{ borderColor: css('--bad'), borderTopWidth: 3 }} />Cross-environment link (to fix)</span>
        <span>Red / amber border: critical / to-review findings</span><span>Pink fill + env badge: another environment</span>
      </div>
      <div className="map-grid">
        <div className="map-canvas panelbox" ref={box} aria-label="Diagram of the app's resources and how they connect" />
        <p className="map-hint">Click a resource to see what it connects to and why it's in the app. Scroll or pinch to zoom, drag to pan.</p>
        {selected && <Panel data={data} id={selected} onNode={goTo} onClose={() => { setSelected(null); cyRef.current?.$(':selected').unselect(); }} />}
      </div>
      <section className="panelbox map-tray">
        <h2>Cross-environment links · {data.cross.length}</h2>
        {data.cross.length ? (
          <>
            <p className="hint" style={{ margin: 0, color: 'var(--faint)', fontSize: 12.5 }}>
              Resources of one environment using another's. Drawn in red on the map; click one to find it. {data.cross.filter(c => here.has(c.edge)).length} in this view.
            </p>
            <div className="xlist">
              {data.cross.map(c => (
                <button key={c.edge} type="button" className="xrow" onClick={() => goToCross(c.edge)}>
                  <i className={`sev ${c.severity}`} />
                  <span><b>{data.nodes[c.from]?.name}</b> <span className="env">{c.fromEnv}</span> → <b>{data.nodes[c.to]?.name}</b> <span className="env">{c.toEnv}</span>
                    <span className="why">{c.label}</span></span>
                </button>
              ))}
            </div>
          </>
        ) : <p className="empty">None: every link stays within its environment.</p>}
      </section>
      <section className="panelbox map-tray">
        <h2>Not connected to anything in this view · {view?.tray.length || 0}</h2>
        {view && view.tray.length ? (
          <>
            <p className="hint" style={{ margin: 0, color: 'var(--faint)', fontSize: 12.5 }}>In the app by tag or name, but no settings, identity, network or code link was found.</p>
            <div className="items">{view.tray.map(id => <button key={id} type="button" onClick={() => goTo(id)}>{data.nodes[id]?.name}</button>)}</div>
          </>
        ) : <p className="empty">Every resource in this environment is connected.</p>}
      </section>
    </>
  );
}
