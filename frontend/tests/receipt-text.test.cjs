const assert = require('node:assert/strict');
const test = require('node:test');
const {receiptFields} = require('../.test-build/receipt-text.cjs');

// Fixed "today" so date plausibility checks do not depend on when the tests run.
const today = new Date(2026, 11, 5);
const read = text => receiptFields(text, today);
const blank = {supplier: '', date: '', total: '', description: '', purchaseType: ''};

test('suggests a supplier, readable date and clearly labelled CAD total', () => {
  const text = 'TAX INVOICE\nFictional Food Shop\nSept 21, 2026\nApples 10.20\nSubtotal $1,230.00\nTOTAL\nCAD $1,250.20';
  assert.deepEqual(read(text), {supplier: 'Fictional Food Shop', date: '2026-09-21', total: '1250.20',
    description: 'Apples', purchaseType: 'Fresh produce'});
});

test('leaves ambiguous dates and totals for the reviewer', () => {
  const text = 'Example Shop\nDate 10/11/26\nTOTAL $18.00\nAMOUNT PAID $12.50';
  assert.deepEqual(read(text), {...blank, supplier: 'Example Shop'});
});

test('rejects an invalid date and a total in a different currency', () => {
  const text = 'Example Shop\n2026-02-31\nGrand total USD $8.00';
  assert.deepEqual(read(text), {...blank, supplier: 'Example Shop'});
});

test('skips banners, store numbers, addresses and phone numbers when choosing the supplier', () => {
  for (const header of ['*** WELCOME ***', 'Store #0421', '123 Main Street', '(902) 555-0100', 'Cashier: Sam', 'Customer copy']) {
    assert.equal(read(header + '\nFictional Market\n2026-11-01\nTOTAL $12.00').supplier, 'Fictional Market', header);
  }
  assert.equal(read('WELCOME TO FICTIONAL FOODS\n2026-11-01').supplier, 'FICTIONAL FOODS');
  assert.equal(read('7-Eleven Fictional\n2026-11-01').supplier, '7-Eleven Fictional');
});

test('reads two-digit years only when one reading is plausible', () => {
  assert.equal(read('Fictional Grocer\n26-11-01 14:32\nTOTAL $4.99').date, '2026-11-01');
  assert.equal(read('Fictional Grocer\n01/11/26').date, '');
  // Mid-October, 10/11/26 can only be 11 October: 10 November has not happened yet.
  assert.equal(receiptFields('Fictional Grocer\n10/11/26', new Date(2026, 9, 20)).date, '2026-10-11');
});

test('ignores future dates and words that only resemble month names', () => {
  assert.equal(read('Fictional Market\nBest before 2031-01-01\nTOTAL $12.00').date, '');
  assert.equal(read('Fictional Market\nBest before 2031-01-01\n2026-11-01').date, '2026-11-01');
  assert.equal(read('Fictional Market\nMarket 12, 2026 promo\n2026-11-01').date, '2026-11-01');
});

test('reads day-first month names and repeated dates', () => {
  assert.equal(read('Fictional Market\n1 Nov 2026').date, '2026-11-01');
  assert.equal(read('Fictional Market\n01-Nov-2026\nNovember 1st, 2026').date, '2026-11-01');
  assert.equal(read('Fictional Market\n05/05/2026').date, '2026-05-05');
});

test('picks the total, not the subtotal, tax, tender or change', () => {
  const text = 'Fictional Market\n2026-11-01\nMilk 4.00\nSubtotal 40.00\nHST 15% 6.00\nTOTAL 46.00\nDebit 46.00\nChange 0.00\nTotal savings $3.00';
  assert.deepEqual(read(text), {supplier: 'Fictional Market', date: '2026-11-01', total: '46.00', description: 'Milk',
    purchaseType: 'Groceries'});
});
