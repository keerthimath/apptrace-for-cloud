import { useCallback, useEffect, useRef, useState } from 'react';
import { copyText } from '../util/clipboard';

interface Share { id: string; subscription: string; app: string; last4: string; created: string }
interface Access { shares: Share[]; subscriptions: { name: string; app: string }[] }
interface Reply { status: string; message?: string; share?: Share; password?: string }

const appLabel = (app: string) => (app ? <> <small>({app})</small></> : null);

// Owner only: share a subscription with viewers (one password each, shown once) or revoke it. The server checks the
// owner password on every change; the same dialog as on the Home page (src/dashboard_ui.py).
export function ViewerAccess({ onClose }: { onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [access, setAccess] = useState<Access | null>(null);
  const [picked, setPicked] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<{ share: Share; password: string } | null>(null);
  const [copyLabel, setCopyLabel] = useState('Copy');

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/viewers', { credentials: 'same-origin' });
      if (!r.ok) throw new Error(String(r.status));
      setAccess(await r.json());
    } catch { setError('Could not load viewer access.'); }
  }, []);

  useEffect(() => {
    if (!ref.current?.open) ref.current?.showModal();
    void load();
  }, [load]);

  const subscription = picked || access?.subscriptions[0]?.name || '';
  const shared = new Set(access?.shares.map(s => s.subscription));

  const send = async (body: Record<string, string>): Promise<Reply | null> => {
    setError('');
    setBusy(true);
    try {
      const r = await fetch('/api/viewers', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, password }),
      });
      const d: Reply = await r.json();
      if (d.status !== 'success') { setError(d.message || 'That did not work.'); return null; }
      await load();
      return d;
    } catch {
      setError('Could not reach the server.');
      return null;
    } finally { setBusy(false); }
  };

  const generate = async () => {
    const d = await send({ action: 'share', subscription });
    if (d?.share && d.password) { setCreated({ share: d.share, password: d.password }); setCopyLabel('Copy'); }
  };
  const revoke = async (id: string) => {
    if (!confirm('Revoke this password? Anyone using it is signed out.')) return;
    if (await send({ action: 'revoke', id })) setCreated(null);
  };

  return (
    <dialog id="viewerDialog" ref={ref} aria-labelledby="viewerTitle" onClose={onClose}>
      <form onSubmit={e => e.preventDefault()}>
        <h2 id="viewerTitle">Viewer access</h2>
        <p className="hint">Each shared subscription has its own viewer password, which only views that subscription. Changes need your owner password.</p>
        <input type="password" aria-label="Your owner password" placeholder="Your owner password" autoFocus
               autoComplete="current-password" autoCapitalize="off" autoCorrect="off" spellCheck={false}
               value={password} onChange={e => setPassword(e.target.value)} />
        {error && <p className="notice bad" role="alert" style={{ margin: 0 }}>{error}</p>}
        <div className="share">
          <b>Shared</b>
          <div className="share-list">
            {access?.shares.map(s => (
              <div className="share-row" key={s.id}>
                <span>{s.subscription}{appLabel(s.app)}</span><code>••••{s.last4}</code><small>{s.created}</small>
                <button type="button" className="btn danger" aria-label={`Revoke ${s.subscription}`} disabled={busy}
                        onClick={() => void revoke(s.id)}>Revoke</button>
              </div>
            ))}
            {access?.shares.length === 0 && <p className="hint">Nothing shared yet: only you can sign in.</p>}
          </div>
        </div>
        <div className="share">
          <b>Share a subscription</b>
          <div className="share-new">
            <select aria-label="Subscription to share" value={subscription} onChange={e => setPicked(e.target.value)}>
              {access?.subscriptions.map(s => (
                <option key={s.name} value={s.name}>{s.name + (s.app ? ` (${s.app})` : '') + (shared.has(s.name) ? ' · replace password' : '')}</option>
              ))}
            </select>
            <button type="button" className="btn primary" disabled={busy || !subscription} onClick={() => void generate()}>Generate password</button>
          </div>
          {created && (
            <div>
              <p className="hint">Password for {created.share.subscription}{appLabel(created.share.app)}. It is shown only now: copy it and pass it on. Any earlier password for this subscription no longer works.</p>
              <div className="newpw">
                <code>{created.password}</code>
                <button type="button" className="btn" onClick={e => { void copyText(created.password, e.currentTarget).then(setCopyLabel); }}>{copyLabel}</button>
              </div>
            </div>
          )}
        </div>
        <div className="actions"><button type="button" className="btn" onClick={() => ref.current?.close()}>Close</button></div>
      </form>
    </dialog>
  );
}
