// Цвет в админке должен отличать одинаково округлённые остатки по состоянию от сервера.
// Ответы API подменяются в браузере: тесту не нужен админский аккаунт или заполненный диск.
const { test, expect } = require('@playwright/test');

test('Цвет полоски диска по обе стороны порогов', async ({ page }) => {
  const disks = [[3.9, 'critical'], [4, 'warning'], [10, 'warning'], [10, 'ok'], [null, null]]
    .map(([free_gb, free_level], i) => ({
      mountpoint: `/test${i}`, is_upload: i === 0, total_gb: 100, used_gb: 100 - free_gb,
      used_pct: 100 - free_gb, free_pct: free_gb, free_gb, free_level,
    }));
  const responses = {
    '/api/auth/me': { role: 'admin', email: 'admin@example.invalid' },
    '/api/admin/status': {
      health: {}, security: {}, growth: {},
      disks: { disks, free_crit_gb: 4, free_warn_gb: 10 },
    },
  };
  await page.route('**/api/**', route =>
    route.fulfill({ json: responses[new URL(route.request().url()).pathname] || {} }));
  await page.goto('/admin');
  const bars = page.locator('.disk-bar-fill');
  await expect(bars).toHaveCount(4);
  const colors = await bars.evaluateAll(nodes => nodes.map(n => getComputedStyle(n).backgroundColor));
  expect(colors).toEqual(['rgb(185, 28, 28)', 'rgb(217, 119, 6)', 'rgb(217, 119, 6)', 'rgb(37, 99, 235)']);
  const cards = page.locator('.disk-block');
  await expect(cards.nth(0)).toContainText('Приём отчётов');
  await expect(cards.nth(0)).toContainText('≈ 3,9 ГБ');
  await expect(cards.nth(0)).toContainText('меньше 4 ГБ');
  await expect(cards.nth(1)).toContainText('≈ 4 ГБ');
  await expect(cards.nth(1)).toContainText('меньше 10 ГБ');
  await expect(cards.nth(3)).not.toContainText('меньше');
  await expect(cards.nth(4).locator('.disk-stats')).toHaveText('Свободное место: нет данных');
  await expect(cards.nth(4).locator('.disk-bar-track')).toHaveCount(0);
});
