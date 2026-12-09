export type SpeechRecognitionResultLike = ArrayLike<{ transcript: string }> & {
  isFinal: boolean;
};

export type SpeechTranscriptParts = {
  finalized: string;
  interim: string;
};

function joinTranscriptParts(parts: string[]): string {
  return parts
    .map((part) => part.trim())
    .filter(Boolean)
    .join(' ')
    .replace(/\s+([,.;!?])/g, '$1');
}

export function splitSpeechResults(
  results: ArrayLike<SpeechRecognitionResultLike>,
): SpeechTranscriptParts {
  const finalized: string[] = [];
  const interim: string[] = [];

  for (let index = 0; index < results.length; index += 1) {
    const result = results[index];
    const transcript = result[0]?.transcript;
    if (!transcript) continue;
    (result.isFinal ? finalized : interim).push(transcript);
  }

  return {
    finalized: joinTranscriptParts(finalized),
    interim: joinTranscriptParts(interim),
  };
}

export function composeSpeechDraft(
  originalDraft: string,
  finalizedTranscript: string,
  interimTranscript = '',
): string {
  const transcript = joinTranscriptParts([
    finalizedTranscript,
    interimTranscript,
  ]);
  if (!transcript) return originalDraft;

  const separator = originalDraft && !/\s$/.test(originalDraft) ? ' ' : '';
  return `${originalDraft}${separator}${transcript}`;
}

export type SpeechRecognitionLike = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: { results: ArrayLike<SpeechRecognitionResultLike> }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

type SpeechSessionOptions = {
  createRecognition: () => SpeechRecognitionLike;
  language: 'en-IN' | 'hi-IN';
  originalDraft: string;
  onDraft: (draft: string) => void;
  onListeningChange: (listening: boolean) => void;
  onError: (message: string) => void;
};

const RESTART_DELAY_MS = 200;
const IMMEDIATE_END_MS = 500;
const MAX_IMMEDIATE_ENDS = 3;
const STOP_TIMEOUT_MS = 2000;

function recognitionError(error: string): string {
  switch (error) {
    case 'not-allowed':
    case 'service-not-allowed':
    case 'NotAllowedError':
    case 'SecurityError':
      return 'Microphone permission was denied. Allow access in your browser and try again.';
    case 'audio-capture':
    case 'NotFoundError':
    case 'NotReadableError':
      return 'Could not access the microphone. Check that it is connected and available.';
    case 'network':
      return 'Voice recognition lost its connection. Check your network and try again.';
    case 'language-not-supported':
      return 'Voice input for this language is not available in this browser.';
    default:
      return 'Voice recognition stopped unexpectedly. Start it again to retry.';
  }
}

export function createSpeechSession(options: SpeechSessionOptions) {
  let listening = false;
  let committed = '';
  let immediateEnds = 0;
  let restart: ReturnType<typeof setTimeout> | undefined;
  let stopTimeout: ReturnType<typeof setTimeout> | undefined;
  let active: {
    recognizer: SpeechRecognitionLike;
    startedAt: number;
    transcript: SpeechTranscriptParts;
  } | undefined;

  function setListening(next: boolean) {
    if (listening === next) return;
    listening = next;
    options.onListeningChange(next);
  }

  function abort(recognizer: SpeechRecognitionLike | undefined) {
    try {
      recognizer?.abort();
    } catch {
      // Some browsers throw if the recognizer has already ended.
    }
  }

  function finishRun(keepFinal: boolean) {
    const run = active;
    active = undefined;
    clearTimeout(stopTimeout);
    if (run) {
      // Retire this instance before aborting or starting its replacement.
      run.recognizer.onresult = null;
      run.recognizer.onerror = null;
      run.recognizer.onend = null;
      if (keepFinal) {
        committed = composeSpeechDraft(committed, run.transcript.finalized);
        options.onDraft(composeSpeechDraft(options.originalDraft, committed));
      }
    }
    return run?.recognizer;
  }

  function cancel(keepFinal = false) {
    setListening(false);
    clearTimeout(restart);
    restart = undefined;
    abort(finishRun(keepFinal));
  }

  function fail(error: string) {
    cancel(true);
    options.onError(recognitionError(error));
  }

  function startRun() {
    restart = undefined;
    if (!listening) return;

    try {
      const recognizer = options.createRecognition();
      const run = {
        recognizer,
        startedAt: Date.now(),
        transcript: { finalized: '', interim: '' },
      };
      active = run;
      recognizer.lang = options.language;
      recognizer.continuous = true;
      recognizer.interimResults = true;

      function endRun(noSpeech = false) {
        if (active !== run) return;
        const endedImmediately = !run.transcript.finalized && !run.transcript.interim
          && Date.now() - run.startedAt < IMMEDIATE_END_MS;
        const endedRecognizer = finishRun(true);
        if (noSpeech) abort(endedRecognizer);
        if (!listening) return;
        immediateEnds = endedImmediately ? immediateEnds + 1 : 0;
        if (immediateEnds >= MAX_IMMEDIATE_ENDS) {
          fail('unexpected-end');
          return;
        }
        restart = setTimeout(startRun, RESTART_DELAY_MS);
      }

      recognizer.onresult = ({ results }) => {
        if (active !== run) return;
        run.transcript = splitSpeechResults(results);
        const finalized = composeSpeechDraft(committed, run.transcript.finalized);
        options.onDraft(composeSpeechDraft(options.originalDraft, finalized, run.transcript.interim));
      };
      recognizer.onerror = ({ error }) => {
        if (active !== run) return;
        if (error === 'no-speech') endRun(true);
        else fail(error);
      };
      recognizer.onend = () => endRun();
      recognizer.start();
    } catch (error) {
      fail(error instanceof Error ? error.name : '');
    }
  }

  return {
    get listening() {
      return listening;
    },
    start() {
      if (listening || active) return;
      setListening(true);
      startRun();
    },
    stop() {
      if (!listening) return;
      setListening(false);
      clearTimeout(restart);
      restart = undefined;
      if (!active) return;
      // stop() lets the browser report the final words before its end event.
      stopTimeout = setTimeout(() => abort(finishRun(true)), STOP_TIMEOUT_MS);
      try {
        active.recognizer.stop();
      } catch {
        fail('stop-failed');
      }
    },
    cancel,
  };
}
