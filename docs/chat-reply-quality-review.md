# Buddy reply quality review

The [evaluation conversations](../backend/tests/fixtures/reply_review_cases.json) are fictional multi-turn chats. They are separate from the style examples in the system prompt. The prompt uses the requester's wording for examples of grounded reassurance, alongside two original fictional exchanges. This review used no private chats or fine-tuning.

## Routing

The starting checkout sent clear venting, reassurance, casual banter, and the Hinglish listening request through the intent classifier. If it timed out or returned an uncertain result, those turns could receive “Could you say that another way?” The revised router recognizes the clear forms locally. The classifier still handles ambiguous requests, with more explicit guidance on anecdotes, emotional disclosures, and feedback.

The repetition complaint previously received a stock acknowledgment that ended the reply flow. With a relevant Quick Chat exchange, it now goes to reply generation. A short Saved Chat continuation previously reached classification without recent turns. The revised handler verifies conversation ownership and uses the last two turns to resolve the reference. Reply generation receives the normal conversation-history window in chronological order. The short continuation does not request retrieval from other chats.

## Reply comparison

The same prior turns and latest message were supplied to the real reply generator with the starting and revised prompts. The starting repetition reply was captured from the fixed router response. These are single samples from the configured Gemini model, separate from the mocked HTTP routing tests. Initial TLS verification failed in the Python environment. Using the Windows trust store for this review restored verification. The provider rate-limited one parallel batch, so the full comparison used spaced calls.

An automated Gemini evaluator saw the two replies under alternating A/B labels. It scored each reply separately on whether it addressed the latest message in context and language, used relevant specifics, avoided false promises, and had suitable length. The same model generated and graded the samples, so the ratings are directional.

| Case | Addresses message | Specificity | Avoids false promises | Length |
| --- | --- | --- | --- | --- |
| Venting | Both pass | Both pass | Both pass | Before passes |
| Overwhelmed | Both pass | Both pass | Both pass | Both pass |
| Reassurance | Both pass | Both pass | Both pass | Before passes |
| Plan | Both pass | Both pass | Both pass | Both pass |
| Short follow-up | Both pass | Both pass | Both pass | Both pass |
| Repetition | Both pass | Both pass | Both pass | Both pass |
| Hinglish listening | Both pass | Both pass | Both pass | Both pass |
| Banter | Both pass | Both pass | Both pass | Both pass |

The evaluator flagged the longer new replies for venting and reassurance. The overwhelmed reply used the Saturday deadline and offered one small step without asking a question. The Hinglish listening reply was identical in both runs. The repetition example below shows a recurring question the binary ratings did not capture. These samples show clearer routing and some gains in continuity, with mixed tone results.

## Three before-and-after examples

**Repetition**. The user had said the silence after freezing up was the part that got to them, then wrote “You keep repeating yourself.”

> Before — You’re right, I repeated myself. I’ll keep it brief and focus on what’s new.

> After — My bad! It feels heavy to sit with that moment when everyone's waiting and the silence just stretches out. What part of it is sticking with you the most right now?

The new reply names the silence. Its last question still overlaps with what the user already said.

**Planning**. The user had one hour Sunday and rice and lentils available.

> Before — Having a plan for that hour will make it feel much more manageable. We can keep it super simple: spend the first 10 minutes getting the lentils and rice going, use the active cooking time to portion things out or prep containers, and wrap up with a quick cleanup. Do you already have containers ready to go for the week, or is that something we should factor into the start of your hour?

> After — Having one hour on Sunday to prep rice and lentils gives you a good head start for the week. You can start by rinsing both the rice and lentils so they are ready to go. Then, get them cooking at the same time—using two pots or a pressure cooker if you have one—while you tidy up your kitchen space. Once everything is cooked and cooled down, you can pack them into your lunch containers. Would you like to add any simple seasoning or veggies to mix in?

The new reply gives a complete sequence. The earlier reply budgets the hour more explicitly.

**Saved Chat continuation**. After discussing the first of two packing boxes, the user wrote “Aur batao.”

> Before — Dusre box mein woh cheezein rakh sakte ho jo subah uthte hi sabse pehle chahiye hongi, taaki pehle din tumhe sab dhoondhna na pade. Batao, isme kya rakhne ka soch rahe ho?

> After — Dusre box mein woh cheezein daal lo jo tumhe wahan pahunchte hi sabse pehle chahiye hongi, jaise toiletries ya basic kapde. Is plan ke baad tumhara packing ka main kaam asaan ho jayega.

Both generated samples remembered the second box. The new sample gave concrete examples, though those items could also belong in the first box. The routing test separately verifies that this Saved Chat continuation actually reaches generation with its owned history.
