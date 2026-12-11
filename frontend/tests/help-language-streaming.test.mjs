// Browser check for streamed replies, support numbers and the Hindi interface.
// Needs the web app on BUDDY_TEST_ORIGIN. API calls are answered in the browser.
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright';

const origin = process.env.BUDDY_TEST_ORIGIN || 'http://localhost:3000';
let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.BUDDY_TEST_CHROME }); });
after(async () => browser?.close());

const ndjson = (events) => events.map((event) => JSON.stringify(event)).join('\n') + '\n';
const reply = (text, extra = {}) => ({ reply: text, safety_notice: false, memory_suggestions: [], ...extra });

for (const viewport of [{ width: 1280, height: 800 }, { width: 375, height: 740 }]) {
  test(`quick chat at ${viewport.width}px`, async () => {
    const context = await browser.newContext({ viewport });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.route('**/health', (route) => route.fulfill({ json: { status: 'ok', gemini_mock: false } }));
    await page.route('**/chat', async (route) => {
      if (route.request().method() !== 'POST') return route.fallback();
      const { message } = route.request().postDataJSON();
      assert.match(route.request().headers().accept, /application\/x-ndjson/);
      if (message === 'help') return route.fulfill({ json: reply('Please reach out now.', { safety_notice: true }) });
      return route.fulfill({
        contentType: 'application/x-ndjson',
        body: ndjson([{ type: 'delta', text: 'Partial. ' }, { type: 'final', body: reply('Partial. Complete.') }]),
      });
    });

    await page.goto(`${origin}/chat?mode=quick`);
    const input = page.getByRole('textbox', { name: 'Your message' });
    await input.fill('plan my evening');
    await input.press('Enter');
    await page.getByText('Partial. Complete.', { exact: true }).waitFor();

    // No number is shown until the user chooses a country.
    await input.fill('help');
    await input.press('Enter');
    const card = page.getByRole('region', { name: 'Support numbers' });
    await card.waitFor();
    assert.equal(await card.getByRole('link').count(), 0);
    await card.getByRole('combobox').selectOption('IN');
    assert.equal(await card.getByRole('link', { name: '14416' }).getAttribute('href'), 'tel:14416');

    await page.getByRole('button', { name: 'हिंदी' }).click();
    await page.getByRole('textbox', { name: 'आपका संदेश' }).waitFor();
    assert.equal(await page.locator('html').getAttribute('lang'), 'hi');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    assert.ok(overflow <= 0, `page scrolls sideways by ${overflow}px`);
    if (process.env.BUDDY_TEST_SCREENSHOTS) {
      await page.screenshot({ path: `${process.env.BUDDY_TEST_SCREENSHOTS}/chat-${viewport.width}.png` });
    }
    assert.deepEqual(errors, []);
    await context.close();
  });
}
