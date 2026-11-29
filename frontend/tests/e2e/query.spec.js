import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route('**/health/ready', route => route.fulfill({ json: { status: 'ok' } }));
});

test('query renders streamed progress and result without horizontal overflow', async ({ page }, testInfo) => {
  await page.route('**/api/v1/query', async route => {
    const body = route.request().postDataJSON();
    expect(body.query).toBe('查询各地区销售额');
    expect(body.request_id).toBeTruthy();
    await route.fulfill({
      contentType: 'text/event-stream',
      body: [
        { event: 'stage', sequence: 1, message: '查询数据', node: 'execute_sql' },
        { event: 'result', data: { final_answer: '华东销售额为 12000 元。', result_summary: { row_count: 1, columns: ['地区', '销售额'], sample: [{ 地区: '华东', 销售额: 12000 }] } } },
        { event: 'done' },
      ].map(e => 'data: ' + JSON.stringify(e) + '\n\n').join(''),
    });
  });
  await page.goto('/');
  await page.getByRole('textbox', { name: '业务问题' }).fill('查询各地区销售额');
  await page.getByRole('button', { name: '发送问题' }).click();
  await expect(page.getByText('华东销售额为 12000 元。')).toBeVisible();
  await expect(page.getByText('完成', { exact: true })).toBeVisible();
  await expect(page.getByRole('cell', { name: '12000' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('query.png'), fullPage: true });
  await page.getByRole('button', { name: '清空对话' }).click();
  await expect(page.getByText('输入一个业务问题开始查询')).toBeVisible();
});

test('HTTP error can be retried successfully', async ({ page }) => {
  let attempts = 0;
  await page.route('**/api/v1/query', route => {
    attempts++;
    return attempts === 1
      ? route.fulfill({ status: 503, body: 'unavailable' })
      : route.fulfill({ contentType: 'text/event-stream', body: 'data: {"event":"done"}\n\n' });
  });
  await page.goto('/');
  await page.getByRole('textbox', { name: '业务问题' }).fill('统计订单');
  await page.getByRole('button', { name: '发送问题' }).click();
  await expect(page.getByRole('alert')).toContainText('503');
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await expect(page.getByText('完成', { exact: true })).toBeVisible();
  expect(attempts).toBe(2);
});
