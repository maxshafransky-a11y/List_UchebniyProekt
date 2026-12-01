// Локальная адаптация backend/src/routes/{health,templates,preview,generate}.ts.
const http = require('node:http');
const path = require('node:path');
const { makeStore } = require('./templateStore.cjs');
const { renderHtmlDocument } = require('./templateCompiler.cjs');
const { renderPdfFromHtml } = require('./pdfRenderer.cjs');
const args = process.argv.slice(2);
function arg(name, fallback) { const i = args.indexOf(name); return i < 0 ? fallback : args[i + 1]; }
const port = Number(arg('--port', '3001'));
const templatesDir = path.resolve(arg('--templates-dir', path.join(__dirname, 'templates')));
if (!Number.isInteger(port) || port < 0 || port > 65535 || args.some((x, i) => i % 2 === 0 && !['--port', '--templates-dir'].includes(x)) || args.length % 2) {
  console.error('Использование: node server.cjs [--port 3001] [--templates-dir папка]'); process.exit(1);
}
const store = makeStore(templatesDir);
function fail(status, message) { throw Object.assign(new Error(message), { status }); }
function json(res, status, value) { res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'X-Content-Type-Options': 'nosniff' }); res.end(JSON.stringify(value)); }
async function readBody(req) {
  if (!/^application\/json(?:\s*;|$)/i.test(req.headers['content-type'] || '')) fail(415, 'application/json required');
  let bytes = 0; const chunks = [];
  for await (const chunk of req) { bytes += chunk.length; if (bytes > 1024 * 1024) fail(413, 'Request too large'); chunks.push(chunk); }
  let body; try { body = JSON.parse(Buffer.concat(chunks).toString('utf8')); } catch { fail(400, 'Invalid JSON'); }
  if (!body || typeof body !== 'object' || Array.isArray(body)) fail(400, 'JSON object required');
  return body;
}
const server = http.createServer(async (req, res) => {
  try {
    const address = `127.0.0.1:${server.address().port}`;
    if (req.headers.host !== address || (req.headers.origin && req.headers.origin !== `http://${address}`)) fail(403, 'Forbidden');
    const pathname = new URL(req.url, `http://${address}`).pathname;
    if (req.method === 'GET' && pathname === '/health') return json(res, 200, { status: 'ok', port: server.address().port, templatesDir });
    if (req.method === 'GET' && pathname === '/templates') return json(res, 200, await store.list());
    if (req.method === 'POST' && pathname === '/templates') return json(res, 200, await store.create(await readBody(req)));
    const match = /^\/templates\/([^/]+)$/.exec(pathname);
    if (match) {
      let id; try { id = decodeURIComponent(match[1]); } catch { fail(400, 'Invalid template id'); }
      if (req.method === 'GET') return json(res, 200, await store.get(id));
      if (req.method === 'PUT') return json(res, 200, { ok: true, id: await store.save(id, await readBody(req)) });
      if (req.method === 'DELETE') { await store.remove(id); res.writeHead(204); return res.end(); }
    }
    if (req.method === 'POST' && (pathname === '/preview' || pathname === '/generate')) {
      const body = await readBody(req);
      let html, css, data = body.data ?? {}, options = body.options;
      if (body.templateId) {
        const tpl = await store.get(body.templateId);
        html = tpl.html; css = tpl.css;
        if (body.data == null && pathname === '/preview') data = tpl.testData;
        if (!options && tpl.meta.format) options = { format: tpl.meta.format };
      } else if (pathname === '/preview' && typeof body.html === 'string' && typeof body.css === 'string') { html = body.html; css = body.css; }
      else fail(400, 'Either templateId or html+css must be provided');
      if (pathname === '/generate' && (!body.templateId || body.data == null || typeof body.filename !== 'string' || !/^[a-zA-Z0-9_. -]{1,120}$/.test(body.filename))) fail(400, 'templateId, data and safe filename are required');
      const pdf = await renderPdfFromHtml(renderHtmlDocument({ html, css, data }), options);
      res.writeHead(200, { 'Content-Type': 'application/pdf', 'Content-Disposition': pathname === '/preview' ? 'inline; filename="preview.pdf"' : `attachment; filename="${body.filename}"`, 'X-Content-Type-Options': 'nosniff' });
      return res.end(pdf);
    }
    fail(404, 'Not found');
  } catch (e) { if (!res.headersSent) json(res, e.status || 500, { error: e.status ? e.message : 'Internal error' }); else res.destroy(); }
});
server.listen(port, '127.0.0.1', () => console.log(`LISTENING ${server.address().port}`));
