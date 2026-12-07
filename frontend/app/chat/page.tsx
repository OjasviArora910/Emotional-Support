'use client';
import { FormEvent, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useSearchParams, useRouter } from 'next/navigation';
import { Suspense } from 'react';
import Link from 'next/link';
import { ArrowUp, Heart, Mic, Square, LogOut, Brain, ShieldCheck } from 'lucide-react';
import { fetchApi, newRequestId } from '../../lib/api';
import { composeSpeechDraft, splitSpeechResults, type SpeechRecognitionResultLike } from '../../lib/speechRecognition';
import { ProtectedRoute } from '../../components/auth/ProtectedRoute';
import { authClient } from '../../lib/auth';
import { useAuth } from '../../components/auth/AuthProvider';
import styles from './chat-controls.module.css';

type Msg = { id?: string; role: 'user' | 'assistant'; content: string; created_at?: string };
type Conversation = { id: string; title: string; updated_at: string };
type QuickChatLanguage = 'en' | 'hi' | 'hinglish';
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
type SpeechRecognitionLike = {
  lang: string;
  interimResults: boolean;
  onresult: ((event: { results: ArrayLike<SpeechRecognitionResultLike> }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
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
  const recallRequest = /\b(?:what|who|when|where|how)\s+do\s+you\s+(?:remember|recall|know)\b|\bwhat(?:'s|\s+is|\s+was)\s+my\b|\bwhat\s+did\s+i\s+(?:tell|say|mention)\b|\b(?:remind me what i|what have i told you|what was i saying about)\b|\bdo you (?:remember|recall)\s+what i\s+(?:told|said|mentioned)\b/i;
  if (!recallRequest.test(message)) return null;

  const stopWords = new Set([
    'about', 'and', 'can', 'did', 'do', 'have', 'i', 'me', 'mention',
    'mentioned', 'my', 'of', 'recall', 'remember', 'remind', 'said', 'say',
    'tell', 'told', 'what', 'when', 'where', 'which', 'who', 'why', 'you',
  ]);
  return (message.toLowerCase().match(/[a-z\u0900-\u097f]{3,}/g) || [])
    .filter((term) => !stopWords.has(term));
}

function selectQuickChatRecallExcerpts(
  transcript: QuickChatTurn[],
  message: string,
): string[] {
  const terms = quickChatRecallTerms(message);
  if (!terms) return [];

  const olderTurns = transcript.slice(0, Math.max(0, transcript.length - QUICK_CHAT_CONTEXT_MAX_TURNS));
  const candidates: { content: string; index: number; userIndex: number; score: number }[] = [];
  let userIndex = 0;
  olderTurns.forEach((turn, index) => {
    if (turn.role !== 'user') return;
    userIndex += 1;
    const content = turn.content.replace(/\s+/g, ' ').trim();
    const contentTerms = new Set(content.toLowerCase().match(/[a-z\u0900-\u097f]{3,}/g) || []);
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

function detectQuickChatLanguagePreference(text: string): QuickChatLanguage | null {
  const lower = text.toLowerCase();
  if (
    /\b(?:reply|respond|answer|speak|talk)(?:\s+to me)?\s+(?:in|using)\s+hinglish\b|\buse\s+hinglish\b|\bhinglish\s+mein\s+(?:reply|jawab|baat|bol)/i.test(text)
    || /हिंग्लिश\s+में\s+(?:जवाब|बात|बोल)/.test(text)
  ) return 'hinglish';
  if (
    /\b(?:reply|respond|answer|speak|talk)(?:\s+to me)?\s+(?:in|using)\s+hindi\b|\buse\s+hindi\b|\bhindi\s+mein\s+(?:reply|jawab|baat|bol)/i.test(text)
    || /हिंदी\s+में\s+(?:जवाब|बात|बोल)/.test(text)
  ) return 'hi';
  if (
    /\b(?:reply|respond|answer|speak|talk)(?:\s+to me)?\s+(?:in|using)\s+english\b|\buse\s+english\b|\benglish\s+mein\s+(?:reply|jawab|baat|bol)/i.test(text)
    || /अंग्रेज़ी\s+में\s+(?:जवाब|बात|बोल)/.test(text)
    || /अंग्रेजी\s+में\s+(?:जवाब|बात|बोल)/.test(text)
  ) return 'en';
  if (lower === 'english') return 'en';
  if (lower === 'hindi') return 'hi';
  if (lower === 'hinglish') return 'hinglish';
  return null;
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

function ChatInner() {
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
  const [memoryNotice, setMemoryNotice] = useState('');
  const [persistenceNotice, setPersistenceNotice] = useState('');
  const [suggestions, setSuggestions] = useState<MemorySuggestion[]>([]);
  const [ready, setReady] = useState(mode === 'quick');
  const [recording, setRecording] = useState(false);
  const [speechInputLanguage, setSpeechInputLanguage] = useState<SpeechInputLanguage>('en');
  const [safety, setSafety] = useState(false);
  const creatingConversation = useRef(false);
  const busyRef = useRef(false);
  const draftRef = useRef('');
  const quickHistory = useRef<QuickChatTurn[]>([]);
  const quickArchivedTurnCount = useRef(0);
  const quickContextSummary = useRef('');
  const quickActiveTopic = useRef('');
  const quickLanguagePreference = useRef<QuickChatLanguage | null>(null);
  const quickContextMode = useRef(mode);
  const quickContextGeneration = useRef(0);
  const pageTypedCharacter = useRef(false);
  const composerForm = useRef<HTMLFormElement>(null);
  const messageInput = useRef<HTMLInputElement>(null);
  const activeConversation = useRef('');
  const bottom = useRef<HTMLDivElement>(null);
  const recognition = useRef<SpeechRecognitionLike | null>(null);
  const speechRecordingGeneration = useRef(0);
  const recordingBaseDraft = useRef('');
  const finalizedSpeechTranscript = useRef('');
  const currentConversation = conversations.find((item) => item.id === (requestedConversationId || conversationId));
  const openingRequestedConversation = mode === 'account' && (!ready || loadedConversationId !== requestedConversationId);
  const visibleMessages = mode !== loadedMode || openingRequestedConversation ? [] : messages;

  function clearQuickChatContext() {
    quickHistory.current = [];
    quickArchivedTurnCount.current = 0;
    quickContextSummary.current = '';
    quickActiveTopic.current = '';
    quickLanguagePreference.current = null;
  }

  function invalidateSpeechRecording() {
    speechRecordingGeneration.current += 1;
    const activeRecognition = recognition.current;
    recognition.current = null;
    recordingBaseDraft.current = '';
    finalizedSpeechTranscript.current = '';
    setRecording(false);
    activeRecognition?.stop();
  }

  function resetSpeechRecording() {
    if (recognition.current) {
      updateDraft(composeSpeechDraft(
        recordingBaseDraft.current,
        finalizedSpeechTranscript.current,
      ));
    }
    invalidateSpeechRecording();
  }

  useEffect(() => {
    let active = true;
    resetSpeechRecording();
    if (quickContextMode.current !== mode) {
      quickContextMode.current = mode;
      quickContextGeneration.current += 1;
      clearQuickChatContext();
    }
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
        if (!session) { router.replace('/login'); return; }
        const headers = { Authorization: `Bearer ${session.access_token}` };
        const listResponse = await fetchApi('/conversations', { headers }, 'chat.load_conversations');
        if (!listResponse.ok) {
          const details = await listResponse.json().catch(() => ({}));
          throw new Error(details.detail || 'Could not load your conversations. Please refresh and try again.');
        }
        const savedConversations: Conversation[] = await listResponse.json();
        if (!active) return;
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
        if (active && activeConversation.current === selectedId) {
          setConversationId(selectedId);
          setLoadedConversationId(selectedId);
          setLoadedMode('account');
          setMessages(history);
          setHasOlderMessages(history.length === 40);
        }
      } catch (requestError) {
        if (active) {
          setConversationId('');
          setLoadedConversationId(requestedConversationId);
          setLoadedMode('account');
          setMessages([]);
          setError(requestError instanceof Error ? requestError.message : 'Could not open this conversation.');
        }
      } finally {
        if (active) setReady(true);
      }
    })();
    return () => { active = false; };
  }, [mode, requestedConversationId, router]);

  useEffect(() => () => {
    speechRecordingGeneration.current += 1;
    const activeRecognition = recognition.current;
    recognition.current = null;
    recordingBaseDraft.current = '';
    finalizedSpeechTranscript.current = '';
    activeRecognition?.stop();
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

  async function send() {
    const text = draftRef.current.trim();
    if (!text || busyRef.current || !ready) return;
    const restoreFocus = Boolean(composerForm.current?.contains(document.activeElement));
    const contextGeneration = quickContextGeneration.current;
    const quickTurns = mode === 'quick' ? boundQuickChatHistory(quickHistory.current) : [];
    const quickRecallExcerpts = mode === 'quick'
      ? selectQuickChatRecallExcerpts(quickHistory.current, text)
      : [];
    const contextSummary = mode === 'quick' ? quickContextSummary.current : '';
    const activeTopic = mode === 'quick' ? quickActiveTopic.current : '';
    if (mode === 'quick') {
      const requestedLanguage = detectQuickChatLanguagePreference(text);
      if (requestedLanguage) quickLanguagePreference.current = requestedLanguage;
    }
    invalidateSpeechRecording();
    updateDraft('');
    busyRef.current = true;
    setBusy(true);
    let targetConversationId = conversationId;
    let next: Msg[] | null = null;
    const previousMessages = messages;
    try {
      if (mode === 'account' && !targetConversationId) {
        const created = await createConversation();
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
        if (!session) {
          restoreFailedSubmission(text);
          if (mode !== 'account' || activeConversation.current === targetConversationId) setMessages(previousMessages);
          setError('Your sign-in has expired. Sign in again, then send your message.');
          router.push('/login');
          return;
        }
        token = session.access_token;
      }
      const requestId = newRequestId();
      const response = await fetchApi('/chat', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Request-ID': requestId,
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          mode,
          message: text,
          request_id: requestId,
          ...(mode === 'account'
            ? { conversation_id: targetConversationId }
            : {
                quick_history: quickTurns,
                quick_context_summary: contextSummary,
                quick_active_topic: activeTopic,
                quick_recall_excerpts: quickRecallExcerpts,
                language_preference: quickLanguagePreference.current,
              }),
        }),
      }, 'chat.send');
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || 'Could not send message.');
      const updatedMessages = [...next, { role: 'assistant' as const, content: body.reply }];
      if (mode === 'quick' && contextGeneration === quickContextGeneration.current) {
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
      restoreFailedSubmission(text);
      if (mode !== 'account' || activeConversation.current === targetConversationId) {
        setError(requestError instanceof Error ? requestError.message : 'Something went wrong.');
        if (next) setMessages(previousMessages);
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
      if (restoreFocus && composerForm.current?.contains(document.activeElement)) {
        messageInput.current?.focus({ preventScroll: true });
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
      resetSpeechRecording();
      activeConversation.current = id;
      setReady(false);
      setMessages([]);
      setError('');
      setConversationId(id);
      setLoadedConversationId('');
      router.push(`/chat?mode=account&conversation_id=${encodeURIComponent(id)}`);
  }

  async function createConversation(): Promise<Conversation | null> {
      if (creatingConversation.current) return null;
      resetSpeechRecording();
      creatingConversation.current = true;
      setError('');
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (!session) { router.push('/login'); return null; }
        const response = await fetchApi('/conversations', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` },
          body: JSON.stringify({ title: 'New conversation' }),
        }, 'chat.create_conversation');
        if (!response.ok) throw new Error('Could not create a conversation.');
        const conversation: Conversation = await response.json();
        setConversations((current) => [conversation, ...current]);
        setConversationId(conversation.id);
        setLoadedConversationId(conversation.id);
        activeConversation.current = conversation.id;
        setMessages([]);
        setSuggestions([]);
        setHasOlderMessages(false);
        setReady(true);
        router.push(`/chat?mode=account&conversation_id=${encodeURIComponent(conversation.id)}`);
        return conversation;
      } catch (requestError) {
        setError(requestError instanceof Error ? requestError.message : 'Could not create conversation.');
        return null;
      } finally {
        creatingConversation.current = false;
      }
  }

  async function renameConversation() {
      const conversation = conversations.find((item) => item.id === conversationId);
      if (!conversation) return;
      const title = window.prompt('Conversation name', conversation.title)?.trim();
      if (!title || title === conversation.title) return;
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (!session) { router.push('/login'); return; }
        const response = await fetchApi(`/conversations/${conversationId}`, {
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

  async function deleteConversation() {
      if (!conversationId || !window.confirm('Delete this conversation and all messages in it? Saved facts on What Buddy remembers will remain.')) return;
      const targetId = conversationId;
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (!session) { router.push('/login'); return; }
        const response = await fetchApi(`/conversations/${targetId}`, {
          method: 'DELETE',
          headers: { Authorization: `Bearer ${session.access_token}` },
        }, 'chat.delete_conversation');
        if (!response.ok) throw new Error('Could not delete this conversation.');
        const remaining = conversations.filter((item) => item.id !== targetId);
        setConversations(remaining);
        if (activeConversation.current !== targetId) return;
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
      }
  }

  async function loadOlderMessages() {
      if (!conversationId || !messages[0]?.created_at || loadingOlder) return;
      setLoadingOlder(true);
      try {
        const { data: { session } } = await authClient().auth.getSession();
        if (!session) { router.push('/login'); return; }
        const before = encodeURIComponent(messages[0].created_at);
        const response = await fetchApi(`/conversations/${conversationId}/messages?limit=40&before=${before}`, {
          headers: { Authorization: `Bearer ${session.access_token}` },
        }, 'chat.load_older_messages');
        if (!response.ok) throw new Error('Could not load older messages.');
        const older: Msg[] = await response.json();
        if (activeConversation.current === conversationId) {
          setMessages((current) => [...older, ...current]);
          setHasOlderMessages(older.length === 40);
        }
      } catch (requestError) {
        setError(requestError instanceof Error ? requestError.message : 'Could not load older messages.');
      } finally {
        setLoadingOlder(false);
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
    if (recording) {
      recognition.current?.stop();
      return;
    }
    const w = window as unknown as {
      SpeechRecognition?: new () => SpeechRecognitionLike;
      webkitSpeechRecognition?: new () => SpeechRecognitionLike;
    };
    const Constructor = w.SpeechRecognition || w.webkitSpeechRecognition;
    if (!Constructor) {
      setError('Voice input is not available in this browser. You can type instead.');
      return;
    }
    resetSpeechRecording();
    recordingBaseDraft.current = draftRef.current;
    const generation = speechRecordingGeneration.current;
    const rec = new Constructor();
    recognition.current = rec;
    rec.lang = speechInputLanguage === 'hi' ? 'hi-IN' : 'en-IN';
    rec.interimResults = true;
    rec.onresult = (event) => {
      if (generation !== speechRecordingGeneration.current) return;
      const transcript = splitSpeechResults(event.results);
      finalizedSpeechTranscript.current = transcript.finalized;
      updateDraft(composeSpeechDraft(
        recordingBaseDraft.current,
        transcript.finalized,
        transcript.interim,
      ));
    };
    rec.onerror = (event) => {
      if (generation === speechRecordingGeneration.current) {
        setError('Microphone: ' + event.error);
      }
    };
    rec.onend = () => {
      if (generation !== speechRecordingGeneration.current) return;
      updateDraft(composeSpeechDraft(
        recordingBaseDraft.current,
        finalizedSpeechTranscript.current,
      ));
      recognition.current = null;
      recordingBaseDraft.current = '';
      finalizedSpeechTranscript.current = '';
      speechRecordingGeneration.current += 1;
      setRecording(false);
    };
    try {
      rec.start();
      setRecording(true);
    } catch {
      recognition.current = null;
      speechRecordingGeneration.current += 1;
      recordingBaseDraft.current = '';
      finalizedSpeechTranscript.current = '';
      setRecording(false);
      setError('Could not start microphone.');
    }
  }

  async function logout() {
    await authClient().auth.signOut();
    router.push('/');
  }

  function dismissSuggestion(index: number) {
    setSuggestions((current) => current.filter((_, itemIndex) => itemIndex !== index));
  }

  function startNewQuickChat() {
    quickContextGeneration.current += 1;
    clearQuickChatContext();
    resetSpeechRecording();
    setMessages([]);
    setSuggestions([]);
    setSafety(false);
    setMemoryNotice('');
    setPersistenceNotice('');
    setError('');
    updateDraft('');
  }

  return (
    <main className="chatShell">
      <aside className="sidebar">
        <Link className="brand" href="/"><span className="brandmark"><Heart size={19} /></span> buddy<span className="branddot">.</span></Link>
        <div className="sideMenu">
          {mode === 'account' ? (
            <>
              <button type="button" className={styles.newConversation} onClick={() => void createConversation()}>+ New conversation</button>
              <div className={styles.conversationList}>
                {conversations.map((conversation) => (
                  <button
                    type="button"
                    key={conversation.id}
                    className={`${styles.conversationLink} ${conversation.id === (requestedConversationId || conversationId) ? styles.selected : ''}`}
                    onClick={() => void selectConversation(conversation.id)}
                    title={conversation.title}
                  >
                    {conversation.title}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <>
              <button
                type="button"
                className={styles.newConversation}
                disabled={busy}
                onClick={startNewQuickChat}
              >
                + New Chat
              </button>
              <div className="sideActive">Conversation</div>
            </>
          )}
          {mode === 'account' && <Link href="/memories"><Brain size={17} /> What Buddy remembers</Link>}
        </div>
        <div className="sideBottom">
          {mode === 'account' && <span className={styles.accountName}>{displayName || 'Your account'}</span>}
          <span><ShieldCheck size={16} /> AI companion · Internal test</span>
          {mode === 'account'
            ? <button onClick={logout}><LogOut size={16} /> Sign out</button>
            : <Link href="/login">Get your own Buddy →</Link>}
        </div>
      </aside>
      <section className="chatMain">
        <header className="chatHeader">
          <div className="mobileBrand">buddy<span className="branddot">.</span></div>
          <div className="chatTitle">
            <strong>{mode === 'account' ? (currentConversation?.title || 'Your Buddy') : 'Buddy'}</strong>
            <span>{mode === 'quick' ? 'Quick chat · Not saved' : 'Your Buddy · Account memory'}</span>
          </div>
          <div className="headerLinks">
            {mode === 'account' && (
              <>
                <button className={styles.headerAction} type="button" disabled={!conversationId || !ready} onClick={() => void renameConversation()}>Rename</button>
                <button className={styles.headerAction} type="button" disabled={!conversationId || !ready || busy} onClick={() => void deleteConversation()}>Delete</button>
                <Link href="/memories">Memories</Link>
              </>
            )}
            <Link href="/">Home</Link>
          </div>
        </header>
        {mode === 'account' && (
          <div className={styles.mobileConversationControls}>
            <select
              value={requestedConversationId || conversationId}
              onChange={(event) => void selectConversation(event.target.value)}
              aria-label="Select conversation"
            >
              {!conversations.length && <option value="">No conversations yet</option>}
              {conversations.map((conversation) => (
                <option key={conversation.id} value={conversation.id}>{conversation.title}</option>
              ))}
            </select>
            <button type="button" onClick={() => void createConversation()}>+ New</button>
          </div>
        )}
        <div className="messageArea">
          <div className="conversation">
            {openingRequestedConversation && <div className="welcome"><p>Opening conversation…</p></div>}
            {mode === 'account' && ready && !conversationId && !requestedConversationId && conversations.length === 0 && messages.length === 0 && (
              <div className="welcome">
                <div className="welcomeIcon"><Heart size={28} /></div>
                <h1>Start a conversation.</h1>
                <p>Your chats will appear here after your first message.</p>
                <span>No empty conversation is saved when you refresh this page.</span>
              </div>
            )}
            {mode === 'account' && !openingRequestedConversation && hasOlderMessages && (
              <button type="button" className={styles.loadOlder} disabled={loadingOlder} onClick={() => void loadOlderMessages()}>
                {loadingOlder ? 'Loading…' : 'Load older messages'}
              </button>
            )}
            {!openingRequestedConversation && visibleMessages.length === 0 && !(mode === 'account' && ready && !conversationId && !requestedConversationId && conversations.length === 0) && (
              <div className="welcome">
                <div className="welcomeIcon"><Heart size={28} /></div>
                <h1>Hey, I&apos;m Buddy.</h1>
                <p>I&apos;m here to listen. What&apos;s on your mind today?</p>
                <span>I&apos;m an AI companion, not a therapist.</span>
              </div>
            )}
            {visibleMessages.map((message, index) => (
              <div key={index} className={'bubble ' + (message.role === 'user' ? 'mine' : 'theirs')}>{message.content}</div>
            ))}
            {mode === 'account' && requestedConversationId && error && ready && !conversationId && (
              <button type="button" className={styles.newConversation} onClick={() => void createConversation()}>
                Start a new conversation
              </button>
            )}
            {busy && <div className="bubble theirs typing">Buddy is thinking…</div>}
            {safety && <div className="safety">If you&apos;re in immediate danger, contact local emergency services or a trusted person. In India: 112 · Tele-MANAS: 14416. Numbers must be verified before a public launch.</div>}
            {suggestions.map((suggestion, index) => (
              <section className="memorySuggestion" key={`${suggestion.content}-${index}`} aria-label="Memory suggestion">
                <strong>{suggestion.replaces_memory_id ? 'Update an existing memory?' : 'Remember this?'}</strong>
                <p>{suggestion.content}</p>
                <small>{categoryLabels[suggestion.category]}{suggestion.sensitive ? ' · Sensitive detail' : ''}</small>
                {suggestion.replaces_memory_content && (
                  <p className="oldMemory">Currently: {suggestion.replaces_memory_content}</p>
                )}
                {suggestion.requires_consent && (
                  <p className="consentNotice">This may be sensitive. Choose the consent button only if you explicitly agree to save it.</p>
                )}
                <div className="memoryActions">
                  <button type="button" disabled={savingSuggestion !== null} onClick={() => void saveSuggestion(suggestion, index)}>
                    {savingSuggestion === index
                      ? 'Saving…'
                      : suggestion.requires_consent
                        ? 'I consent — save for 90 days'
                        : suggestion.replaces_memory_id
                          ? 'Replace old detail'
                          : 'Save for 90 days'}
                  </button>
                  <button type="button" disabled={savingSuggestion !== null} onClick={() => dismissSuggestion(index)}>Don&apos;t save</button>
                </div>
              </section>
            ))}
            <div ref={bottom} />
          </div>
        </div>
        <div className="composerArea">
          {error && <div className="error chatError" role="alert">{error}</div>}
          {persistenceNotice && <div className="error chatError" role="alert">{persistenceNotice}</div>}
          {memoryNotice && <div className="memoryNotice" role="status">{memoryNotice}</div>}
          <form ref={composerForm} className="composer" onSubmit={(event: FormEvent<HTMLFormElement>) => { event.preventDefault(); void send(); }}>
            <select
              className={styles.voiceLanguage}
              aria-label="Voice input language"
              value={speechInputLanguage}
              onChange={(event) => setSpeechInputLanguage(event.target.value === 'hi' ? 'hi' : 'en')}
              disabled={recording}
            >
              <option value="en">English</option>
              <option value="hi">Hindi</option>
            </select>
            <button type="button" className={'mic ' + (recording ? 'active' : '')} onClick={mic} aria-label={recording ? 'Stop voice input' : 'Start voice input'}>
              {recording ? <Square size={19} /> : <Mic size={19} />}
            </button>
            <input
              ref={messageInput}
              aria-label="Your message"
              value={draft}
              onChange={(event) => updateDraft(event.target.value)}
              placeholder="Message Buddy…"
              maxLength={5000}
              disabled={!ready}
            />
            <button className="send" type="submit" disabled={!draft.trim() || busy || !ready} aria-label="Send message"><ArrowUp size={20} /></button>
          </form>
          <div className="composerFoot">Buddy can make mistakes. For emergencies, contact local services.</div>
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
