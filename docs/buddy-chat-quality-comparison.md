# Buddy chat quality comparison

## Follow-up review

The current routing tests replay short fictional exchanges through `POST /chat`. Quick Chat sends the sanitized session turns and latest message to generation for clear requests such as “Haha, that was funny.”, “Bas meri baat sun na.”, and “You keep asking the same question.” Previously these variants depended on the classifier and could receive “Could you say that another way?” or its Hinglish equivalent on classifier failure. Saved Chat uses only the owned conversation for classified reply feedback. The test simulates a repeated model reply and checks that the duplicate is replaced with a brief acknowledgment. The classifier does not receive the Saved Chat transcript.

The live prompt comparison for this follow-up stopped on a provider connection error. The live comparisons below are historical. The following are **human-review examples drafted by Codex** against the same fictional cases, with no independent human review or automated tone evaluator. They illustrate target behavior and do not establish how the revised model responds.

| Case | Candidate reply | Editorial assessment |
| --- | --- | --- |
| Venting | “Go ahead. Being snapped at when your shift was already running late is a lot to sit with.” | Names what happened in two sentences and leaves space without advice or promises. |
| Overwhelmed | “Seeing everything still unpacked with Saturday coming up can make it hard to know where to start. You don't have to solve all of it today.” | Specific to the move and stays with the feeling for two sentences. It makes no claim about the outcome. |
| Reassurance | “Waiting after you reached out to clear the air can feel uneasy. The silence alone doesn't tell you how your friend took the message.” | Acknowledges the uncertainty without predicting a reply. Two sentences fit the request. |
| Plan | “Start the rice and lentils when your hour begins. While they cook, set out your lunch containers. Portion what’s ready before the hour is up, and leave a few minutes to clean up.” | Uses the ingredients and time limit in three steps without assuming a cooking time. |
| Short follow-up | “Doosre box mein woh samaan rakh lo jo Saturday raat ko nahi chahiye. Dono boxes pe alag labels laga do, taaki raat wala box aasani se mil jaaye.” | Continues the two-box plan in Roman-script Hindi, adds one practical detail, and avoids a guarantee. |
| Repetition | “I asked you to explain something you'd already told me. It was the silence after you froze that embarrassed you.” | Identifies the repeated question and addresses the actual detail in two sentences without promising a fix. |
| Hinglish listening | “Ghar pahunchte hi marks ki baat shuru ho gayi. Haan, bolo.” | Stays with the marks conversation, matches the script, and leaves room without solving or redirecting. |
| Banter | “Your cat really committed to the bit.” | Keeps the shirt joke going in one line without introducing a new question. |

## Earlier comparison

## Route trace

Quick Chat sanitizes the message and supplied session history before routing. “I had a really rough day” and “Haha, that is so funny” reached the ambiguous classifier in the starting checkout. A low-confidence result or classifier failure returned “Could you say that another way?” These phrases now reach reply generation with the latest message and session context. “Please stop repeating the same question” now reaches generation when the current exchange has a useful detail. Quick Chat still gives a brief acknowledgment when it has no useful context for repetition feedback.

Saved Chat checks sign-in and conversation ownership before using the recent turns to resolve “I meant the packing boxes.” The starting router classified the correction without those turns. The revised router can resolve it against that conversation. Generation receives the normal chronological history window. This locally resolved correction and repetition feedback do not request retrieval from other conversations.

## Reply samples

The [eight fictional conversations](../backend/tests/fixtures/reply_review_cases.json) are separate from the system prompt's style examples. The prompt retains the requester's wording for grounded reassurance. Each prompt version received the same turns through the live Gemini reply generator. The routing tests separately verify the HTTP handoff with model calls mocked. No private chats or fine-tuning were used.

The following is a human-review rubric applied manually by Codex to one live sample per prompt and case. No automated tone evaluator or independent human reviewer was used. Samples can vary between runs.

| Case | Addresses the message and uses relevant details | Avoids false promises | Length |
| --- | --- | --- | --- |
| Venting | Both invite the user to talk. Only the earlier reply mentions the customer and late shift. | Both | Both fit. |
| Overwhelmed | Both suggest starting with a drawer or shelf. The earlier reply mentions Saturday but assumes the user froze. | Both | The new reply is shorter. |
| Reassurance | Both address waiting after reaching out. The new reply leaves the other person's reasons open. | Both | Both fit, though the new reply repeats the discomfort. |
| Plan | Both use the one-hour window and the ingredients. The new reply adds time blocks, but assumes the lentils will cook within the suggested window. | Both | Both fit a request for a plan. |
| Short follow-up | Both use Roman-script Hindi and continue with the second box. The new reply has a stray initial letter. | The earlier “sab kuch sorted rahega” is overly certain. The new reply avoids that assurance. | Both fit. |
| Repetition | The earlier reply switches to Hinglish. The new reply stays in English, mentions the silence, and drops the follow-up question. | Both avoid promising a resolution. | The new reply is shorter. |
| Hinglish listening | Both use Roman script and acknowledge listening. Both still ask how the user feels and omit the context about marks. | Both | Both fit. |
| Banter | Both stay on the cat-and-shirt topic. The earlier reply extends the joke. The new reply asks about the shirt. | Both | Both fit. |

### Overwhelmed about packing

The user has movers booked for Saturday and has yet to pack.

> Before — Looking at a whole house of stuff to pack by Saturday feels really overwhelming, especially with the countdown ticking. It makes total sense that you're freezing up a bit. Since you already have the movers booked, let's just focus on one tiny piece today so you don't have to look at all of it at once.
>
> What if you just picked one single drawer or one shelf to start with today?

> After — Looking at everything all at once makes it heavy before you even start. You don't have to pack the whole place today. What if you just picked one small spot, like one drawer or one shelf, to begin?

### Repetition feedback

The user said the silence after freezing up embarrassed them, then wrote “You keep repeating yourself.”

> Before — Arre, sorry! Main aage se dhyaan rakhunga. Woh lambi khamoshi waqai bohot uncomfortable lagti hai jab sab aapki taraf dekh rahe hon. Aap wahan se aage badhna chahte hain ya bas thoda sa vent karna hai?

> After — I hear you, I'll drop the questions. That silence can feel really heavy when all eyes are on you.

### Saved Chat follow-up

The user has two packing boxes and writes “Aur batao.”

> Before — Toh phir, dusre box mein woh saari cheezein rakh lo jo aapko agle din aaram se chahiye hongi ya baad mein unpack karni hain. Is tarah se sab kuch sorted rahega.
>
> Pehle box mein kya rakhna hai, usse shuru karein?

> After — D Doosre box mein baaki saara zaroori saaman rakh sakte hain jo pehli raat nahi chahiye hoga. Aapke paas jo do hi boxes hain, unke hisaab se space kaise divide karna hai, us par baat karein?

## Verification after cleanup

- Focused backend run covering routing, continuity, Gemini client, Saved Chat Redis, and usage limits. 87 passed and 15 skipped.
- Full backend discovery. 142 passed, 15 skipped, 6 failed assertions, and 9 errors. The same failing cases and errors reproduced on the starting checkout. They cover memory and follow-up tests, PostgreSQL chat and title tests, and audit assertions.
- Frontend TypeScript check passed. All 8 speech recognition tests passed.
