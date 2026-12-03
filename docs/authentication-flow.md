# Authentication flow

The browser Firebase SDK handles email/password, Google popup login, verification, token refresh, password reset, and logout. It sends a short-lived Firebase ID token to FastAPI. Firebase Admin verifies signature and `aud` against `FIREBASE_PROJECT_ID`; endpoints must resolve the verified UID to PostgreSQL. Client-supplied UIDs are never trusted.

```mermaid
sequenceDiagram
  participant Browser
  participant Firebase
  participant API as FastAPI
  participant DB as PostgreSQL
  Browser->>Firebase: sign in
  Firebase-->>Browser: ID token
  Browser->>API: Bearer ID token
  API->>Firebase: verify signature, expiry, project
  Firebase-->>API: verified UID
  API->>DB: resolve UID and enforce ownership
```

## Verified email and display name

- Login and signup validate the email format in the browser first (`noValidate` form with the app's own message). Wrong password and unknown email share one message ("Those sign-in details did not match..."), which keeps Firebase email-enumeration protection meaningful; keep that setting enabled in the Firebase console (Authentication > Settings > User actions).
- Password signup calls `sendEmailVerification`. The screen explains how to check the inbox, resend, or correct a typo. A typo correction uses `verifyBeforeUpdateEmail` (the link goes to the new address) because `updateEmail` is rejected when enumeration protection is on. Firebase may ask for a fresh sign-in after an address change.
- "I verified, check again" runs `reload(user)` and `getIdToken(true)` so the next API call carries `email_verified: true`. The backend re-checks the claim on every account route (`/auth/*`, `/chat` in account mode, `/conversations*`, `/memories*`, `/memory-settings`) and returns 403 "Verify your email..." otherwise. Quick Chat needs no account. Google sign-in accounts arrive verified.
- Existing unverified password accounts that open account chat or Memories see the verify screen (not a raw error) and can resend the link.
- The sidebar shows the Firebase profile display name, or "Your account" when none exists. A name is never derived from the email address. The backend stores the `name` claim and passes it to the model as a trusted profile field to be used occasionally.

## Recent authentication and account deletion

The Settings deletion action requires explicit `DELETE` confirmation and Firebase reauthentication through the account's password or Google provider. It refreshes the ID token; the backend independently requires `auth_time` within five minutes and derives the subject from verified Firebase claims. The transaction creates a tombstone/deletion job and blocks further account writes. PostgreSQL purge is followed by retryable Firebase Auth deletion. The browser receipt is a random bearer capability; the server stores its hash and the API accepts it in request bodies, never URLs. Firebase reauthentication and Admin deletion permissions still need verification against the live project. See [retention and deletion](retention-and-deletion.md).
