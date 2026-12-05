export type ReceiptFields = {supplier: string; date: string; total: string; description: string; purchaseType: string};

const monthNames = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december'];
// Month names or their usual abbreviations only, so words such as "Market" or "Mayor" are never read as months.
const monthWord = '(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\\.?';
const monthFirst = new RegExp(`\\b${monthWord}\\s+(\\d{1,2})(?:st|nd|rd|th)?,?\\s+(20\\d\\d)\\b`, 'gi');
const dayFirst = new RegExp(`\\b(\\d{1,2})(?:st|nd|rd|th)?[\\s-]+${monthWord}[\\s,-]+(20\\d\\d)\\b`, 'gi');
const totalLabel = /^(?:grand\s+total|amount\s+(?:paid|due|charged)|total(?:\s+(?:paid|due|cad))?)\b\s*[:=]?\s*/i;
const canadianAmount = /^(?:CAD\s*)?\$?\s*(\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2})(?:\s*CAD)?$/i;
const paymentLine = /^(subtotal|sub total|total|grand total|amount|hst|gst|tax|visa|debit|credit|mastercard|balance|change|discount|cash|payment)\b/i;
// Banner, store, register and copy lines that precede the business name on many receipts.
const notSupplier = /^(receipt|invoice|tax|date|order|phone|tel|fax|www\.|https?:|total|scan|thanks?\b|thank\s+you|welcome|store\b|cashier|register|reg\b|terminal|trans(?:action)?\b|customer\s+copy|merchant\s+copy|copy\b|sale\b|duplicate|gst|hst|business\s+(?:no|number))/i;
const kinds = {
  'Fresh produce': /\b(apples?|bananas?|berries|carrots?|tomato(?:es)?|potato(?:es)?|avocados?)\b/i,
  'Groceries': /\b(milk|eggs?|bread|rice|pasta|oats|flour|cereal|beans|yogou?rt)\b/i,
  'Hygiene products': /\b(soap|sanitary pads?|toothpaste|toothbrush|shampoo)\b/i,
};

const uniqueValue = (items: string[]) => {
  const values = new Set(items.filter(Boolean));
  return values.size === 1 ? [...values][0] : '';
};

const dayKey = (date: Date) => [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-');

function isoDate(year: string, month: string, day: string) {
  const text = year + '-' + month.padStart(2, '0') + '-' + day.padStart(2, '0');
  const parsed = new Date(text + 'T00:00:00Z');
  return Number.isFinite(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === text ? text : '';
}

// Street addresses and phone numbers, but not business names such as "7-Eleven".
const address = /^\d+[a-z]?\s+.*\b(st|street|ave|avenue|rd|road|blvd|boulevard|dr|drive|way|lane|ln|hwy|highway|cres|crescent|ct|court|pl|place|unit|suite)\b\.?/i;
const phone = /^[\d\s().+-]{7,}$/;

function supplierName(line: string) {
  const text = line.replace(/^[^a-z0-9]+|[^a-z0-9.)&']+$/gi, '').replace(/^welcome\s+to\s+/i, '');
  if (address.test(text) || phone.test(text) || notSupplier.test(text) || (text.match(/[a-z]/gi) || []).length < 2) return '';
  return text;
}

export function receiptFields(text: string, today = new Date()): ReceiptFields {
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  const supplier = lines.slice(0, 6).map(supplierName).find(Boolean) || '';
  // A receipt cannot be dated after tomorrow; two-digit years are only resolved within five years.
  const latest = dayKey(new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1));
  const earliest = dayKey(new Date(today.getFullYear() - 5, today.getMonth(), today.getDate()));
  const dates: string[] = [];
  const totals: string[] = [];
  const items: string[] = [];
  const addDate = (date: string) => { if (date && date <= latest) dates.push(date); };
  for (const [index, line] of lines.entries()) {
    for (const match of line.matchAll(/\b(20\d\d)[-/.](\d{1,2})[-/.](\d{1,2})\b/g)) {
      addDate(isoDate(match[1], match[2], match[3]));
    }
    for (const match of line.matchAll(/\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d\d|\d{2})\b/g)) {
      const [, first, second, year] = match;
      // Day-month, month-day and (for two-digit years) year-month-day orders are all in use.
      const readings = new Set([isoDate(year.padStart(4, '20'), second, first), isoDate(year.padStart(4, '20'), first, second),
        ...(year.length === 2 ? [isoDate('20' + first.padStart(2, '0'), second, year)] : [])]
        .filter(date => date && date <= latest && (year.length === 4 || date >= earliest)));
      if (readings.size === 1) addDate([...readings][0]);
    }
    for (const match of line.matchAll(monthFirst)) {
      addDate(isoDate(match[3], String(monthNumber(match[1])), match[2]));
    }
    for (const match of line.matchAll(dayFirst)) {
      addDate(isoDate(match[3], String(monthNumber(match[2])), match[1]));
    }
    const amount = totalLabel.test(line) && canadianAmount.exec(line.replace(totalLabel, '') || lines[index + 1] || '');
    if (amount && Number(amount[1].replaceAll(',', '')) > 0) totals.push(amount[1].replaceAll(',', ''));
    const item = /^([a-z][^$]{2,60}?)\s+\$?\d+[.]\d{2}$/i.exec(line);
    if (item && !paymentLine.test(item[1])) items.push(item[1].trim());
  }
  const description = [...new Set(items)].slice(0, 4).join(', ');
  const possibleTypes = Object.entries(kinds).filter(([, pattern]) => items.some(item => pattern.test(item))).map(([name]) => name);
  return {supplier: supplier.slice(0, 200), date: uniqueValue(dates), total: uniqueValue(totals), description,
    purchaseType: uniqueValue(possibleTypes)};
}

function monthNumber(word: string) {
  return monthNames.findIndex(name => name.startsWith(word.toLowerCase().replace('.', '').slice(0, 3))) + 1;
}
