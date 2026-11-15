import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const keyPath = fileURLToPath(new URL('../../trader/state/ui-access-token.txt', import.meta.url));
async function signIn(page) {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: /Private market command/i })).toBeVisible();
  const token = process.env.UI_TEST_ACCESS_KEY?.trim() || readFileSync(keyPath, 'utf8').trim();
  await page.getByLabel('Dashboard access key').fill(token);
  await page.getByRole('button', { name: 'Open dashboard' }).click();
  await expect(page.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'NSE cash market timing' })).toBeVisible();
  await expect(page.getByText('Every signal.', { exact: false })).toBeVisible();
}
async function assertNoPageOverflow(page, label) {
  const info = await page.evaluate(() => ({
    viewport: window.innerWidth,
    document: document.documentElement.scrollWidth,
    body: document.body.scrollWidth,
  }));
  expect(info.document, label + ' document overflow: ' + JSON.stringify(info)).toBeLessThanOrEqual(info.viewport + 2);
  expect(info.body, label + ' body overflow: ' + JSON.stringify(info)).toBeLessThanOrEqual(info.viewport + 2);
}
for (const width of [320, 375, 430, 768, 820, 1024, 1280, 1920]) {
  test('responsive authenticated workspaces at ' + width + 'px', async ({ page }) => {
    await page.setViewportSize({ width, height: width <= 430 ? 780 : 900 });
    await signIn(page);
    await assertNoPageOverflow(page, 'dashboard ' + width);
    if (width <= 1024) {
      const mobile = page.getByRole('navigation', { name: 'Mobile primary navigation' });
      await expect(mobile).toBeVisible();
      await expect(mobile.getByRole('button')).toHaveCount(5);
      for (const name of ['Trading', 'Swing', 'Positional']) {
        await mobile.getByRole('button', { name, exact: true }).click();
        await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
        await expect(page.getByRole('region', { name: 'NSE cash market timing' })).toHaveCount(0);
        await assertNoPageOverflow(page, name + ' ' + width);
      }
      await mobile.getByRole('button', { name: 'More workspaces' }).click();
      const more = page.getByRole('region', { name: 'Additional workspaces' });
      await expect(more).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(more).toHaveCount(0);
      await mobile.getByRole('button', { name: 'More workspaces' }).click();
      await expect(more).toBeVisible();
      await more.getByRole('button', { name: /Compare/ }).click();
      await expect(page.getByRole('heading', { name: 'Compare', exact: true })).toBeVisible();
      await assertNoPageOverflow(page, 'compare ' + width);
      await mobile.getByRole('button', { name: 'More workspaces' }).click();
      await more.getByRole('button', { name: /Settings/ }).click();
      await expect(page.getByRole('heading', { name: 'Settings', exact: true })).toBeVisible();
      await assertNoPageOverflow(page, 'settings ' + width);
      await mobile.getByRole('button', { name: 'Dashboard' }).click();
      await expect(page.getByRole('region', { name: 'NSE cash market timing' })).toBeVisible();
    } else {
      const desktop = page.getByRole('navigation', { name: 'Primary navigation' });
      await expect(desktop).toBeVisible();
      await expect(page.getByRole('navigation', { name: 'Mobile primary navigation' })).toBeHidden();
      for (const name of ['Trading', 'Swing', 'Positional', 'Compare', 'Settings']) {
        await desktop.getByRole('button', { name, exact: true }).click();
        await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
        await assertNoPageOverflow(page, name + ' ' + width);
      }
    }
  });
}
