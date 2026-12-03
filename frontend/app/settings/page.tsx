'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import {
  EmailAuthProvider,
  GoogleAuthProvider,
  reauthenticateWithCredential,
  reauthenticateWithPopup,
} from 'firebase/auth';
import { currentUser, logout } from '../../lib/auth';
import { fetchApi } from '../../lib/api';

type DeletionStatus = {
  status: string;
  stores: Record<string, string>;
  firebase_attempts: number;
  last_error_type: string | null;
};

async function responseJson(response: Response) {
  const body: unknown = await response.json();
  if (!response.ok) {
    const detail = typeof body === 'object' && body !== null && 'detail' in body
      ? String((body as { detail: unknown }).detail)
      : 'The deletion request could not be completed.';
    throw new Error(detail);
  }
  return body as Record<string, unknown>;
}

export default function Settings() {
  const [password, setPassword] = useState('');
  const [confirmation, setConfirmation] = useState('');
  const [receipt, setReceipt] = useState('');
  const [status, setStatus] = useState<DeletionStatus | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [providers, setProviders] = useState<string[]>([]);

  useEffect(() => {
    let active = true;
    const savedReceipt = window.sessionStorage.getItem('buddy.accountDeletionReceipt');
    if (savedReceipt) setReceipt(savedReceipt);
    void currentUser()
      .then((user) => { if (active) setProviders(user?.providerData.map((item) => item.providerId) || []); })
      .catch((loadError: unknown) => { if (active) setError(loadError instanceof Error ? loadError.message : 'Could not load your sign-in methods.'); });
    return () => { active = false; };
  }, []);

  async function retry(receiptValue: string) {
    const body = await responseJson(await fetchApi('/account/deletion/retry', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ receipt: receiptValue }),
    }, 'account.deletion.retry'));
    const nextStatus = body as unknown as DeletionStatus;
    setStatus(nextStatus);
    if (nextStatus.status === 'complete') window.sessionStorage.removeItem('buddy.accountDeletionReceipt');
  }

  async function requestDeletion(method: 'password' | 'google') {
    setBusy(true);
    setError('');
    try {
      const user = await currentUser();
      if (!user) throw new Error('Sign in again before deleting your account.');
      if (method === 'password') {
        if (!user.email || !password) throw new Error('Enter your account password to continue.');
        const credential = EmailAuthProvider.credential(user.email, password);
        await reauthenticateWithCredential(user, credential);
      } else {
        await reauthenticateWithPopup(user, new GoogleAuthProvider());
      }
      const token = await user.getIdToken(true);
      const randomBytes = new Uint8Array(32);
      window.crypto.getRandomValues(randomBytes);
      const newReceipt = btoa(String.fromCharCode(...randomBytes))
        .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
      setReceipt(newReceipt);
      window.sessionStorage.setItem('buddy.accountDeletionReceipt', newReceipt);
      const started = await responseJson(await fetchApi('/account/deletion', {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirmation, receipt: newReceipt }),
      }, 'account.deletion.start'));
      if (started.receipt !== newReceipt) throw new Error('The server did not confirm the deletion receipt.');
      setPassword('');
      await logout();

      try {
        const cleared = await responseJson(await fetchApi('/account/deletion/browser-cleared', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ receipt: newReceipt }),
        }, 'account.deletion.browser_cleared'));
        setStatus(cleared as unknown as DeletionStatus);
      } catch {
        setError('Deletion started. Browser sign-out completed, but its status could not be recorded. Keep the receipt below and retry.');
      }
      try {
        await retry(newReceipt);
      } catch {
        setError('Deletion is queued. Keep the receipt below and retry when the service is available.');
      }
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not start account deletion.');
    } finally {
      setBusy(false);
    }
  }

  async function checkStatus() {
    if (!receipt) return;
    setBusy(true);
    setError('');
    try {
      const body = await responseJson(await fetchApi('/account/deletion/status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ receipt }),
      }, 'account.deletion.status'));
      const nextStatus = body as unknown as DeletionStatus;
      setStatus(nextStatus);
      if (nextStatus.status === 'complete') window.sessionStorage.removeItem('buddy.accountDeletionReceipt');
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not check deletion status.');
    } finally {
      setBusy(false);
    }
  }

  async function retryDeletion() {
    if (!receipt) return;
    setBusy(true);
    setError('');
    try {
      await retry(receipt);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not retry deletion.');
    } finally {
      setBusy(false);
    }
  }

  const hasPassword = providers.includes('password');
  const hasGoogle = providers.includes('google.com');

  return (
    <main className="centerPage">
      <section className="authCard">
        <Link className="back" href="/chat?mode=account">← Back to chat</Link>
        <h1>Your settings</h1>
        <p>Control whether Buddy can automatically save suitable details from account conversations.</p>
        <Link className="primary" href="/memories">Review memory and consent settings</Link>
        <hr />
        <h2>Delete your account</h2>
        <p>This permanently removes your Buddy account data and starts retryable Firebase cleanup. Backups expire on their configured schedule; Gemini API calls are stateless and no Gemini-side conversation history is used.</p>
        {!receipt ? (
          <>
            <label>
              Type DELETE to confirm
              <input value={confirmation} onChange={(event) => setConfirmation(event.target.value)} autoComplete="off" />
            </label>
            {hasPassword && (
              <label>
                Re-enter your password
                <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" />
              </label>
            )}
            {hasPassword && <button className="primary" type="button" disabled={busy || confirmation !== 'DELETE' || !password} onClick={() => void requestDeletion('password')}>Reauthenticate and delete</button>}
            {hasGoogle && <button className="google" type="button" disabled={busy || confirmation !== 'DELETE'} onClick={() => void requestDeletion('google')}>Reauthenticate with Google and delete</button>}
            {!hasPassword && !hasGoogle && <p className="note">Sign in again using your account provider before requesting deletion.</p>}
          </>
        ) : (
          <>
            <p role="status">Deletion receipt (save it now; Buddy cannot recover it later):</p>
            <code>{receipt}</code>
            <p>Current status: {status?.status || 'queued'}</p>
            {status && <ul>{Object.entries(status.stores).map(([store, value]) => <li key={store}>{store}: {value}</li>)}</ul>}
            <div className="memoryActions">
              <button type="button" onClick={() => void checkStatus()} disabled={busy}>Check status</button>
              <button type="button" onClick={() => void retryDeletion()} disabled={busy || status?.status === 'complete'}>Retry pending steps</button>
            </div>
          </>
        )}
        {busy && <p role="status">Please wait…</p>}
        {error && <p role="alert" className="error">{error}</p>}
      </section>
    </main>
  );
}
