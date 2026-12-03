# Week 10: Local PII policy

## Field policy

`backend/app/services/pii.py` is a deterministic local detector, not a general-purpose NER system. The order is intentional: preserve the existing crisis decision, mask supported contact details in ordinary free text, and withhold selected high-risk input before it is sent to Gemini or persisted.

| Field or path | Email / phone | Selected identifiers and credentials | Other output checks |
| --- | --- | --- | --- |
| Chat message, stored message, history and transcript recall | Replace with `[EMAIL]` / `[PHONE]` before provider use or persistence; output serializers sanitize legacy rows too. | Reject ordinary chat input. If the existing crisis matcher also matches, preserve the fixed crisis response and store only `[REDACTED]`. | Generated reply is validated before return and save. |
| Manual/generated conversation title | Mask supported contacts; reject high-risk input. | Reject rather than store. | Generated URL, email, or recipient handle uses the generic title fallback. |
| Memory content, evidence, recall, and embeddings | Mask in the same transformation used for extraction evidence matching, retrieval, and embedding requests. | Reject affected memory candidates and manual writes; skip high-risk recall or embedding inputs. | Generated URL, email, or recipient handle rejects the memory candidate. Unsafe follow-up wording is dropped without discarding an otherwise valid candidate. |
| Audit summary | Contact strings are masked; known profile names and obvious English proper-name sequences are replaced by `[PERSON]`. | Summary is replaced with `Sensitive content omitted` if the selected high-risk rules match. | Current request summaries contain only method and route template; raw prompts and payloads are never included. |
| Verified Firebase profile fields | Not run through free-text masking: email and display name remain separate, identity/profile fields. | They are not inferred from conversation text. | The display name is not included in audit summaries. Treat profile updates under Firebase identity and profile controls. |

The output-contact validator in `backend/app/services/output_validation.py` also blocks recognizable URLs and `@recipient` handles. This is intentionally conservative: benign links and contact details can be blocked too.

## Recognized high-risk patterns

The local rules block labeled Aadhaar/UID and SSN-like values, PAN-shaped identifiers, Luhn-valid 13–19 digit payment-card numbers, credential assignments such as `password=...` or `api_key: ...`, several common token prefixes, and private-key markers. Aadhaar and SSN detection requires a label. A block returns a generic marker or safe fallback; the matched value is not logged.

This is not comprehensive identity protection. It does not generally recognize street addresses, dates of birth, passport or driver's-license identifiers, bank-account numbers, usernames, or arbitrary secrets without a recognized credential label/prefix. It is not a substitute for user notice, access control, encryption, or provider-side privacy configuration.

## Language and accuracy limits

- Synthetic tests cover English, Hindi, and Hinglish email/phone masking. Hindi numerals are normalized only for detection; unaffected text retains its original digits.
- `phonenumbers` uses India as the default region and honors explicit country codes. Ambiguous numbers can be missed or masked as phones.
- Email detection is ASCII-pattern based. Proper-name heuristics are English-centric; exact known profile names are replaced when supplied, including exact non-English strings, but unrecognized names in other scripts are not reliably detected.
- There is no general entity detector for Hindi, Hinglish, or other languages. Unsupported entities and language variants can pass through. Review false positives and false negatives before expanding deployment scope.

## Setup and verification

From `backend`, install the pinned project dependencies (including `phonenumbers`) and run the synthetic policy/integration tests:

```powershell
python -m pip install -r requirements.txt
.venv\Scripts\python.exe -m unittest tests.test_wednesday_privacy -v
```

The tests do not use real personal data or call Firebase/Gemini. PostgreSQL cases use a unique temporary schema and drop only that schema at test teardown.
