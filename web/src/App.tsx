import { lazy, Suspense, useEffect, useState } from 'react';
import { AccessGaps, ChangesPanel, DocsPanel, ReposPanel, SelectionPanel } from './components/Sections';
import { ResourceList } from './components/ResourceList';
import { Shell, type Page } from './components/Shell';
import { isOffline, loadData, NotSignedIn } from './data';
import type { AllData, AppData } from './types';
import { stamp } from './util/format';

// Cytoscape is large: load it only on the map page.
const AppMap = lazy(() => import('./components/AppMap').then(m => ({ default: m.AppMap })));

function AuditMeta({ audit, extra }: { audit: { folder: string; auditedAt: string | null }; extra?: string }) {
  return <div className="meta">Audited {stamp(audit.auditedAt)} · <code>{audit.folder}</code>{extra}</div>;
}

function PageHead({ eyebrow, heading, children }: { eyebrow: string; heading: string; children: React.ReactNode }) {
  return (
    <div className="pagehead"><div>
      <div className="eyebrow">{eyebrow}</div>
      <h1>{heading}</h1>
      {children}
    </div></div>
  );
}

function AllPage({ data }: { data: AllData }) {
  const { header, posture } = data;
  const extra = [posture.secureScore !== null ? `Defender secure score ${posture.secureScore}%` : '',
    posture.policyResources !== null ? `${posture.policyResources} resources non-compliant with Azure Policy` : '']
    .filter(Boolean).map(x => ` · ${x}`).join('');
  return (
    <main className="wrap">
      <PageHead eyebrow={[header.organization, header.subscription].filter(Boolean).join(' · ')} heading="Full inventory">
        <AuditMeta audit={data.audit} extra={extra} />
      </PageHead>
      {data.list.resources.length ? (
        <ResourceList list={data.list} page="dashboard" exports={Boolean(data.viewer?.exports)}
                      between={<ChangesPanel changes={data.changes} />}
                      footer={<>Generated {stamp(data.generated)} from <code>{data.audit.folder}</code></>} />
      ) : <div className="notice warn">No resources found in this audit.</div>}
    </main>
  );
}

function AppPage({ data }: { data: AppData }) {
  const { header } = data;
  return (
    <main className="wrap">
      <PageHead eyebrow={`Application inventory · ${header.subscription}`} heading={header.application}>
        <AuditMeta audit={data.audit} />
      </PageHead>
      <SelectionPanel selection={data.selection} />
      {data.list.resources.length ? (
        <ResourceList list={data.list} page="app-dashboard" exports={Boolean(data.viewer?.exports)}
                      between={<><ChangesPanel changes={data.changes} /><AccessGaps notices={data.accessGaps} />
                        <DocsPanel docs={data.docs} /><ReposPanel repos={data.repos} /></>}
                      footer={<>Generated {stamp(data.generated)}. A resource is included when it matches the app's project, then
                        application, then extra-filter tags (its own or inherited from its resource group, parent resource or
                        Databricks workspace), carries an always-include tag, when its name or resource group contains one of the
                        app's keywords, when the app's settings, identity, network or deployments point at it, or when the app's
                        code references it.</>} />
      ) : (
        <div className="notice warn">No resources match this application. Pick different tags or keywords in the settings and run a new audit.</div>
      )}
    </main>
  );
}

function MapPage({ data }: { data: AppData }) {
  return (
    <main className="wrap map-page">
      <PageHead eyebrow={`Dependency map · ${data.header.subscription}`} heading={data.header.application}>
        <div className="meta">Audited {stamp(data.audit.auditedAt)} · <code>{data.audit.folder}</code> · one environment at a time, with shared resources and cross-environment links one hop away</div>
      </PageHead>
      <AccessGaps notices={data.accessGaps} />
      <Suspense fallback={<p className="empty">Loading the map…</p>}>
        <AppMap data={data.map} exports={Boolean(data.viewer?.exports)} graphLinks={!isOffline()} />
      </Suspense>
    </main>
  );
}

// A page that can't be shown still needs a way out.
function Stuck({ message }: { message: string }) {
  return (
    <main className="wrap">
      <div className="notice warn">{message}</div>
      {!isOffline() && <p><a href="/">Go to the start page</a></p>}
    </main>
  );
}

export function currentPage(): Page {
  const raw = isOffline() ? location.hash.replace(/^#/, '') : location.pathname.replace(/^\/ui\/?/, '').split('/')[0];
  return raw === 'app' || raw === 'map' ? raw : 'all';
}

type State =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; all?: AllData; app?: AppData };

export function App() {
  const [page, setPage] = useState<Page>(currentPage);
  const [state, setState] = useState<State>({ status: 'loading' });

  useEffect(() => {
    const onHash = () => setPage(currentPage());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const app = loadData('app').catch(e => (e instanceof NotSignedIn ? Promise.reject(e) : undefined));
    const all = loadData('all');
    Promise.all([all, app]).then(([a, b]) => {
      if (!cancelled) setState({ status: 'ready', all: a, app: b });
    }).catch(e => {
      if (cancelled) return;
      if (e instanceof NotSignedIn) { location.href = `/login?next=${encodeURIComponent(location.pathname)}`; return; }
      setState({ status: 'error', message: e.message === 'not-found' ? 'There is no report to show here yet.' : String(e.message || e) });
    });
    return () => { cancelled = true; };
  }, [page]);

  if (state.status === 'loading') return <main className="wrap"><p className="empty">Loading…</p></main>;
  if (state.status === 'error') return <Stuck message={state.message} />;
  const header = (state.all || state.app)!.header;
  const hasApp = Boolean(state.app);
  const shown: Page = (page === 'app' || page === 'map') && !hasApp ? 'all' : page;
  if (shown === 'all' && !state.all) {
    return <Stuck message="This audit has no Full inventory data." />;
  }
  return (
    <Shell header={header} active={shown} hasApp={hasApp} access={(shown === 'all' ? state.all : state.app)?.access}
           viewer={(state.all || state.app)?.viewer}>
      {shown === 'all' && <AllPage data={state.all!} />}
      {shown === 'app' && <AppPage data={state.app!} />}
      {shown === 'map' && <MapPage data={state.app!} />}
    </Shell>
  );
}
