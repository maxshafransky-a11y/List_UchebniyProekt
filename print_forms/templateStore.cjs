// Локальное хранилище для маршрутов templates; исходник: backend/src/services/templateStore.ts и templatePaths.ts.
const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');

function error(status, message) { return Object.assign(new Error(message), { status }); }
function validId(id) {
  return typeof id === 'string' && /^[a-z0-9а-яё_-]{1,100}$/iu.test(id) && !/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(id);
}
function makeStore(root) {
  root = path.resolve(root);
  let queue = Promise.resolve();
  const serial = fn => { const next = queue.then(fn, fn); queue = next.catch(() => {}); return next; };
  async function file(id) {
    if (!validId(id)) throw error(400, 'Invalid template id');
    await fs.mkdir(root, { recursive: true });
    const target = path.join(root, `${id}.json`);
    try { if (!(await fs.lstat(target)).isFile()) throw error(400, 'Invalid template file'); }
    catch (e) { if (e.code !== 'ENOENT') throw e; }
    return target;
  }
  async function get(id) {
    try { return JSON.parse(await fs.readFile(await file(id), 'utf8')); }
    catch (e) { if (e.code === 'ENOENT') throw error(404, 'Template not found'); throw e; }
  }
  function summary(t, updatedAt) { return { id: t.id, name: t.meta.name, engineVersion: t.meta.engineVersion, updatedAt }; }
  async function list() {
    await fs.mkdir(root, { recursive: true });
    const out = [];
    for (const entry of await fs.readdir(root, { withFileTypes: true })) {
      if (!entry.isFile() || !entry.name.endsWith('.json')) continue;
      const id = entry.name.slice(0, -5);
      try { const t = await get(id); out.push(summary(t, (await fs.stat(await file(id))).mtime.toISOString())); } catch { /* skip invalid records */ }
    }
    return out.sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
  }
  const create = input => serial(async () => {
    if (typeof input.name !== 'string' || !input.name.trim()) throw error(400, 'name обязательное поле');
    const name = input.name.trim();
    const id = input.id || name.toLowerCase().replace(/[^a-z0-9а-яё_-]+/giu, '-').replace(/^-+|-+$/g, '') || Date.now().toString();
    const target = await file(id);
    const t = { id, html: `<h1>${name.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')}</h1>`, css: '', testData: {}, meta: { name, engineVersion: 'v1', format: 'A4' } };
    try { await fs.writeFile(target, JSON.stringify(t, null, 2), { flag: 'wx' }); } catch (e) { if (e.code === 'EEXIST') throw error(409, 'Template already exists'); throw e; }
    return summary(t, (await fs.stat(target)).mtime.toISOString());
  });
  const save = (id, input) => serial(async () => {
    const old = await get(id);
    if (typeof input.html !== 'string' || typeof input.css !== 'string') throw error(400, 'html and css must be strings');
    const newId = input.newId || id;
    const target = await file(newId);
    const t = { id: newId, html: input.html, css: input.css, testData: input.testData ?? {}, meta: { ...old.meta, ...input.meta } };
    if (newId !== id) {
      try { await fs.writeFile(target, JSON.stringify(t, null, 2), { flag: 'wx' }); } catch (e) { if (e.code === 'EEXIST') throw error(409, 'Template already exists'); throw e; }
      await fs.unlink(await file(id));
    } else {
      const temp = path.join(root, `.write-${crypto.randomUUID()}.tmp`);
      try { await fs.writeFile(temp, JSON.stringify(t, null, 2), { flag: 'wx' }); await fs.rename(temp, target); }
      finally { await fs.rm(temp, { force: true }); }
    }
    return newId;
  });
  const remove = id => serial(async () => { await get(id); await fs.unlink(await file(id)); });
  return { list, get, create, save, remove };
}
module.exports = { makeStore };
