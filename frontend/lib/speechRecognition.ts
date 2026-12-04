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
