# Week 10: Defensive architecture

## Request and output flow

```mermaid
flowchart TD
    U[Chat request] --> P[Prompt assembly]
    P -->|systemInstruction: app policy| G[Shared Gemini client]
    P -->|contents: role-preserving history once + separate context data part| G
    M[Memory extraction / embeddings] --> G
    G -->|fixed HTTPS host; generateContent or embedContent only| V[Gemini API]
    V -->|generated text| R[Generated output validation]
    V -->|embedding vector| M
    R -->|URL, email, or recipient handle| F[Reply/title fallback, reject memory, or drop follow-up]
    R -->|accepted reply or title| O[Return to chat flow]
    R -->|accepted learned memory| DB[(PostgreSQL)]
    A[Firebase ID token] --> AUTH[Firebase Admin verification]
    AUTH --> DB
```

## Layer checks

| Layer | Checks | Result |
| --- | --- | --- |
| Chat prompt assembly (`backend/app/main.py`) | Keeps application policy in `systemInstruction`; sends history once with its user/model roles; adds saved facts, older excerpts, display name, and follow-up wording as separate context data on the latest user turn. | Current context is presented as data instead of modifying policy. Quick Chat remains ephemeral; Saved Chat keeps its existing persistence and memory behavior. Crisis matches still use the existing fixed response without calling Gemini. |
| Shared Gemini client (`backend/app/services/gemini_client.py`) | Constructs a fixed `https://generativelanguage.googleapis.com` endpoint; permits only `generateContent` and `embedContent`; validates model path characters; rejects request tool declarations; disables HTTP redirects; selects purpose-specific keys. | Both chat and memory traffic share the same destination/operation boundary. A purpose key wins; the legacy shared key works unless `GEMINI_DISABLE_SHARED_KEY_FALLBACK=true`. |
| Generated-text validation (`backend/app/services/output_validation.py`, `main.py`, `services/memory.py`) | Detects recognizable URLs, email addresses, and `@recipient` handles before returning/saving generated text. | Blocked replies use a short safe fallback; blocked titles use the generic title; affected learned memory candidates are rejected; an affected follow-up question is dropped while its otherwise valid memory may still be saved. |
| Firebase and PostgreSQL boundary | Existing Firebase ID-token checks establish the user identity; queries and writes continue to use owner-scoped database records. | These are application controls, not proof that the live Firebase project or deployed PostgreSQL role has the required permissions. |

## Changes and behavior

- `backend/app/services/gemini_client.py` centralizes API key selection and Gemini HTTP requests. It prevents callers from selecting another host or operation and does not follow redirects or accept tool declarations.
- `backend/app/services/output_validation.py` provides one shared contact-information detector for generated text.
- `backend/app/main.py` keeps policy separate from conversation/context data and validates returned replies and generated titles. The defensive route-level reply/title checks also prevent unsafe output from being persisted if a provider adapter is replaced.
- `backend/app/services/memory.py` routes extraction and embedding requests through the shared client, rejects contact-bearing learned facts, and drops contact-bearing follow-up questions.
- `backend/.env.example` documents backend-only purpose keys and the shared-key fallback switch. Purpose-specific keys are optional while fallback remains enabled; set the switch to `true` to require purpose-specific keys.
- `backend/tests/test_gemini_client.py` and `backend/tests/test_memories.py` cover prompt separation, allowed destinations/operations, no-redirect configuration, key fallback behavior, and unsafe generated output.

## Live verification still required

1. **Google provider configuration:** create purpose-specific keys and restrict each key in Google Cloud to the Generative Language API. Apply an application restriction matching the backend's stable egress IP (or the supported restriction for the deployment environment), rotate any shared key, then set `GEMINI_DISABLE_SHARED_KEY_FALLBACK=true`. API-key restrictions generally constrain API/application, not individual model operations; the operation allowlist is enforced in this backend. Confirm quota, billing, model availability, and key behavior against the actual deployed project. Benign URLs, email addresses, and handles can also be blocked by design.
2. **Firebase:** verify `FIREBASE_PROJECT_ID`, the token audience, and the deployed ADC identity against the intended Firebase project. Confirm that this identity can perform the Firebase Admin token-verification operations used by the backend, without granting unnecessary project roles. Test valid, expired, wrong-project, and unverified-email tokens in the live project.
3. **PostgreSQL:** verify `DATABASE_URL` targets the intended database and that the runtime application role has only the required schema/table read-write permissions and sequence access for the app. Keep schema/migration ownership and DDL privileges with a separate migration role where possible. Apply migrations with that role, then exercise the app role against the migrated schema, including the optional pgvector branch only if enabled.
4. **Deployment controls:** verify outbound HTTPS and egress-IP assumptions, secret storage, TLS, logging redaction, and production rate limits in the deployment environment. The unit tests use mocked provider calls and do not establish live service permissions or provider-side restrictions.
