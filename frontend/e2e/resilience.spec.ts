import {test, expect, type Page} from '@playwright/test';

// Each test uses its own fictional academic years so it cannot change the figures other specs check.

async function signIn(page: Page) {
 await page.goto('/');
 await page.getByLabel('Username').fill(process.env.STAFF_USER!);
 await page.getByLabel('Password', {exact: true}).fill(process.env.STAFF_PASSWORD!);
 await page.getByRole('button', {name: 'Sign in'}).click();
 await expect(page.getByRole('heading', {name: 'Overview', exact: true})).toBeVisible();
}

async function call<T = any>(page: Page, path: string, data?: unknown, method = data === undefined ? 'GET' : 'POST'): Promise<T> {
 const response = await page.request.fetch('/api' + path, {method, data, headers: {'X-ASUFC-Request': '1'}});
 expect(response.ok(), await response.text()).toBeTruthy();
 return response.json();
}

async function grant(page: Page, name: string, year: string, cents = 100_000) {
 const funding = await call(page, '/funding', {name, academic_year: year, kind: 'cash', expected_cents: cents, received_cents: cents});
 await call(page, '/budgets', {funding_id: funding.id, program_code: 'ASUFCGR', cents: cents / 2});
 return funding;
}

async function openYear(page: Page, year: string) {
 await page.reload();
 await page.getByLabel('Academic year').selectOption(year);
 await expect(page.getByText('Loading financial records…')).toHaveCount(0);
}

async function recordPurchase(page: Page, supplier: string, amount: string, date: string, source: string) {
 await page.getByRole('button', {name: 'Transactions', exact: true}).click();
 await page.getByLabel('Purchase date').fill(date);
 await page.getByLabel('Supplier', {exact: true}).fill(supplier);
 await page.getByLabel('Purchase type', {exact: true}).fill('Groceries');
 await page.getByLabel('Purchase total (CAD)').fill(amount);
 const option = page.getByLabel('Program / funding').locator('option').filter({hasText: source});
 await page.getByLabel('Program / funding').selectOption(await option.getAttribute('value') || '');
 await page.getByLabel('Amount (CAD)', {exact: true}).fill(amount);
}

// Clicks a submit button several times within one task, before React can re-render it as disabled.
async function clickRepeatedly(page: Page, name: string) {
 await page.evaluate(label => {
  const button = [...document.querySelectorAll('button')].find(item => item.textContent === label) as HTMLButtonElement;
  button.click(); button.click(); button.click();
 }, name);
}

test('rapid repeated clicks record each change once', async ({page}) => {
 const year = '2030-2031';
 await signIn(page);
 await grant(page, 'Rapid fictional seed grant', year);
 await openYear(page, year);
 await page.getByRole('button', {name: 'Funding & grants', exact: true}).click();
 const form = page.locator('section').filter({has: page.getByRole('heading', {name: 'Add funding', exact: true})});
 await form.getByLabel('Funding source', {exact: true}).fill('Rapid fictional grant');
 await form.getByLabel('Total award (CAD)').fill('500');
 await form.getByLabel('Confirmed received (CAD)').fill('500');
 await clickRepeatedly(page, 'Save funding');
 await expect(page.getByText('Record saved successfully.')).toBeVisible();
 const funding = await call<{name: string}[]>(page, '/funding');
 expect(funding.filter(row => row.name === 'Rapid fictional grant')).toHaveLength(1);

 await recordPurchase(page, 'Rapid fictional shop', '12.34', '2030-11-02', 'Rapid fictional seed grant');
 await clickRepeatedly(page, 'Confirm and save purchase');
 await expect(page.getByText('Record saved successfully.')).toBeVisible();
 await expect(page.getByRole('alert')).toHaveCount(0);
 const purchases = await call<{supplier: string}[]>(page, '/transactions');
 expect(purchases.filter(row => row.supplier === 'Rapid fictional shop')).toHaveLength(1);
 const events = await call<{action: string; details: {supplier?: string; name?: string}}[]>(page, '/audit');
 expect(events.filter(event => event.details?.supplier === 'Rapid fictional shop')).toHaveLength(1);
 expect(events.filter(event => event.details?.name === 'Rapid fictional grant')).toHaveLength(1);
});

test('other windows show new records when staff return to them', async ({page, context}) => {
 const year = '2032-2033';
 await signIn(page);
 await grant(page, 'Window fictional grant', year, 100_000);
 await openYear(page, year);
 const cash = page.getByRole('region', {name: 'Cash', exact: true}).locator('.metric').filter({hasText: 'Cash remaining'});
 await expect(cash).toContainText('1,000.00');

 const other = await context.newPage();
 await other.goto('/');
 await expect(other.getByRole('heading', {name: 'Overview', exact: true})).toBeVisible();
 await other.getByLabel('Academic year').selectOption(year);
 await recordPurchase(other, 'Window fictional shop', '250', '2032-11-02', 'Window fictional grant');
 await other.getByRole('button', {name: 'Confirm and save purchase'}).click();
 await expect(other.getByText('Record saved successfully.')).toBeVisible();
 await other.getByRole('button', {name: 'Overview', exact: true}).click();
 await expect(other.getByRole('region', {name: 'Cash', exact: true})).toContainText('750.00');

 // The first window still shows its earlier figures until staff return to it.
 await expect(cash).toContainText('1,000.00');
 await page.evaluate(() => window.dispatchEvent(new Event('focus')));
 await expect(cash).toContainText('750.00');
 await expect(page.getByRole('cell', {name: 'Window fictional shop', exact: true})).toBeVisible();

 // A background refresh keeps work in progress on the page.
 await page.getByRole('button', {name: 'Funding & grants', exact: true}).click();
 const draft = page.locator('section').filter({has: page.getByRole('heading', {name: 'Add funding', exact: true})})
  .getByLabel('Funding source', {exact: true});
 await draft.fill('Draft not yet saved');
 await call(other, '/funding', {name: 'Second window grant', academic_year: year, kind: 'cash', expected_cents: 5_000, received_cents: 5_000});
 await page.evaluate(() => window.dispatchEvent(new Event('focus')));
 await expect(page.getByRole('row').filter({hasText: 'Second window grant'}).first()).toBeVisible();
 await expect(draft).toHaveValue('Draft not yet saved');
 await other.close();
});

test('switching years shows only that year and opens on the current configured year', async ({page}) => {
 const [first, second] = ['2034-2035', '2035-2036'];
 await signIn(page);
 await call(page, '/academic-years', {academic_year: first, starts_on: '2034-07-01', ends_on: '2035-06-30'});
 await call(page, '/academic-years', {academic_year: second, starts_on: '2035-07-01', ends_on: '2036-06-30'});
 await grant(page, 'First-year fictional grant', first, 40_000);
 await grant(page, 'Second-year fictional grant', second, 90_000);
 // On 15 August 2035 a September-to-August calendar would still say 2034-2035,
 // but the configured year that contains the date is 2035-2036.
 await page.clock.setFixedTime(new Date('2035-08-15T12:00:00'));
 await page.reload();
 await expect(page.getByLabel('Academic year')).toHaveValue(second);
 for (const [year, shown, hidden, remaining] of [[second, 'Second-year', 'First-year', '900.00'], [first, 'First-year', 'Second-year', '400.00']]) {
  await page.getByLabel('Academic year').selectOption(year);
  await page.getByRole('button', {name: 'Overview', exact: true}).click();
  await expect(page.getByRole('region', {name: 'Cash', exact: true}).locator('.metric').filter({hasText: 'Cash remaining'})).toContainText(remaining);
  await page.getByRole('button', {name: 'Funding & grants', exact: true}).click();
  await expect(page.getByRole('row').filter({hasText: shown + ' fictional grant'}).first()).toBeVisible();
  await expect(page.getByRole('row').filter({hasText: hidden + ' fictional grant'})).toHaveCount(0);
 }
});

// CSS sizes of common Windows displays and scaling settings, and the desktop window's limits.
const displays = [
 {name: 'desktop window default', width: 1260, height: 850, scale: 1},
 {name: '1366x768 at 100%', width: 1366, height: 768, scale: 1},
 {name: '1920x1080 at 125%', width: 1536, height: 864, scale: 1.25},
 {name: '1920x1080 at 150%', width: 1280, height: 720, scale: 1.5},
 {name: '2560x1440 at 175%', width: 1463, height: 823, scale: 1.75},
 {name: '1024x768 at 100%', width: 1024, height: 768, scale: 1},
 {name: '1280x720 window at 200%', width: 640, height: 360, scale: 2},
 {name: 'desktop window minimum', width: 380, height: 520, scale: 1},
];
const pages = ['Overview', 'Funding & grants', 'Programs & budgets', 'Transactions', 'History', 'Audit log', 'Reports',
 'Financial insights', 'Assistant', 'Academic years', 'Reconciliation', 'Excel import', 'Account'];

for (const display of displays) {
 test(`every page fits ${display.name}`, async ({browser}) => {
  const context = await browser.newContext({viewport: {width: display.width, height: display.height}, deviceScaleFactor: display.scale});
  const page = await context.newPage();
  await signIn(page);
  for (const name of pages) {
   const link = page.getByRole('button', {name, exact: true});
   await link.scrollIntoViewIfNeeded();
   await link.click();
   const heading = page.getByRole('heading', {name, exact: true, level: 1});
   await expect(heading).toBeVisible();
   await expect(page.getByText('Loading financial records…')).toHaveCount(0);
   const overflow = await page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    // Wide tables scroll inside their own frame; nothing else may extend past the window.
    const outside = [...document.querySelectorAll('main *')].filter(element => {
     if (element.closest('.tablewrap')) return false;
     const box = element.getBoundingClientRect();
     return box.width > 0 && (box.right > width + 1 || box.left < -1);
    }).map(element => element.tagName + (element.textContent || '').slice(0, 40));
    return {page: document.documentElement.scrollWidth - width, outside: outside.slice(0, 5)};
   });
   expect(overflow, `${name} at ${display.name}`).toEqual({page: 0, outside: []});
   await expect(page.getByLabel('Academic year', {exact: true})).toBeInViewport({ratio: display.width < 600 ? 0 : 1});
   if (process.env.LAYOUT_SCREENSHOTS) {
    await page.screenshot({path: `${process.env.LAYOUT_SCREENSHOTS}/${display.name.replace(/\W+/g, '-')}-${name.replace(/\W+/g, '-')}.png`, fullPage: true});
   }
  }
  await context.close();
 });
}
