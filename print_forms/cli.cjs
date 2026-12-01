const fs = require('node:fs/promises');
const { renderHtmlDocument } = require('./templateCompiler.cjs');
const { renderPdfFromHtml } = require('./pdfRenderer.cjs');

async function main() {
  const [templatePath, cssPath, dataPath, outputPath, optionsPath] = process.argv.slice(2);
  if (!templatePath || !cssPath || !dataPath || !outputPath || process.argv.length > 7) {
    throw new Error('Использование: node cli.cjs шаблон.html стиль.css данные.json результат.pdf [параметры.json]');
  }
  const [html, css, dataText, optionsText] = await Promise.all([
    fs.readFile(templatePath, 'utf8'), fs.readFile(cssPath, 'utf8'), fs.readFile(dataPath, 'utf8'),
    optionsPath ? fs.readFile(optionsPath, 'utf8') : '{}'
  ]);
  const document = renderHtmlDocument({ html, css, data: JSON.parse(dataText) });
  const pdf = await renderPdfFromHtml(document, JSON.parse(optionsText));
  await fs.writeFile(outputPath, pdf, { flag: 'wx' });
  console.log(`PDF создан: ${outputPath}`);
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
