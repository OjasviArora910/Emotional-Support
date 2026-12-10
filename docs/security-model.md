# Security model and release boundary

Firebase authenticates identities; PostgreSQL stores application data. Every account endpoint must validate an ID token, map its UID server-side, and scope reads/writes by internal user ID. Keep Firebase Admin credentials, database passwords, and Gemini keys on the backend. Avoid logging message bodies, tokens, or secrets. Restrict CORS, validate request sizes, rate-limit chat, use transactions for paired message writes, and verify ownership before mutations.

Quick Chat is anonymous and must not persist messages. Ordinary chat sends sanitized text to Gemini for inference. Local self-harm rules route clear signals directly to the safety response. Ambiguous signals may use up to four recent turns from the current chat and ask a direct safety question without contacting Gemini. Saved Chat checks ownership before reading that context. Audit records contain fixed safety outcome and reason codes. The rules are not clinically validated. Internal engineering use only.

Before public launch, verify any regional emergency or crisis numbers against official sources. Render verified, app-owned resources separately from model Markdown, and only when the user's location is known.
