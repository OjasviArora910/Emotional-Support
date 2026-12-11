'use client';
import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { fetchApi } from '../../lib/api';
import { authClient } from '../../lib/auth';
import { ProtectedRoute } from '../../components/auth/ProtectedRoute';
import { LanguageToggle, useT } from '../../lib/i18n';

type Category = 'user_profile' | 'relationships' | 'life_events' | 'preferences' | 'open_threads';
type Memory = {
  id: string;
  content: string;
  category: Category;
  sensitive: boolean;
  status: 'active' | 'resolved';
  resolved_at: string | null;
  last_checkin_at: string | null;
  source?: 'learned_from_chat' | 'manual';
  source_reason: string;
  retention_days: number | null;
  expires_at: string | null;
};
const categories: { value: Category; label: string }[] = [
  { value: 'user_profile', label: 'User profile' },
  { value: 'relationships', label: 'Relationships' },
  { value: 'life_events', label: 'Life events' },
  { value: 'preferences', label: 'Preferences' },
  { value: 'open_threads', label: 'Open threads' },
];

function MemoriesContent() {
  const router = useRouter();
  const t = useT();
  const [memories, setMemories] = useState<Memory[]>([]);
  const [editing, setEditing] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState('');
  const [editCategory, setEditCategory] = useState<Category>('preferences');
  const [editSensitive, setEditSensitive] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [automaticEnabled, setAutomaticEnabled] = useState(false);
  const [settingsBusy, setSettingsBusy] = useState(false);

  const request = useCallback(async (path: string, init: RequestInit = {}) => {
    const { data: { session } } = await authClient().auth.getSession();
    if (!session) {
      router.push('/login');
      throw new Error('Please sign in to manage memories.');
    }
    const method = (init.method || 'GET').toUpperCase();
    const operation = path === '/memory-settings'
      ? `memory.settings.${method.toLowerCase()}`
      : path === '/memories'
        ? (method === 'DELETE' ? 'memory.delete_all' : 'memory.load')
        : method === 'PATCH' ? 'memory.retention'
          : method === 'DELETE' ? 'memory.delete'
            : method === 'PUT' ? 'memory.update' : 'memory.action';
    const response = await fetchApi(path, {
      ...init,
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${session.access_token}`,
        ...init.headers,
      },
    }, operation);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'Request failed.');
    return data;
  }, [router]);

  const refresh = useCallback(async () => {
    setError('');
    try {
      setMemories(await request('/memories'));
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load memories.');
    }
  }, [request]);

  useEffect(() => {
    void refresh();
    void request('/memory-settings').then((settings) => {
      setAutomaticEnabled(settings.automatic_enabled);
    }).catch((requestError) => {
      setError(requestError instanceof Error ? requestError.message : 'Could not load memory settings.');
    });
  }, [refresh, request]);

  async function toggleAutomaticMemory(enabled: boolean) {
    setSettingsBusy(true);
    setError('');
    try {
      const settings = await request('/memory-settings', {
        method: 'PUT',
        body: JSON.stringify({ automatic_enabled: enabled }),
      });
      setAutomaticEnabled(settings.automatic_enabled);
      setNotice(enabled ? 'Automatic memory is enabled.' : 'Automatic memory is disabled.');
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not update memory settings.');
    } finally {
      setSettingsBusy(false);
    }
  }

  function startEdit(memory: Memory) {
    setEditing(memory.id);
    setEditDraft(memory.content);
    setEditCategory(memory.category);
    setEditSensitive(memory.sensitive);
    setError('');
    setNotice('');
  }

  async function saveEdit(memory: Memory) {
    if (!editDraft.trim() || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await request(`/memories/${memory.id}`, {
        method: 'PUT',
        body: JSON.stringify({
          content: editDraft.trim(),
          category: editCategory,
          sensitive: editSensitive,
          consent: editSensitive,
        }),
      });
      setEditing(null);
      setNotice('Correction saved. Buddy will use the updated detail.');
      await refresh();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not update this memory.');
    } finally {
      setBusy(false);
    }
  }

  async function changeRetention(memory: Memory, value: string) {
    setError('');
    try {
      await request(`/memories/${memory.id}/retention`, {
        method: 'PATCH',
        body: JSON.stringify({ retention_days: value === 'never' ? null : Number(value) }),
      });
      setNotice('Retention setting updated.');
      await refresh();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not update retention.');
    }
  }

  async function remove(memory: Memory) {
    if (!window.confirm(t('Delete this saved fact from Buddy’s memory? Your conversation messages will remain.'))) return;
    setError('');
    try {
      await request(`/memories/${memory.id}`, { method: 'DELETE' });
      setMemories((current) => current.filter((item) => item.id !== memory.id));
      setNotice('Memory permanently deleted.');
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not delete memory.');
    }
  }

  async function removeAll() {
    if (!memories.length || !window.confirm(t('Permanently delete all saved facts? Conversation messages will remain.'))) return;
    setError('');
    try {
      await request('/memories', { method: 'DELETE' });
      setMemories([]);
      setNotice('All saved memories were permanently deleted.');
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not delete saved memories.');
    }
  }

  return (
    <main className="centerPage">
      <div className="memoryCard">
        <Link className="back" href="/chat?mode=account">{t('← Back to chat')}</Link> <LanguageToggle />
        <h1>{t('What Buddy remembers')}</h1>
        <p>{t('Review details Buddy learned from your chats, correct anything, or remove it.')}</p>
        <button type="button" className="deleteMemory" disabled={!memories.length || busy} onClick={() => void removeAll()}>
          {t('Delete all saved facts')}
        </button>
        <div className="info">{t('When enabled, Buddy can learn useful details from your account chats and use relevant saved facts or older chat excerpts in a new reply. Turning it off stops saving and both kinds of recall. Sensitive details are excluded. Deleting a saved fact also blocks recall from its source chat.')}</div>
        <label className="memoryToggle">
          <input
            type="checkbox"
            checked={automaticEnabled}
            disabled={settingsBusy}
            onChange={(event) => void toggleAutomaticMemory(event.target.checked)}
          />
          {t('Enable learning, saved-memory recall, and relevant past-chat context')}
        </label>
        {error && <p className="error" role="alert">{t(error)}</p>}
        {notice && <p className="success" role="status">{t(notice)}</p>}
        <div className="memoryList">
          {memories.length === 0 ? <p>{t('No memories saved yet.')}</p> : memories.map((memory) => (
            <article className="memoryItem memoryItemCard" key={memory.id}>
              {editing === memory.id ? (
                <div className="memoryEdit">
                  <textarea value={editDraft} maxLength={500} onChange={(event) => setEditDraft(event.target.value)} aria-label={t('Correct memory')} />
                  <select value={editCategory} onChange={(event) => setEditCategory(event.target.value as Category)} aria-label={t('Correction category')}>
                    {categories.map((item) => <option value={item.value} key={item.value}>{t(item.label)}</option>)}
                  </select>
                  <label className="consentLabel">
                    <input type="checkbox" checked={editSensitive} onChange={(event) => setEditSensitive(event.target.checked)} />
                    {t('Sensitive; I explicitly consent to saving this')}
                  </label>
                  <div className="memoryActions">
                    <button type="button" onClick={() => void saveEdit(memory)} disabled={busy}>{t('Save correction')}</button>
                    <button type="button" onClick={() => setEditing(null)}>{t('Cancel')}</button>
                  </div>
                </div>
              ) : (
                <>
                  <div className="memoryContent">
                    <span>{memory.content}</span>
                    <small>{memory.source === 'learned_from_chat' ? t('Learned from chat') : t('Added by you')} · {t(categories.find((item) => item.value === memory.category)?.label || '')}{memory.sensitive ? ` · ${t('Sensitive')}` : ''} · {memory.status === 'resolved' ? t('Resolved') : t('Active')}</small>
                    <small>{t('Why saved:')} {t(memory.source_reason)}</small>
                    {memory.last_checkin_at && <small>{t('Last check-in:')} {new Date(memory.last_checkin_at).toLocaleDateString()}</small>}
                  </div>
                  <label className="retentionLabel">
                    {t('Keep')}
                    <select value={memory.retention_days === null ? 'never' : String(memory.retention_days)} onChange={(event) => void changeRetention(memory, event.target.value)} aria-label={t('Retention for {title}', { title: memory.content })}>
                      <option value="30">{t('30 days')}</option>
                      <option value="90">{t('90 days')}</option>
                      <option value="365">{t('1 year')}</option>
                      <option value="never">{t('Until I delete it')}</option>
                    </select>
                  </label>
                  <div className="memoryActions">
                    <button type="button" onClick={() => startEdit(memory)}>{t('Correct')}</button>
                    <button type="button" className="deleteMemory" onClick={() => void remove(memory)}>{t('Delete')}</button>
                  </div>
                </>
              )}
            </article>
          ))}
        </div>
      </div>
    </main>
  );
}

export default function Memories() {
  return <ProtectedRoute><MemoriesContent /></ProtectedRoute>;
}
