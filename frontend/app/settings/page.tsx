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
  const [lookupReceipt, setLookupReceipt] = useState('');
  const [copied, setCopied] = useState(false);
  const [signedOut, setSignedOut] = useState(false);
  const [status, setStatus] = useState<DeletionStatus | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [providers, setProviders] = useState<string[]>([]);

  useEffect(() => {
    let active = true;
    try {
      window.sessionStorage.removeItem('buddy.accountDeletionReceipt');
    } catch {
      // Older versions used session storage, which the browser may disable.
    }
    void currentUser()
      .then((user) => { if (active) setProviders(user?.providerData.map((item) => item.providerId) || []); })
      .catch((loadError: unknown) => { if (active) setError(loadError instanceof Error ? loadError.message : 'Could not load your sign-in methods.'); });
    return () => { active = false; };
  }, []);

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
      const started = await responseJson(await fetchApi('/account/deletion', {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirmation }),
      }, 'account.deletion.start'));
      if (typeof started.receipt !== 'string' || !started.receipt) throw new Error('The server did not return a deletion receipt.');
      setReceipt(started.receipt);
      setStatus(started as unknown as DeletionStatus);
      setPassword('');
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not start account deletion.');
    } finally {
      setBusy(false);
    }
  }

  async function checkStatus() {
    const receiptValue = receipt || lookupReceipt.trim();
    if (!receiptValue) return;
    setBusy(true);
    setError('');
    setStatus(null);
    try {
      const body = await responseJson(await fetchApi('/account/deletion/status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ receipt: receiptValue }),
      }, 'account.deletion.status'));
      const nextStatus = body as unknown as DeletionStatus;
      setStatus(nextStatus);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not check deletion status.');
    } finally {
      setBusy(false);
    }
  }

  async function signOutAfterSaving() {
    setBusy(true);
    setError('');
    try {
      await logout();
      setSignedOut(true);
    } catch {
      setError('Could not sign out of this browser. You can try signing out again.');
    } finally {
      setBusy(false);
    }
  }

  async function copyReceipt() {
    try {
      await navigator.clipboard.writeText(receipt);
      setCopied(true);
    } catch {
      setError('Could not copy the receipt. Select and save it manually.');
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
            <p role="status">Save this receipt before signing out. You can use it to check status for 30 days.</p>
            <code style={{ overflowWrap: 'anywhere' }}>{receipt}</code>
            <div className="memoryActions">
              <button type="button" onClick={() => void copyReceipt()}>{copied ? 'Copy again' : 'Copy receipt'}</button>
              {!signedOut && <button type="button" onClick={() => void signOutAfterSaving()} disabled={busy}>Sign out of this browser</button>}
            </div>
            {copied && <p role="status">Receipt copied.</p>}
            {signedOut && <p role="status">Signed out of this browser.</p>}
          </>
        )}
        <h2>Check deletion status</h2>
        {!receipt && (
          <label>
            Deletion receipt
            <input value={lookupReceipt} onChange={(event) => setLookupReceipt(event.target.value)} autoComplete="off" spellCheck={false} maxLength={64} />
          </label>
        )}
        <div className="memoryActions">
          <button type="button" onClick={() => void checkStatus()} disabled={busy || !(receipt || lookupReceipt.trim())}>Check status</button>
        </div>
        {status && <p role="status">Current status: {status.status}</p>}
        {status && <ul>{Object.entries(status.stores).map(([store, value]) => <li key={store}>{store}: {value}</li>)}</ul>}
        {busy && <p role="status">Please wait…</p>}
        {error && <p role="alert" className="error">{error}</p>}
      </section>
    </main>
  );
}
