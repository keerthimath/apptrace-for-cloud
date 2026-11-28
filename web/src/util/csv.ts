import type { Resource } from '../types';
import { benchFor, SEV_ORDER, today } from './format';

export type Row = (string | number | null | undefined)[];

export function csvText(rows: Row[]) {
  const cell = (v: Row[number]) => {
    const t = v == null ? '' : String(v);
    return /[",\n\r]/.test(t) ? '"' + t.replace(/"/g, '""') + '"' : t;
  };
  return '﻿' + rows.map(r => r.map(cell).join(',')).join('\r\n');
}

export function downloadCSV(rows: Row[], page: string, name: string) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csvText(rows)], { type: 'text/csv;charset=utf-8' }));
  a.download = `${page}-${name}-${today()}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export function resourceRows(list: Resource[], bench: Record<string, string>): Row[] {
  const head = ['Name', 'Display name', 'Type', 'Category', 'Environment', 'Resource group', 'Location', 'Kind', 'SKU',
    'Critical findings', 'Findings to review', 'Findings', 'Benchmark controls', 'New since last audit',
    'Tags', 'How linked', 'Why linked', 'Created', 'Last changed', 'Resource ID'];
  return [head, ...list.map(r => [
    r.name, r.display || '', r.type, r.category, r.env, r.rg, r.location, r.kind || '', r.sku || '',
    r.findings.filter(f => f[0] === 'bad').length, r.findings.filter(f => f[0] === 'warn').length,
    r.findings.filter(f => f[0] !== 'info').map(f => f[1]).join('; '),
    [...new Set(r.findings.map(f => benchFor(bench, f[1])).filter(Boolean))].join('; '),
    r.isNew ? 'New resource' : [r.joinedApp ? 'Joined the app' : '', ...(r.newFindings || [])].filter(Boolean).join('; '),
    Object.entries(r.tags).map(([k, v]) => `${k}=${v}`).join('; '),
    r.link || '', (r.evidence || []).map(e => e[1]).join('; '), r.created, r.changed, r.id])];
}

export function findingRows(resources: Resource[], bench: Record<string, string>): Row[] {
  const agg = new Map<string, { lvl: string; text: string; names: string[] }>();
  resources.forEach(r => r.findings.forEach(([lvl, text]) => {
    const k = lvl + '|' + text;
    if (!agg.has(k)) agg.set(k, { lvl, text, names: [] });
    agg.get(k)!.names.push(r.name);
  }));
  const label: Record<string, string> = { bad: 'Critical', warn: 'To review', info: 'Info' };
  return [['Severity', 'Finding', 'Benchmark control', 'Resources', 'Resource names'],
    ...[...agg.values()].sort((a, b) => SEV_ORDER[a.lvl] - SEV_ORDER[b.lvl] || b.names.length - a.names.length)
      .map(f => [label[f.lvl], f.text, benchFor(bench, f.text) || '', f.names.length, f.names.join('; ')])];
}
