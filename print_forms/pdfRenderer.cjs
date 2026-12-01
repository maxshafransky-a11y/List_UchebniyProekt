const { chromium } = require('playwright');

// Адаптация services/htmltopdf/backend/src/services/pdfRenderer.ts.
const ALLOWED_RESOURCE_PROTOCOLS = new Set(['about:', 'blob:', 'data:']);
const RENDER_TIMEOUT_MS = 15_000;
function isAllowedResourceUrl(value) {
  try { return ALLOWED_RESOURCE_PROTOCOLS.has(new URL(value).protocol); } catch { return false; }
}
async function renderPdfFromHtml(html, options = {}) {
  const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-setuid-sandbox'], timeout: RENDER_TIMEOUT_MS });
  try {
    const page = await browser.newPage({ javaScriptEnabled: false });
    page.setDefaultTimeout(RENDER_TIMEOUT_MS);
    await page.route('**/*', async route => {
      if (isAllowedResourceUrl(route.request().url())) await route.continue();
      else await route.abort('blockedbyclient');
    });
    await page.setContent(html, { waitUntil: 'load', timeout: RENDER_TIMEOUT_MS });
    return await page.pdf({ format: options.format || 'A4', landscape: options.landscape, margin: options.margin,
      printBackground: options.printBackground ?? true, scale: options.scale });
  } finally { await browser.close(); }
}
module.exports = { isAllowedResourceUrl, renderPdfFromHtml };
