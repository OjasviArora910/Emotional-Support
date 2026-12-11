import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright';

const origin = process.env.BUDDY_TEST_ORIGIN || 'http://localhost:3000';
const greeting = "Hey, good to hear from you! How's your day going?";
const oldReply = 'Dinner and a walk would fit nicely.';
const lateReply = 'Late reply from the old conversation.';
let browser;

before(async () => {
  browser = await chromium.launch({ executablePath: process.env.BUDDY_TEST_CHROME });
});
after(async () => browser?.close());

async function send(page, text) {
  const input = page.getByRole('textbox', { name: 'Your message' });
  await input.fill(text);
  const request = page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === '/chat');
  await input.press('Enter');
  return (await request).postDataJSON();
}

async function seedSavedChatSignIn(page) {
  await page.addInitScript(() => {
    // Seed a fixture Firebase user in this test browser. No real account or token is used.
    const getItem = Storage.prototype.getItem;
    Storage.prototype.getItem = function (key) {
      const stored = getItem.call(this, key);
      if (stored || !key.startsWith('firebase:authUser:')) return stored;
      const [, , apiKey, appName] = key.split(':');
      const seconds = Math.floor(Date.now() / 1000);
      const accessToken = 'e30.' + btoa(JSON.stringify({ iat: seconds, exp: seconds + 3600 })) + '.fixture';
      return JSON.stringify({
        uid: 'isolation-fixture', email: 'fixture@example.test', emailVerified: true,
        isAnonymous: false, providerData: [], apiKey, appName,
        stsTokenManager: { accessToken, refreshToken: 'fixture', expirationTime: Date.now() + 3600000 },
      });
    };
  });
  await page.route('**/v1/accounts:lookup?*', route => route.fulfill({
    json: { users: [{ localId: 'isolation-fixture', email: 'fixture@example.test', emailVerified: true }] },
  }));
}

for (const mode of ['quick', 'account']) {
  test(`${mode} New Chat isolates context and discards late replies`, { timeout: 35_000 }, async () => {
    const page = await browser.newPage();
    const late = Promise.withResolvers();
    const fresh = Promise.withResolvers();
    const rotation = 'Can we change the plan?';
    const started = new Date().toISOString();
    const oldConversation = { id: 'old', title: 'Old evening plan', created_at: started, updated_at: started };
    const newConversation = { id: 'new', title: 'New conversation', created_at: started, updated_at: started };
    if (mode === 'account') {
      await seedSavedChatSignIn(page);
      await page.route('**/conversations', route => route.fulfill({
        json: route.request().method() === 'POST' ? newConversation : [oldConversation],
      }));
      await page.route('**/conversations/*/messages?*', route => route.fulfill({
        json: route.request().url().includes('/old/') ? [
          { role: 'user', content: 'I want to make time for dinner.', created_at: started },
          { role: 'assistant', content: 'We can plan around dinner.', created_at: started },
        ] : [],
        headers: route.request().url().includes('/old/') ? { 'X-Buddy-Reply-Language-State': 'en' } : {},
      }));
    }
    await page.route('**/health', route => route.fulfill({ json: { status: 'ok', gemini_mock: true } }));
    await page.route('**/chat', async route => {
      const { message } = route.request().postDataJSON();
      if (message === rotation) await late.promise;
      if (message === 'hey buddly') await fresh.promise;
      await route.fulfill({ json: { reply: message === rotation ? lateReply : message === 'hey buddly' ? greeting : oldReply } });
    });
    try {
      await page.goto(`${origin}/chat?mode=${mode}${mode === 'account' ? '&conversation_id=old' : ''}`);
      await page.getByText(/Local Gemini mock/).waitFor();
      if (mode === 'account') await page.getByText('We can plan around dinner.', { exact: true }).waitFor();
      await send(page, 'Help me plan my evening.');
      await page.getByText(oldReply, { exact: true }).waitFor();
      const followup = await send(page, rotation);
      if (mode === 'quick') {
        assert.deepEqual(followup.quick_history, [
          { role: 'user', content: 'Help me plan my evening.' },
          { role: 'assistant', content: oldReply },
        ]);
      } else {
        assert.equal(followup.conversation_id, 'old');
      }
      await page.getByRole('button', { name: mode === 'quick' ? '+ New Chat' : '+ New conversation', exact: true }).click();
      if (mode === 'account') await page.waitForURL('**/chat?mode=account&conversation_id=new');
      const first = await send(page, 'hey buddly');
      if (mode === 'quick') {
        assert.deepEqual(first.quick_history, []);
        assert.equal(first.quick_context_summary, '');
        assert.equal(first.quick_active_topic, '');
        assert.deepEqual(first.quick_recall_excerpts, []);
        assert.equal(first.reply_language_state, null);
      } else {
        assert.equal(first.conversation_id, 'new');
        assert.equal(first.quick_history, undefined);
        assert.equal(first.reply_language_state, undefined);
      }
      const oldResponse = page.waitForResponse(item => item.request().method() === 'POST'
        && new URL(item.url()).pathname === '/chat' && item.request().postDataJSON().message === rotation);
      late.resolve();
      await (await oldResponse).finished();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await page.getByText(lateReply, { exact: true }).count(), 0);
      assert.equal(await page.locator('.bubble.typing').count(), 1, 'Old completion must not clear the new pending state.');
      fresh.resolve();
      await page.getByText(greeting, { exact: true }).waitFor();
      assert.deepEqual(await page.locator('.bubble').allTextContents(), ['hey buddly', greeting]);
      if (mode === 'account') {
        await page.getByRole('button', { name: 'Old evening plan', exact: true }).click();
        await page.getByText('We can plan around dinner.', { exact: true }).waitFor();
        assert.equal(await page.getByText(greeting, { exact: true }).count(), 0);
      }
    } finally {
      late.resolve();
      fresh.resolve();
      await page.close();
    }
  });
}
