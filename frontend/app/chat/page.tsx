'use client';
import { FormEvent, type KeyboardEvent as ReactKeyboardEvent, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { useSearchParams, useRouter } from 'next/navigation';
import { Suspense } from 'react';
import Link from 'next/link';
import { BuddyLogo } from '../../components/BuddyLogo';
import { ArrowUp, Heart, Mic, Square, LogOut, Brain, ShieldCheck, Ellipsis } from 'lucide-react';
import { fetchApi, newRequestId } from '../../lib/api';
import { createSpeechSession, type SpeechRecognitionLike } from '../../lib/speechRecognition';
import { ProtectedRoute } from '../../components/auth/ProtectedRoute';
import { BuddyReply } from '../../components/chat/BuddyReply';
import { authClient } from '../../lib/auth';
import { useAuth } from '../../components/auth/AuthProvider';
import styles from './chat-controls.module.css';
import { LanguageToggle, useT } from '../../lib/i18n';
import { readChatStream } from '../../lib/chatStream';
import { SupportResources } from '../../components/chat/SupportResources';

type Msg = { id?: string; role: 'user' | 'assistant'; content: string; created_at?: string };
type Conversation = { id: string; title: string; updated_at: string };
type ReplyLanguageState = 'en' | 'hi' | 'hinglish' | 'not_en' | 'not_hi' | 'not_hinglish' | 'auto';
type SpeechInputLanguage = 'en' | 'hi';
type QuickChatTurn = { role: 'user' | 'assistant'; content: string };
type Category = 'user_profile' | 'relationships' | 'life_events' | 'preferences' | 'open_threads';
type MemorySuggestion = {
  content: string;
  category: Category;
  sensitive: boolean;
  replaces_memory_id: string | null;
  replaces_memory_content: string | null;
  requires_consent: boolean;
};
const categoryLabels: Record<Category, string> = {
  user_profile: 'Profile',
  relationships: 'Relationships',
  life_events: 'Life event',
  preferences: 'Preferences',
  open_threads: 'Open thread',
};
const QUICK_CHAT_CONTEXT_MAX_TURNS = 12;
const QUICK_CHAT_CONTEXT_MAX_CHARS = 6000;
const QUICK_CHAT_SUMMARY_MAX_CHARS = 2400;
const QUICK_CHAT_ACTIVE_TOPIC_MAX_CHARS = 1000;
const QUICK_CHAT_RECALL_MAX_EXCERPTS = 3;
const QUICK_CHAT_RECALL_MAX_CHARS = 1200;

function quickChatRecallTerms(message: string): string[] | null {
  const recallRequests = [
    /\b(?:what|who|when|where|how)\s+do\s+you\s+(?:remember|recall|know)\b/i,
    /\bwhat(?:['’]s|\s+is|\s+was)\s+my\b|\bwhat\s+did\s+i\s+(?:tell|say|mention)\b/i,
    /\b(?:remind me what i|what have i told you|what was i saying about)\b/i,
    /\b(?:you|u)\s+(?:remember|rememeber|remeber|rember|recall)\s+(?:my|our|what i|when i|that i)\b/i,
    /^my\s+(?:[\w'’-]+\s+){0,6}(?:name|birthday|age|job|address|nickname)\b/i,
    /\b(?:tumhe|aapko)\s+yaad\b|\byaad\s+hai\s+(?:maine|mera|meri|mere)\b/i,
    /\b(?:mere|meri|mera)\s+(?:.{1,100}\s+)?(?:naam|janamdin)\b/i,
    /(?:तुम्हें|आपको)\s+याद|(?:मेरे|मेरी|मेरा)\s+(?:.{1,100}\s+)?(?:नाम|जन्मदिन)/,
  ];
  if (!recallRequests.some((pattern) => pattern.test(message))) return null;

  const stopWords = new Set([
    'about', 'and', 'can', 'did', 'do', 'have', 'i', 'me', 'mention',
    'mentioned', 'my', 'of', 'recall', 'remember', 'remind', 'said', 'say',
    'tell', 'told', 'what', 'when', 'where', 'which', 'who', 'why', 'you',
    'rememeber', 'remeber', 'rember', 'tumhe', 'aapko', 'yaad', 'mere',
    'meri', 'mera', 'kya', 'hai', 'तुम्हें', 'आपको', 'याद', 'मेरे', 'मेरी', 'मेरा', 'क्या', 'है',
  ]);
  return quickChatRecallTokens(message)
    .filter((term) => !stopWords.has(term));
}

function quickChatRecallTokens(text: string): string[] {
  return (text.toLowerCase().replace(/[\u200b-\u200d\ufeff]/g, '').match(/[a-z]{3,}|[\u0900-\u097f]{2,}/g) || [])
    .map((term) => {
      if (/^(?:name[ds]?|naam|नाम)$/.test(term)) return 'name';
      if (/^(?:friends?|dost|दोस्त)$/.test(term)) return 'friend';
      if (/^(?:birthday|janamdin|जन्मदिन)$/.test(term)) return 'birthday';
      return term;
    });
}

function selectQuickChatRecallExcerpts(
  transcript: QuickChatTurn[],
  message: string,
  recentTurnCount: number,
): string[] {
  const terms = quickChatRecallTerms(message);
  if (!terms) return [];

  const olderTurns = transcript.slice(0, transcript.length - recentTurnCount);
  const candidates: { content: string; index: number; userIndex: number; score: number }[] = [];
  let userIndex = 0;
  olderTurns.forEach((turn, index) => {
    if (turn.role !== 'user') return;
    userIndex += 1;
    const content = turn.content.replace(/\s+/g, ' ').trim();
    const contentTerms = new Set(quickChatRecallTokens(content));
    const score = terms.reduce((total, term) => total + Number(contentTerms.has(term)), 0);
    if (content && (terms.length === 0 || score > 0)) {
      candidates.push({ content, index, userIndex, score });
    }
  });
  candidates.sort((left, right) => right.score - left.score || right.index - left.index);
  const selected = candidates
    .slice(0, QUICK_CHAT_RECALL_MAX_EXCERPTS)
    .sort((left, right) => left.index - right.index);

  let remainingChars = QUICK_CHAT_RECALL_MAX_CHARS;
  const excerpts: string[] = [];
  for (const candidate of selected) {
    if (remainingChars <= 0) break;
    const label = `User turn ${candidate.userIndex}: `;
    const excerpt = `${label}${candidate.content}`.slice(0, remainingChars);
    if (excerpt.length > label.length) excerpts.push(excerpt);
    remainingChars -= excerpt.length;
  }
  return excerpts;
}

function boundQuickChatHistory(turns: QuickChatTurn[]): QuickChatTurn[] {
  const bounded = turns.slice(-QUICK_CHAT_CONTEXT_MAX_TURNS);
  let totalChars = bounded.reduce((total, turn) => total + turn.content.length, 0);
  while (bounded.length && totalChars > QUICK_CHAT_CONTEXT_MAX_CHARS) {
    const removed = bounded.shift();
    totalChars -= removed?.content.length || 0;
  }
  return bounded;
}

function appendQuickContextSummary(
  currentSummary: string,
  archivedTurns: QuickChatTurn[],
): string {
  const lines = currentSummary ? currentSummary.split('\n') : [];
  for (const turn of archivedTurns) {
    const text = turn.content.replace(/\s+/g, ' ').trim();
    if (text) {
      const speaker = turn.role === 'user' ? 'User' : 'Buddy';
      lines.push(`${speaker}: ${text.slice(0, 130)}`);
    }
  }
  while (lines.join('\n').length > QUICK_CHAT_SUMMARY_MAX_CHARS) lines.shift();
  return lines.join('\n');
}

function isQuickChatTopicAnchor(text: string): boolean {
  return /\b(?:plan|planning|schedule|goal|deadline|study|exam|revision|project|work|relationship|feel|feeling|stressed|worried|talk|drink|break|week|day)\b|[\u0900-\u097f]/i.test(text);
}

function buildQuickActiveTopic(userText: string, assistantText: string): string {
  const userExcerpt = userText.replace(/\s+/g, ' ').trim().slice(0, 420);
  const assistantExcerpt = assistantText.replace(/\s+/g, ' ').trim().slice(0, 520);
  return `User: ${userExcerpt}\nBuddy: ${assistantExcerpt}`.slice(
    0,
    QUICK_CHAT_ACTIVE_TOPIC_MAX_CHARS,
  );
}

function ConversationList({ conversations, selectedId, busy, onSelect, onRename, onDelete }: {
  conversations: Conversation[];
  selectedId: string;
  busy: boolean;
  onSelect: (id: string) => void;
  onRename: (conversation: Conversation) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
}) {
  const t = useT();
  const [openId, setOpenId] = useState('');
  const menuId = useId();
  const actions = useRef<HTMLDivElement>(null);
  const focusLast = useRef(false);

  useLayoutEffect(() => {
    if (!openId) return;
    const items = actions.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)');
    if (items?.length) items[focusLast.current ? items.length - 1 : 0].focus();
  }, [openId]);

  useEffect(() => {
    if (!openId) return;
    function closeOutside(event: PointerEvent) {
      if (!actions.current?.contains(event.target as Node)) setOpenId('');
    }
    document.addEventListener('pointerdown', closeOutside);
    return () => document.removeEventListener('pointerdown', closeOutside);
  }, [openId]);

  function closeAndRestoreFocus() {
    actions.current?.querySelector('button')?.focus();
    setOpenId('');
  }

  function navigateMenu(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeAndRestoreFocus();
      return;
    }
    if (!(event.target instanceof HTMLElement) || event.target.getAttribute('role') !== 'menuitem') return;
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')];
    const index = items.findIndex((item) => item === document.activeElement);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
      : (index + items.length + (event.key === 'ArrowDown' ? 1 : -1)) % items.length;
    items[next]?.focus();
  }

  return (
    <div className={styles.conversationList} aria-label={t('Saved conversations')} role="group">
      {conversations.map((conversation) => {
        const selected = conversation.id === selectedId;
        const open = conversation.id === openId;
        return (
          <div key={conversation.id} className={`${styles.conversationRow} ${selected ? styles.selected : ''}`}>
            <button type="button" className={styles.conversationLink} aria-current={selected ? 'true' : undefined}
              title={conversation.title} onClick={(event) => {
                event.currentTarget.closest('details')?.removeAttribute('open');
                onSelect(conversation.id);
              }}>
              {conversation.title}
            </button>
            <div className={styles.rowActions} ref={open ? actions : undefined}
              onKeyDown={open ? navigateMenu : undefined}
              onBlur={(event) => {
                if (open && !event.currentTarget.contains(event.relatedTarget)) setOpenId('');
              }}>
              <button type="button" className={styles.actionToggle} aria-label={t('Actions for {title}', { title: conversation.title })}
                aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined}
                onClick={() => {
                  if (open) closeAndRestoreFocus();
                  else {
                    focusLast.current = false;
                    setOpenId(conversation.id);
                  }
                }}
                onKeyDown={(event) => {
                  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
                  event.preventDefault();
                  focusLast.current = event.key === 'ArrowUp';
                  if (open) {
                    const items = actions.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)');
                    if (items?.length) items[focusLast.current ? items.length - 1 : 0].focus();
                  } else setOpenId(conversation.id);
                }}>
                <Ellipsis size={18} aria-hidden="true" />
              </button>
              {open && (
                <div id={menuId} role="menu" aria-label={t('Actions for {title}', { title: conversation.title })}
                  className={styles.actionMenu}>
                  <button type="button" role="menuitem" tabIndex={-1} onClick={() => {
                    closeAndRestoreFocus();
                    void onRename(conversation);
                  }}>{t('Rename')}</button>
                  <button type="button" role="menuitem" tabIndex={-1} disabled={selected && busy} onClick={() => {
                    closeAndRestoreFocus();
                    void onDelete(conversation.id);
                  }}>{t('Delete')}</button>
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function ChatInner() {
  const t = useT();
  const [streamedReply, setStreamedReply] = useState('');
  const [helpOpen, setHelpOpen] = useState(false);
  const { displayName } = useAuth();
  const params = useSearchParams();
  const router = useRouter();
  const mode = params.get('mode') === 'account' ? 'account' : 'quick';
  const requestedConversationId = mode === 'account' ? (params.get('conversation_id') || '') : '';
  const [messages, setMessages] = useState<Msg[]>([]);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [conversationId, setConversationId] = useState('');
  const [loadedConversationId, setLoadedConversationId] = useState('');
  const [loadedMode, setLoadedMode] = useState<'account' | 'quick'>('quick');
  const [hasOlderMessages, setHasOlderMessages] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [savingSuggestion, setSavingSuggestion] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [rateLimit, setRateLimit] = useState<{ until: number; seconds: number } | null>(null);
  const [memoryNotice, setMemoryNotice] = useState('');
  const [persistenceNotice, setPersistenceNotice] = useState('');
  const [suggestions, setSuggestions] = useState<MemorySuggestion[]>([]);
  const [ready, setReady] = useState(mode === 'quick');
  const [recording, setRecording] = useState(false);
  const [speechInputLanguage, setSpeechInputLanguage] = useState<SpeechInputLanguage>('en');
  const [safety, setSafety] = useState(false);
  const creatingConversation = useRef(false);
  const deletingConversation = useRef(false);
  const conversationList = useRef(conversations);
  const busyRef = useRef(false);
  const draftRef = useRef('');
  const savedChatRetries = useRef(new Map<string, { text: string; requestId: string }>());
  const quickHistory = useRef<QuickChatTurn[]>([]);
  const quickArchivedTurnCount = useRef(0);
  const quickContextSummary = useRef('');
  const quickActiveTopic = useRef('');
  const quickReplyLanguage = useRef<ReplyLanguageState | null>(null);
  const savedReplyLanguages = useRef(new Map<string, ReplyLanguageState>());
  const quickContextMode = useRef(mode);
  const submissionGeneration = useRef(0);
  const locallyCreatedConversation = useRef('');
  const pageTypedCharacter = useRef(false);
  const composerForm = useRef<HTMLFormElement>(null);
  const messageInput = useRef<HTMLInputElement>(null);
  const activeConversation = useRef('');
  const bottom = useRef<HTMLDivElement>(null);
  const speechSession = useRef<ReturnType<typeof createSpeechSession> | null>(null);
  const currentConversation = conversations.find((item) => item.id === (requestedConversationId || conversationId));
  const openingRequestedConversation = mode === 'account' && (!ready || loadedConversationId !== requestedConversationId);
  const visibleMessages = mode !== loadedMode || openingRequestedConversation ? [] : messages;

  useLayoutEffect(() => {
    conversationList.current = conversations;
  }, [conversations]);

  function clearQuickChatContext() {
    quickHistory.current = [];
    quickArchivedTurnCount.current = 0;
    quickContextSummary.current = '';
    quickActiveTopic.current = '';
    quickReplyLanguage.current = null;
  }

  function cancelSpeechRecording(keepFinal = false) {
    speechSession.current?.cancel(keepFinal);
    speechSession.current = null;
  }

  function resetComposer() {
    submissionGeneration.current += 1;
    busyRef.current = false;
    setBusy(false);
    setLoadingOlder(false);
    setStreamedReply('');
    cancelSpeechRecording();
    updateDraft('');
    setError('');
    setRateLimit(null);
    setSuggestions([]);
    setSafety(false);
    setMemoryNotice('');
    setPersistenceNotice('');
  }

  useEffect(() => {
    if (quickContextMode.current !== mode) {
      quickContextMode.current = mode;
      clearQuickChatContext();
      resetComposer();
    } else if (activeConversation.current !== requestedConversationId) {
      resetComposer();
    }
    if (mode === 'account' && requestedConversationId && locallyCreatedConversation.current === requestedConversationId) {
      locallyCreatedConversation.current = '';
      return;
    }
    let active = true;
    const generation = submissionGeneration.current;
    const isCurrent = () => active && generation === submissionGeneration.current;
    activeConversation.current = requestedConversationId;
    if (mode !== 'account') {
      setConversations([]);
      setConversationId('');
      setLoadedConversationId('');
      setMessages([]);
      setSuggestions([]);
      setLoadedMode('quick');
      setReady(true);
      return () => { active = false; };
    }
    setReady(false);
    setError('');
    setMessages([]);
    setSuggestions([]);
    setHasOlderMessages(false);
    (async () => {
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (!isCurrent()) return;
        if (!session) { router.replace('/login'); return; }
        const headers = { Authorization: `Bearer ${session.access_token}` };
        const listResponse = await fetchApi('/conversations', { headers }, 'chat.load_conversations');
        if (!listResponse.ok) {
          const details = await listResponse.json().catch(() => ({}));
          throw new Error(details.detail || 'Could not load your conversations. Please refresh and try again.');
        }
        const savedConversations: Conversation[] = await listResponse.json();
        if (!isCurrent()) return;
        setConversations(savedConversations);
        const selectedId = requestedConversationId || savedConversations[0]?.id || '';
        if (!selectedId) {
          setConversationId('');
          setMessages([]);
          setLoadedConversationId('');
          setLoadedMode('account');
          setReady(true);
          return;
        }
        if (!requestedConversationId) {
          router.replace(`/chat?mode=account&conversation_id=${encodeURIComponent(selectedId)}`);
        }
        const historyResponse = await fetchApi(`/conversations/${selectedId}/messages?limit=40`, { headers }, 'chat.load_messages');
        if (!historyResponse.ok) {
          const details = await historyResponse.json().catch(() => ({}));
          const statusText = historyResponse.status === 404
            ? 'This conversation was deleted or no longer exists.'
            : historyResponse.status === 403
              ? 'You do not have access to this conversation.'
              : details.detail || 'Could not open this conversation. Please try again.';
          throw new Error(statusText);
        }
        const history: Msg[] = await historyResponse.json();
        if (isCurrent() && activeConversation.current === selectedId) {
          const replyLanguage = historyResponse.headers.get('X-Buddy-Reply-Language-State') as ReplyLanguageState | null;
          if (replyLanguage) savedReplyLanguages.current.set(selectedId, replyLanguage);
          else savedReplyLanguages.current.delete(selectedId);
          setConversationId(selectedId);
          setLoadedConversationId(selectedId);
          setLoadedMode('account');
          setMessages(history);
          setHasOlderMessages(history.length === 40);
        }
      } catch (requestError) {
        if (isCurrent()) {
          setConversationId('');
          setLoadedConversationId(requestedConversationId);
          setLoadedMode('account');
          setMessages([]);
          setError(requestError instanceof Error ? requestError.message : 'Could not open this conversation.');
        }
      } finally {
        if (isCurrent()) setReady(true);
      }
    })();
    return () => { active = false; };
  }, [mode, requestedConversationId, router]);

  useEffect(() => {
    const onPageHide = () => cancelSpeechRecording();
    window.addEventListener('pagehide', onPageHide);
    return () => {
      submissionGeneration.current += 1;
      window.removeEventListener('pagehide', onPageHide);
      const session = speechSession.current;
      speechSession.current = null;
      session?.cancel();
    };
  }, []);

  function updateDraft(value: string | ((current: string) => string)) {
    const next = typeof value === 'function' ? value(draftRef.current) : value;
    draftRef.current = next;
    setDraft(next);
  }

  useLayoutEffect(() => {
    if (ready && window.matchMedia('(min-width: 751px)').matches) {
      messageInput.current?.focus({ preventScroll: true });
    }
  }, [ready, mode, loadedConversationId]);

  useEffect(() => {
    function focusComposerForPageTyping(event: KeyboardEvent) {
      const target = event.target;
      if (
        !ready
        || event.key.length !== 1
        || event.ctrlKey
        || event.metaKey
        || event.altKey
        || event.isComposing
        || !(target === document.body || target === document.documentElement)
      ) return;
      event.preventDefault();
      pageTypedCharacter.current = true;
      messageInput.current?.focus({ preventScroll: true });
      updateDraft((current) => current + event.key);
    }
    document.addEventListener('keydown', focusComposerForPageTyping);
    return () => document.removeEventListener('keydown', focusComposerForPageTyping);
  }, [ready]);

  useLayoutEffect(() => {
    if (!pageTypedCharacter.current) return;
    messageInput.current?.setSelectionRange(draft.length, draft.length);
    pageTypedCharacter.current = false;
  }, [draft]);

  useEffect(() => { bottom.current?.scrollIntoView({ behavior: 'smooth' }); }, [messages, busy, suggestions]);

  useEffect(() => {
    if (!rateLimit) return;
    const timer = window.setTimeout(() => {
      const seconds = Math.ceil((rateLimit.until - Date.now()) / 1000);
      setRateLimit(seconds > 0 ? { until: rateLimit.until, seconds } : null);
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [rateLimit]);

  async function send() {
    const text = draftRef.current.trim();
    if (!text || busyRef.current || !ready) return;
    const restoreFocus = Boolean(composerForm.current?.contains(document.activeElement));
    const generation = submissionGeneration.current;
    const isCurrent = () => generation === submissionGeneration.current;
    const quickTurns = mode === 'quick' ? boundQuickChatHistory(quickHistory.current) : [];
    const quickRecallExcerpts = mode === 'quick'
      ? selectQuickChatRecallExcerpts(quickHistory.current, text, quickTurns.length)
      : [];
    const contextSummary = mode === 'quick' ? quickContextSummary.current : '';
    const activeTopic = mode === 'quick' ? quickActiveTopic.current : '';
    cancelSpeechRecording();
    updateDraft('');
    busyRef.current = true;
    setBusy(true);
    let targetConversationId = conversationId;
    let next: Msg[] | null = null;
    const previousMessages = messages;
    try {
      if (mode === 'account' && !targetConversationId) {
        const created = await createConversation();
        if (!isCurrent()) return;
        if (!created) {
          restoreFailedSubmission(text);
          return;
        }
        targetConversationId = created.id;
      }
      next = [...previousMessages, { role: 'user', content: text }];
      if (mode !== 'account' || activeConversation.current === targetConversationId) setMessages(next);
      setError('');
      setMemoryNotice('');
      setPersistenceNotice('');
      setSuggestions([]);
      let token = '';
      if (mode === 'account') {
        const { data: { session } } = await authClient().auth.getSession();
        if (!isCurrent()) return;
        if (!session) {
          restoreFailedSubmission(text);
          if (mode !== 'account' || activeConversation.current === targetConversationId) setMessages(previousMessages);
          setError('Your sign-in has expired. Sign in again, then send your message.');
          router.push('/login');
          return;
        }
        token = session.access_token;
      }
      const retry = mode === 'account' ? savedChatRetries.current.get(targetConversationId) : undefined;
      const requestId = retry?.text === text ? retry.requestId : newRequestId();
      if (mode === 'account') savedChatRetries.current.set(targetConversationId, { text, requestId });
      const response = await fetchApi('/chat', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/x-ndjson, application/json',
          'X-Request-ID': requestId,
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          mode,
          message: text,
          request_id: requestId,
          reply_language_state: mode === 'quick'
            ? quickReplyLanguage.current
            : targetConversationId ? savedReplyLanguages.current.get(targetConversationId) : undefined,
          ...(mode === 'account'
            ? { conversation_id: targetConversationId }
            : {
                quick_history: quickTurns,
                quick_context_summary: contextSummary,
                quick_active_topic: activeTopic,
                quick_recall_excerpts: quickRecallExcerpts,
              }),
        }),
      }, 'chat.send');
      const retrySeconds = Number(response.headers.get('Retry-After'));
      if (isCurrent() && response.status === 429 && Number.isSafeInteger(retrySeconds) && retrySeconds > 0) {
        restoreFailedSubmission(text);
        if (mode !== 'account' || activeConversation.current === targetConversationId) {
          setMessages(previousMessages);
        }
        setRateLimit({ until: Date.now() + retrySeconds * 1000, seconds: retrySeconds });
        return;
      }
      const streamed = response.ok && response.headers.get('Content-Type')?.includes('application/x-ndjson');
      const body = streamed
        ? await readChatStream(response, (partial) => {
            if (isCurrent() && (mode !== 'account' || activeConversation.current === targetConversationId)) setStreamedReply(partial);
          })
        : await response.json();
      if (response.ok && mode === 'account' && savedChatRetries.current.get(targetConversationId)?.requestId === requestId) {
        savedChatRetries.current.delete(targetConversationId);
      }
      if (!isCurrent()) return;
      if (!response.ok) throw new Error(body.detail || 'Could not send message.');
      setRateLimit(null);
      const updatedMessages = [...next, { role: 'assistant' as const, content: body.reply }];
      if (mode === 'quick') {
        if ('reply_language_state' in body) quickReplyLanguage.current = body.reply_language_state;
        const nextTranscript: QuickChatTurn[] = [
          ...quickHistory.current,
          { role: 'user', content: text },
          { role: 'assistant', content: body.reply },
        ];
        const nextRecentTurns = boundQuickChatHistory(nextTranscript);
        const nextArchivedTurnCount = nextTranscript.length - nextRecentTurns.length;
        const newlyArchived = nextTranscript.slice(
          quickArchivedTurnCount.current,
          nextArchivedTurnCount,
        );
        quickContextSummary.current = appendQuickContextSummary(
          quickContextSummary.current,
          newlyArchived,
        );
        quickArchivedTurnCount.current = nextArchivedTurnCount;
        quickHistory.current = nextTranscript;
        if (isQuickChatTopicAnchor(text)) {
          quickActiveTopic.current = buildQuickActiveTopic(text, body.reply);
        }
      }
      if (mode !== 'account' || activeConversation.current === targetConversationId) setMessages(updatedMessages);
      if (mode === 'account' && targetConversationId && body.reply_language_state) {
        savedReplyLanguages.current.set(targetConversationId, body.reply_language_state);
      }
      if (mode === 'account' && body.conversation) {
        const updatedConversation = body.conversation as Conversation;
        setConversations((current) => [updatedConversation, ...current.filter((item) => item.id !== updatedConversation.id)]);
      }
      if (mode !== 'account' || activeConversation.current === targetConversationId) {
        setSafety(Boolean(body.safety_notice));
        setMemoryNotice(body.memory_notice || '');
        setPersistenceNotice(body.persistence_notice || '');
        setSuggestions(body.memory_suggestions || []);
      }
    } catch (requestError) {
      if (!isCurrent()) return;
      restoreFailedSubmission(text);
      if (mode !== 'account' || activeConversation.current === targetConversationId) {
        setError(requestError instanceof Error ? requestError.message : 'Something went wrong.');
        if (next) setMessages(previousMessages);
      }
    } finally {
      if (isCurrent()) {
        setStreamedReply('');
        busyRef.current = false;
        setBusy(false);
        if (restoreFocus && composerForm.current?.contains(document.activeElement)) {
          messageInput.current?.focus({ preventScroll: true });
        }
      }
    }
  }

  function restoreFailedSubmission(text: string) {
    updateDraft((current) => {
      const currentText = current.trim();
      if (!currentText || currentText === text || currentText.startsWith(`${text} `)) {
        return currentText || text;
      }
      return `${text} ${currentText}`;
    });
  }

  function selectConversation(id: string) {
      if (!id || id === requestedConversationId) return;
      resetComposer();
      activeConversation.current = id;
      setReady(false);
      setMessages([]);
      setConversationId(id);
      setLoadedConversationId('');
      router.push(`/chat?mode=account&conversation_id=${encodeURIComponent(id)}`);
  }

  async function createConversation(): Promise<Conversation | null> {
      if (creatingConversation.current) return null;
      const generation = submissionGeneration.current;
      cancelSpeechRecording(true);
      creatingConversation.current = true;
      setError('');
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (generation !== submissionGeneration.current) return null;
        if (!session) { router.push('/login'); return null; }
        const response = await fetchApi('/conversations', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` },
          body: JSON.stringify({ title: 'New conversation' }),
        }, 'chat.create_conversation');
        if (!response.ok) throw new Error('Could not create a conversation.');
        const conversation: Conversation = await response.json();
        if (generation !== submissionGeneration.current) return null;
        setConversations((current) => [conversation, ...current]);
        setConversationId(conversation.id);
        setLoadedConversationId(conversation.id);
        setLoadedMode('account');
        activeConversation.current = conversation.id;
        locallyCreatedConversation.current = conversation.id;
        setMessages([]);
        setSuggestions([]);
        setHasOlderMessages(false);
        setReady(true);
        router.push(`/chat?mode=account&conversation_id=${encodeURIComponent(conversation.id)}`);
        return conversation;
      } catch (requestError) {
        if (generation === submissionGeneration.current) {
          setError(requestError instanceof Error ? requestError.message : 'Could not create conversation.');
        }
        return null;
      } finally {
        creatingConversation.current = false;
      }
  }

  async function startNewSavedChat() {
    if (creatingConversation.current) return;
    resetComposer();
    const generation = submissionGeneration.current;
    setReady(false);
    setMessages([]);
    const created = await createConversation();
    if (!created && generation === submissionGeneration.current) {
      setMessages(messages);
      setReady(true);
    }
  }

  async function renameConversation(conversation: Conversation) {
      const title = window.prompt(t('Conversation name'), conversation.title)?.trim();
      if (!title || title === conversation.title) return;
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (!session) { router.push('/login'); return; }
        const response = await fetchApi(`/conversations/${conversation.id}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` },
          body: JSON.stringify({ title }),
        }, 'chat.rename_conversation');
        if (!response.ok) throw new Error('Could not rename this conversation.');
        const updated: Conversation = await response.json();
        setConversations((current) => current.map((item) => item.id === updated.id ? updated : item));
      } catch (requestError) {
        setError(requestError instanceof Error ? requestError.message : 'Could not rename conversation.');
      }
  }

  async function deleteConversation(targetId: string) {
      if (deletingConversation.current || (activeConversation.current === targetId && busyRef.current)) return;
      if (!window.confirm(t('Delete this conversation and all messages in it? Saved facts on What Buddy remembers will remain.'))) return;
      deletingConversation.current = true;
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (!session) { router.push('/login'); return; }
        const response = await fetchApi(`/conversations/${targetId}`, {
          method: 'DELETE',
          headers: { Authorization: `Bearer ${session.access_token}` },
        }, 'chat.delete_conversation');
        if (!response.ok) throw new Error('Could not delete this conversation.');
        savedChatRetries.current.delete(targetId);
        const remaining = conversationList.current.filter((item) => item.id !== targetId);
        setConversations((current) => current.filter((item) => item.id !== targetId));
        if (activeConversation.current !== targetId) return;
        cancelSpeechRecording(true);
        setConversationId('');
        setMessages([]);
        setLoadedConversationId('');
        if (remaining[0]) selectConversation(remaining[0].id);
        else {
          activeConversation.current = '';
          router.replace('/chat?mode=account');
        }
      } catch (requestError) {
        setError(requestError instanceof Error ? requestError.message : 'Could not delete conversation.');
      } finally {
        deletingConversation.current = false;
      }
  }

  async function loadOlderMessages() {
      if (!conversationId || !messages[0]?.created_at || loadingOlder) return;
      const generation = submissionGeneration.current;
      setLoadingOlder(true);
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (generation !== submissionGeneration.current) return;
        if (!session) { router.push('/login'); return; }
        const before = encodeURIComponent(messages[0].created_at);
        const response = await fetchApi(`/conversations/${conversationId}/messages?limit=40&before=${before}`, {
          headers: { Authorization: `Bearer ${session.access_token}` },
        }, 'chat.load_older_messages');
        if (!response.ok) throw new Error('Could not load older messages.');
        const older: Msg[] = await response.json();
        if (generation === submissionGeneration.current && activeConversation.current === conversationId) {
          setMessages((current) => [...older, ...current]);
          setHasOlderMessages(older.length === 40);
        }
      } catch (requestError) {
        if (generation === submissionGeneration.current) {
          setError(requestError instanceof Error ? requestError.message : 'Could not load older messages.');
        }
      } finally {
        if (generation === submissionGeneration.current) setLoadingOlder(false);
    }
  }

  async function saveSuggestion(suggestion: MemorySuggestion, index: number) {
    if (savingSuggestion !== null) return;
    setSavingSuggestion(index);
    setError('');
    try {
      const { data: { session } } = await authClient().auth.getSession();
      if (!session) {
        router.push('/login');
        return;
      }
      const response = await fetchApi('/memories', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({
          content: suggestion.content,
          category: suggestion.category,
          sensitive: suggestion.requires_consent || suggestion.sensitive,
          consent: suggestion.requires_consent || suggestion.sensitive,
          retention_days: 90,
          replaces_memory_id: suggestion.replaces_memory_id,
        }),
      }, 'memory.save_suggestion');
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || 'Could not save this memory.');
      setSuggestions((current) => current.filter((_, itemIndex) => itemIndex !== index));
      setMemoryNotice(suggestion.replaces_memory_id ? 'Memory corrected and updated.' : 'Memory saved for 90 days.');
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Could not save this memory.');
    } finally {
      setSavingSuggestion(null);
    }
  }

  function mic() {
    if (speechSession.current?.listening) {
      speechSession.current.stop();
      return;
    }
    const browser = window as unknown as {
      SpeechRecognition?: new () => SpeechRecognitionLike;
      webkitSpeechRecognition?: new () => SpeechRecognitionLike;
    };
    const Recognition = browser.SpeechRecognition || browser.webkitSpeechRecognition;
    if (!Recognition) {
      setError('Voice input is not available in this browser. You can type instead.');
      return;
    }

    cancelSpeechRecording(true);
    setError('');
    const session = createSpeechSession({
      createRecognition: () => new Recognition(),
      language: speechInputLanguage === 'hi' ? 'hi-IN' : 'en-IN',
      originalDraft: draftRef.current,
      onDraft: updateDraft,
      onListeningChange: (active) => {
        if (speechSession.current === session) setRecording(active);
      },
      onError: setError,
    });
    speechSession.current = session;
    session.start();
  }

  async function logout() {
    cancelSpeechRecording();
    savedChatRetries.current.clear();
    await authClient().auth.signOut();
    router.push('/');
  }

  function dismissSuggestion(index: number) {
    setSuggestions((current) => current.filter((_, itemIndex) => itemIndex !== index));
  }

  function startNewQuickChat() {
    resetComposer();
    clearQuickChatContext();
    setMessages([]);
  }

  const savedChatList = (
    <ConversationList conversations={conversations} selectedId={requestedConversationId || conversationId}
      busy={busy} onSelect={selectConversation} onRename={renameConversation} onDelete={deleteConversation} />
  );

  return (
    <main className="chatShell">
      <aside className="sidebar">
        <BuddyLogo />
        <div className="sideMenu">
          {mode === 'account' ? (
            <>
              <button type="button" className={styles.newConversation} onClick={() => void startNewSavedChat()}>{t('+ New conversation')}</button>
              {savedChatList}
            </>
          ) : (
            <>
              <button
                type="button"
                className={styles.newConversation}
                onClick={startNewQuickChat}
              >
                {t('+ New Chat')}
              </button>
              <div className="sideActive">{t('Conversation')}</div>
            </>
          )}
          {mode === 'account' && <Link href="/memories"><Brain size={17} /> {t('What Buddy remembers')}</Link>}
        </div>
        <div className="sideBottom">
          {mode === 'account' && <span className={styles.accountName}>{displayName || t('Your account')}</span>}
          <span><ShieldCheck size={16} /> {t('AI companion · Internal test')}</span>
          {mode === 'account'
            ? <button onClick={logout}><LogOut size={16} /> {t('Sign out')}</button>
            : <Link href="/login">{t('Get your own Buddy →')}</Link>}
        </div>
      </aside>
      <section className="chatMain">
        <header className="chatHeader">
          <BuddyLogo compact />
          <div className="chatTitle">
            <strong>{mode === 'account' ? (currentConversation?.title || t('Your Buddy')) : 'Buddy'}</strong>
            <span>{mode === 'quick' ? t('Quick chat · Not saved') : t('Your Buddy · Account memory')}</span>
          </div>
          <div className="headerLinks">
            <button type="button" className="helpToggle" aria-expanded={safety || helpOpen} onClick={() => setHelpOpen((open) => !open)}>{t('Get help')}</button>
            <LanguageToggle />
            {mode === 'account' && <Link href="/memories">{t('Memories')}</Link>}
            <Link href="/">{t('Home')}</Link>
          </div>
        </header>
        {mode === 'account' && (
          <div className={styles.mobileConversationControls}>
            <details className={styles.mobileConversationList}>
              <summary>{t('Conversations')}</summary>
              {conversations.length ? savedChatList : <p>{t('No conversations yet')}</p>}
            </details>
            <button className={styles.newConversation} type="button" onClick={() => void startNewSavedChat()}>{t('+ New')}</button>
          </div>
        )}
        <div className="messageArea">
          <div className="conversation">
            {openingRequestedConversation && <div className="welcome"><p>{t('Opening conversation…')}</p></div>}
            {mode === 'account' && ready && !conversationId && !requestedConversationId && conversations.length === 0 && messages.length === 0 && (
              <div className="welcome">
                <div className="welcomeIcon"><Heart size={28} /></div>
                <h1>{t('Start a conversation.')}</h1>
                <p>{t('Your chats will appear here after your first message.')}</p>
                <span>{t('No empty conversation is saved when you refresh this page.')}</span>
              </div>
            )}
            {mode === 'account' && !openingRequestedConversation && hasOlderMessages && (
              <button type="button" className={styles.loadOlder} disabled={loadingOlder} onClick={() => void loadOlderMessages()}>
                {loadingOlder ? t('Loading…') : t('Load older messages')}
              </button>
            )}
            {!openingRequestedConversation && visibleMessages.length === 0 && !(mode === 'account' && ready && !conversationId && !requestedConversationId && conversations.length === 0) && (
              <div className="welcome">
                <div className="welcomeIcon"><Heart size={28} /></div>
                <h1>{t("Hey, I'm Buddy.")}</h1>
                <p>{t("I'm here to listen. What's on your mind today?")}</p>
                <span>{t("I'm an AI companion, not a therapist.")}</span>
              </div>
            )}
            {visibleMessages.map((message, index) => (
              <div key={index} className={'bubble ' + (message.role === 'user' ? 'mine' : 'theirs')}>
                {message.role === 'user' ? message.content : <BuddyReply text={message.content} />}
              </div>
            ))}
            {mode === 'account' && requestedConversationId && error && ready && !conversationId && (
              <button type="button" className={styles.newConversation} onClick={() => void startNewSavedChat()}>
                {t('Start a new conversation')}
              </button>
            )}
            {busy && (streamedReply
              ? <div className="bubble theirs" aria-live="polite"><BuddyReply text={streamedReply} /></div>
              : <div className="bubble theirs typing">{t('Buddy is thinking…')}</div>)}
            {(safety || helpOpen) && <SupportResources />}
            {suggestions.map((suggestion, index) => (
              <section className="memorySuggestion" key={`${suggestion.content}-${index}`} aria-label={t('Memory suggestion')}>
                <strong>{suggestion.replaces_memory_id ? t('Update an existing memory?') : t('Remember this?')}</strong>
                <p>{suggestion.content}</p>
                <small>{t(categoryLabels[suggestion.category])}{suggestion.sensitive ? ` · ${t('Sensitive detail')}` : ''}</small>
                {suggestion.replaces_memory_content && (
                  <p className="oldMemory">{t('Currently:')} {suggestion.replaces_memory_content}</p>
                )}
                {suggestion.requires_consent && (
                  <p className="consentNotice">{t('This may be sensitive. Choose the consent button only if you explicitly agree to save it.')}</p>
                )}
                <div className="memoryActions">
                  <button type="button" disabled={savingSuggestion !== null} onClick={() => void saveSuggestion(suggestion, index)}>
                    {savingSuggestion === index
                      ? t('Saving…')
                      : suggestion.requires_consent
                        ? t('I consent — save for 90 days')
                        : suggestion.replaces_memory_id
                          ? t('Replace old detail')
                          : t('Save for 90 days')}
                  </button>
                  <button type="button" disabled={savingSuggestion !== null} onClick={() => dismissSuggestion(index)}>{t("Don't save")}</button>
                </div>
              </section>
            ))}
            <div ref={bottom} />
          </div>
        </div>
        <div className="composerArea">
          {rateLimit && (
            <div className="error chatError" role="timer">
              {t('Try again in {seconds} seconds', { seconds: rateLimit.seconds })}
            </div>
          )}
          {error && <div className="error chatError" role="alert">{t(error)}</div>}
          {persistenceNotice && <div className="error chatError" role="alert">{t(persistenceNotice)}</div>}
          {memoryNotice && <div className="memoryNotice" role="status">{t(memoryNotice)}</div>}
          <form ref={composerForm} className="composer" onSubmit={(event: FormEvent<HTMLFormElement>) => { event.preventDefault(); void send(); }}>
            <select
              className={styles.voiceLanguage}
              aria-label={t('Voice input language')}
              value={speechInputLanguage}
              onChange={(event) => setSpeechInputLanguage(event.target.value === 'hi' ? 'hi' : 'en')}
              disabled={recording}
            >
              <option value="en">English</option>
              <option value="hi">Hindi</option>
            </select>
            <button type="button" className={'mic ' + (recording ? 'active' : '')} onClick={mic} aria-label={recording ? t('Stop voice input') : t('Start voice input')}>
              {recording ? <Square size={19} /> : <Mic size={19} />}
            </button>
            <input
              ref={messageInput}
              aria-label={t('Your message')}
              value={draft}
              onChange={(event) => updateDraft(event.target.value)}
              placeholder={t('Message Buddy…')}
              maxLength={5000}
              disabled={!ready}
            />
            <button className="send" type="submit" disabled={!draft.trim() || busy || !ready} aria-label={t('Send message')}><ArrowUp size={20} /></button>
          </form>
          <div className="composerFoot">{t('Buddy can make mistakes. For emergencies, contact local services.')}</div>
        </div>
      </section>
    </main>
  );
}

function ChatGate() {
  // Quick Chat stays anonymous. Account chat needs a signed-in, email-verified user,
  // otherwise show the verification screen instead of a raw 403 from the API.
  const accountMode = useSearchParams().get('mode') === 'account';
  return accountMode ? <ProtectedRoute><ChatInner /></ProtectedRoute> : <ChatInner />;
}

export default function Chat() {
  return <Suspense fallback={<div className="centerPage">Loading Buddy…</div>}><ChatGate /></Suspense>;
}
