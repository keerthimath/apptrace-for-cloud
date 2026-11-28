import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import { csvText, resourceRows } from '../util/csv';
import type { AllData, AppData } from '../types';
import allJson from './contoso-all.json';
import appJson from './contoso-app.json';

const ALL = allJson as unknown as AllData;
const APP = appJson as unknown as AppData;

function serve(role: 'owner' | 'viewer') {
  const exports = role === 'owner';
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const body = url.endsWith('/api/data/all') ? { ...ALL, viewer: { role, exports } }
      : url.endsWith('/api/data/app') ? { ...APP, viewer: { role, exports } }
        : url.endsWith('/api/me') ? { initials: 'KM', name: 'Test', role }
          : url.endsWith('/api/audits') ? { current: 'Contoso Prod', audits: [] } : null;
    return { ok: body !== null, status: body ? 200 : 404, json: async () => body } as Response;
  }));
}

function at(path: string) {
  window.history.pushState({}, '', path);
}

beforeEach(() => { localStorage.clear(); delete window.__APPTRACE_DATA__; });
afterEach(() => { vi.unstubAllGlobals(); });

describe('All resources', () => {
  it('shows every resource, the findings and the exports for the owner', async () => {
    serve('owner'); at('/ui/all');
    render(<App />);
    expect(await screen.findByRole('heading', { name: 'All resources', level: 1 })).toBeTruthy();
    expect(screen.getByText(`${ALL.list.resources.length} resources`)).toBeTruthy();
    expect(screen.getByLabelText(/Export CSV/)).toBeTruthy();
    expect(document.getElementById('findingsCsv')).toBeTruthy();
  });

  it('hides exports from viewers', async () => {
    serve('viewer'); at('/ui/all');
    render(<App />);
    await screen.findByRole('heading', { name: 'All resources', level: 1 });
    expect(screen.queryByLabelText(/Export CSV/)).toBeNull();
    expect(document.getElementById('findingsCsv')).toBeNull();
  });

  it('filters by search and opens a row with its details', async () => {
    serve('owner'); at('/ui/all');
    render(<App />);
    await screen.findByRole('heading', { name: 'All resources', level: 1 });
    fireEvent.change(screen.getByLabelText('Search resources'), { target: { value: 'kv-orders-prod' } });
    expect(screen.getByText(`1 of ${ALL.list.resources.length} resources`)).toBeTruthy();
    const row = screen.getByRole('button', { name: /kv-orders-prod/ });
    fireEvent.click(row);
    expect(row.getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByRole('button', { name: 'Copy ID' })).toBeTruthy();
  });
});

describe('Application', () => {
  it('shows how resources are chosen and why each one is in the app', async () => {
    serve('owner'); at('/ui/app');
    render(<App />);
    expect(await screen.findByText('How resources are chosen')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /kv-orders-prod/ }));
    const why = screen.getByText("Why it's in this app").parentElement!;
    expect(within(why).getAllByText(/Tag|Config|Identity/).length).toBeGreaterThan(0);
  });

  it('links between the pages', async () => {
    serve('owner'); at('/ui/app');
    render(<App />);
    await screen.findByText('How resources are chosen');
    const nav = screen.getByRole('navigation', { name: 'Dashboards' });
    expect(within(nav).getByRole('link', { name: 'App map' }).getAttribute('href')).toBe('/ui/map');
    expect(within(nav).getByRole('link', { name: APP.header.application }).getAttribute('aria-current')).toBe('page');
  });
});

describe('Offline copy', () => {
  it('uses the embedded data and says what it holds', async () => {
    window.__APPTRACE_DATA__ = { all: ALL, app: APP };
    const fetchSpy = vi.fn(); vi.stubGlobal('fetch', fetchSpy);
    at('/apptrace.html#all');
    render(<App />);
    expect(await screen.findByText(/Offline copy: it holds the whole inventory/)).toBeTruthy();
    expect(fetchSpy).not.toHaveBeenCalled();
    const nav = screen.getByRole('navigation', { name: 'Dashboards' });
    expect(within(nav).queryByRole('link', { name: 'Home' })).toBeNull();
    expect(within(nav).getByRole('link', { name: 'App map' }).getAttribute('href')).toBe('#map');
  });
});

describe('CSV', () => {
  it('quotes cells that need it and keeps a header row', () => {
    const rows = resourceRows(ALL.list.resources.slice(0, 2), ALL.list.benchmark);
    expect(rows[0][0]).toBe('Name');
    expect(csvText([['a,b', 'say "hi"']])).toBe('﻿"a,b","say ""hi"""');
  });
});

it('redirects to sign-in when the session is gone', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 401, json: async () => ({}) }) as Response));
  const assign = vi.fn();
  Object.defineProperty(window, 'location', { configurable: true, value: { ...window.location, pathname: '/ui/all', hash: '', set href(v: string) { assign(v); } } });
  await act(async () => { render(<App />); });
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith('/login?next=%2Fui%2Fall'));
});

describe('Offline copy download', () => {
  it('is offered to the owner only, behind a warning', async () => {
    serve('owner'); at('/ui/all');
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Account' }));
    const item = screen.getByRole('menuitem', { name: /Download offline copy/ });
    expect(item.getAttribute('href')).toBe('/api/offline-copy');
    const confirmSpy = vi.fn(() => false); vi.stubGlobal('confirm', confirmSpy);
    const click = new MouseEvent('click', { bubbles: true, cancelable: true });
    item.dispatchEvent(click);
    expect(confirmSpy).toHaveBeenCalledWith(expect.stringMatching(/whole inventory/));
    expect(click.defaultPrevented).toBe(true);  // cancelled: nothing is downloaded
  });

  it('is not offered to viewers', async () => {
    serve('viewer'); at('/ui/all');
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Account' }));
    expect(screen.queryByRole('menuitem', { name: /Download offline copy/ })).toBeNull();
  });
});
