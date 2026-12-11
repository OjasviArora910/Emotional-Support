// Reads a streamed /chat reply: screened "delta" pieces, then one "final" body that
// is authoritative and replaces whatever was shown while streaming.

const INCOMPLETE = 'Buddy could not finish that reply. Please try again.';

export async function readChatStream(response: Response, onText: (text: string) => void): Promise<any> {
  const reader = response.body?.getReader();
  if (!reader) throw new Error(INCOMPLETE);
  const decoder = new TextDecoder();
  let buffer = '';
  let shown = '';
  for (;;) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) {
      if (!line.trim()) continue;
      const event = JSON.parse(line);
      if (event.type === 'delta') {
        shown += event.text;
        onText(shown);
      } else if (event.type === 'final') {
        return event.body;
      } else if (event.type === 'error') {
        throw new Error(event.detail || INCOMPLETE);
      }
    }
    if (done) throw new Error(INCOMPLETE);
  }
}
