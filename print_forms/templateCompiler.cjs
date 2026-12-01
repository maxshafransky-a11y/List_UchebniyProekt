const Handlebars = require('handlebars');

// Адаптация services/htmltopdf/backend/src/services/templateCompiler.ts.
function renderHtmlDocument({ html, css, data }) {
  const trimmed = html.trim();
  const hasHtmlTag = trimmed.toLowerCase().includes('<html') && trimmed.toLowerCase().includes('</html>');
  const source = hasHtmlTag ? trimmed : `<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8" /><title>Document</title><style>
${css || ''}
</style></head><body>
${html}
</body></html>`;
  return Handlebars.compile(source)(data ?? {});
}
module.exports = { renderHtmlDocument };
