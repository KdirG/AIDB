import { test, expect, type Page } from '@playwright/test';

async function setupApiMocks(page: Page, options?: { delayQuerySseMs?: number; onCancel?: (url: string) => void }) {
  await page.route('http://localhost:8089/**', async (route) => {
    const request = route.request();
    const url = request.url();
    const method = request.method();

    if (url.endsWith('/api/v1/auth/login') && method === 'POST') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          token: 'mock-jwt-token',
          username: 'admin',
          role: 'ADMIN',
        }),
      });
      return;
    }

    if (url.endsWith('/api/v1/history') && method === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([]),
      });
      return;
    }

    if (url.endsWith('/api/v1/connect') && method === 'POST') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ requestId: 'conn-123' }),
      });
      return;
    }

    if (url.includes('/api/sse/subscribe/conn-123')) {
      const sseBody =
        'event: query_result\n' +
        'data: ' +
        JSON.stringify({
          status: 'SUCCESS',
          databaseId: 1,
          dbName: 'Northwind',
        }) +
        '\n\n';
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream; charset=utf-8',
        headers: {
          'Cache-Control': 'no-cache',
          Connection: 'keep-alive',
        },
        body: sseBody,
      });
      return;
    }

    if (url.endsWith('/api/v1/query') && method === 'POST') {
      const body = request.postDataJSON() as { requestId?: string } | null;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ requestId: body?.requestId || 'req-e2e-1' }),
      });
      return;
    }

    if (url.includes('/api/sse/subscribe/') && !url.includes('conn-123')) {
      if (options?.delayQuerySseMs) {
        await new Promise((resolve) => setTimeout(resolve, options.delayQuerySseMs));
      }
      const sseBody =
        'event: query_result\n' +
        'data: ' +
        JSON.stringify({
          status: 'SUCCESS',
          generatedSql: 'SELECT TOP 2 Id, Name FROM Customers',
          answer: '2 müşteri kaydı getirildi.',
          resultData: [
            { Id: 1, Name: 'Ali Yilmaz' },
            { Id: 2, Name: 'Ayse Demir' },
          ],
          executionTime: 120,
        }) +
        '\n\n';
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream; charset=utf-8',
        headers: {
          'Cache-Control': 'no-cache',
          Connection: 'keep-alive',
        },
        body: sseBody,
      });
      return;
    }

    if (url.includes('/api/v1/query/cancel/') && method === 'POST') {
      options?.onCancel?.(url);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'CANCELLED' }),
      });
      return;
    }

    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({}),
    });
  });
}

async function loginAsAdmin(page: Page) {
  await page.goto('/login');
  await page.getByPlaceholder('admin').fill('admin');
  await page.getByPlaceholder('••••••••').fill('password');
  await page.locator('button[type="submit"]').click();
  await page.waitForURL('**/');
}

async function connectDatabaseAsAdmin(page: Page) {
  // Open DatabaseModal from sidebar
  await page.getByRole('button', { name: /Yeni Bağlantı Kur|New Connection|Connect/i }).click();
  await page.getByPlaceholder('Örn: MasterDB').fill('Northwind');
  await page.getByRole('button', { name: /Bağlan|Connect/i }).last().click();
  await expect(page.getByText(/NORTHWIND/i).first()).toBeVisible({ timeout: 10000 });
}

test.describe('AIDB End-to-End Flows', () => {
  test('Login page supports EN/TR language switch and redirects to dashboard', async ({ page }) => {
    await setupApiMocks(page);
    await page.goto('/login', { waitUntil: 'networkidle' });

    // Switch to English
    const trBtn = page.getByRole('button', { name: /^tr$/i });
    await trBtn.focus();
    await page.keyboard.press('Enter');
    await page.getByRole('menuitem', { name: 'English' }).click();
    await expect(page.getByText('Sign in to your database assistant')).toBeVisible();

    // Switch back to Turkish
    const enBtn = page.getByRole('button', { name: /^en$/i });
    await enBtn.focus();
    await page.keyboard.press('Enter');
    await page.getByRole('menuitem', { name: 'Türkçe' }).click();
    await expect(page.getByText('Veritabanı asistanınıza giriş yapın')).toBeVisible();

    await page.getByPlaceholder('admin').fill('admin');
    await page.getByPlaceholder('••••••••').fill('password');
    await page.locator('button[type="submit"]').click();
    await page.waitForURL('**/');
    await expect(page.getByText('AIDB Intelligence')).toBeVisible();
  });

  test('Admin connects DB, executes Smart Mode query, renders DataTable & localized ActionBar', async ({ page }) => {
    await setupApiMocks(page);
    await loginAsAdmin(page);
    await connectDatabaseAsAdmin(page);

    const textarea = page.locator('textarea');
    await textarea.fill('İlk 2 müşteriyi getir');
    await page.locator('form button[type="submit"]').click();

    await expect(page.getByText('2 müşteri kaydı getirildi.')).toBeVisible({ timeout: 10000 });
    await expect(page.getByText('Ali Yilmaz')).toBeVisible();
    await expect(page.getByText("Excel'e Aktar")).toBeVisible();
    await expect(page.getByText('Grafik Oluştur')).toBeVisible();
    await expect(page.getByText('Tablo Geçmişini Gör')).toBeVisible();

    // Switch UI to English and verify ActionBar updates
    const sidebarTrBtn = page.locator('aside').getByRole('button', { name: /^tr$/i });
    await sidebarTrBtn.focus();
    await page.keyboard.press('Enter');
    await page.getByRole('menuitem', { name: 'English' }).click();
    await expect(page.getByText('Export to Excel')).toBeVisible();
    await expect(page.getByText('Generate Chart')).toBeVisible();
    await expect(page.getByText('View Table History')).toBeVisible();
  });

  test('Clicking Stop during loading sends backend cancel request', async ({ page }) => {
    let cancelUrl = '';
    await setupApiMocks(page, {
      delayQuerySseMs: 4000,
      onCancel: (url) => {
        cancelUrl = url;
      },
    });

    await loginAsAdmin(page);
    await connectDatabaseAsAdmin(page);

    const textarea = page.locator('textarea');
    await textarea.fill('Uzun süren sorgu');
    await page.locator('form button[type="submit"]').click();

    await expect(page.getByText(/Veriler analiz ediliyor|Analyzing data/i)).toBeVisible({ timeout: 5000 });

    // Click Stop button (same submit button while isLoading is true)
    await page.locator('form button[type="submit"]').click();

    await expect.poll(() => cancelUrl).toContain('/api/v1/query/cancel/');
    await expect(page.getByText(/Veriler analiz ediliyor|Analyzing data/i)).toBeHidden();
    await expect(page.getByText(/Sorgu kullanıcı tarafından iptal edildi|Query was cancelled by user/i).first()).toBeVisible();
    await expect(textarea).toBeEnabled();
  });
});
