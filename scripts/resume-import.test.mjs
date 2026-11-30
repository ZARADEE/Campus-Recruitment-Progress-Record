import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Exercise the application's actual rendering and click handlers with an in-memory
// desktop bridge. No file picker or personal resume data is needed.
const html = readFileSync(process.env.CAMPUS_RESUME_TEST_HTML || new URL('../index.html', import.meta.url), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1]
  .replace(/\s+render\(\);\s+initializeDesktop\(\);\s*$/, '');
const clone = value => JSON.parse(JSON.stringify(value));
const oldResume = { id: 'old', name: '前端简历', targetRole: '前端工程师', content: '旧简历的前端项目', originalFile: '前端.docx', updatedAt: '2026-11-30' };
const backendResume = { id: 'backend', name: '后端简历', targetRole: 'Java 后端工程师', content: '张三\n求职意向：Java 后端工程师\n订单系统', originalFile: '后端.docx', updatedAt: '2026-11-30' };
const algorithmResume = { id: 'algorithm', name: '算法简历', targetRole: '算法工程师', content: '李四\n求职意向：算法工程师\n图像识别', originalFile: '算法.docx', updatedAt: '2026-11-30' };

function setup(initial = [oldResume]) {
  const records = new Map(initial.map(item => [item.id, clone(item)]));
  const imports = [];
  const calls = [];
  const listeners = new Map();
  const nodes = new Map();
  const timers = new Map();
  let timerId = 0;
  let saveError = false;
  const decode = text => text.replace(/&(amp|lt|gt|quot|#39);/g, (_, key) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" }[key]));
  const element = () => ({ dataset: {}, style: {}, value: '', textContent: '', parentElement: { setAttribute() {} }, addEventListener() {}, setAttribute() {}, removeAttribute() {}, querySelector: () => element(), classList: { add() {}, remove() {}, toggle() {} } });
  const main = element();
  Object.defineProperty(main, 'innerHTML', {
    set(markup) {
      for (const id of ['resume-name', 'resume-target-role', 'resume-content']) nodes.delete(`#${id}`);
      for (const id of ['resume-name', 'resume-target-role']) {
        const match = markup.match(new RegExp(`<input id="${id}" value="([^"]*)"`));
        if (match) nodes.set(`#${id}`, { ...element(), value: decode(match[1]) });
      }
      const content = markup.match(/<textarea id="resume-content"([^>]*)>([\s\S]*?)<\/textarea>/);
      if (content) nodes.set('#resume-content', { ...element(), value: decode(content[2]), dataset: { resumeId: content[1].match(/data-resume-id="([^"]*)"/)?.[1] } });
    },
  });
  nodes.set('#main-content', main);
  const document = {
    body: element(),
    querySelector(selector) {
      if (selector.startsWith('#resume-') && ['#resume-content', '#resume-name', '#resume-target-role'].includes(selector)) return nodes.get(selector) || null;
      if (!nodes.has(selector)) nodes.set(selector, element());
      return nodes.get(selector);
    },
    querySelectorAll: () => [],
    addEventListener(name, handler) {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(handler);
    },
  };
  async function invoke(command, args) {
    calls.push({ command, args: args && clone(args) });
    if (command === 'list_jobs' || command === 'list_knowledge_documents') return [];
    if (command === 'list_resumes') return clone([...records.values()]);
    if (command === 'import_resume') {
      const imported = imports.shift();
      if (!imported) return null;
      records.set(imported.id, clone(imported));
      return clone(imported);
    }
    if (command === 'save_resume') {
      if (saveError) throw new Error('Simulated save failure');
      assert(records.has(args.resumeId), 'Saving must reference an existing resume');
      Object.assign(records.get(args.resumeId), { name: args.name, targetRole: args.targetRole, content: args.content });
      return;
    }
    if (command === 'delete_resume') { records.delete(args.resumeId); return; }
    throw new Error(`Unexpected command: ${command}`);
  }
  const context = vm.createContext({
    document,
    window: { __TAURI__: { core: { invoke } }, scrollTo() {}, confirm: () => true },
    localStorage: { getItem: () => null },
    setTimeout(callback) { const id = ++timerId; timers.set(id, callback); return id; },
    clearTimeout(id) { timers.delete(id); },
  });
  const run = code => vm.runInContext(code, context);
  run(script);
  run(`resumes = ${JSON.stringify([...records.values()])}; selectedResumeId = resumes[0]?.id || null; activeView = 'resumes'; jobs = []; opportunities = []; render();`);
  return {
    records, imports, calls, run,
    failSaves() { saveError = true; },
    field(id) { return nodes.get(`#${id}`); },
    async click(action, resumeId) {
      const button = { dataset: { action, resumeId }, disabled: false };
      const target = { closest: selector => selector === '[data-action]' ? button : null };
      for (const handler of listeners.get('click') || []) await handler({ target });
      await run('typeof resumeSaveQueue === "undefined" ? Promise.resolve() : resumeSaveQueue');
    },
    async edit(id, value) {
      const target = nodes.get(`#${id}`);
      target.id = id;
      target.value = value;
      target.matches = selector => selector.split(',').map(item => item.trim()).includes(`#${id}`);
      for (const handler of listeners.get('input') || []) await handler({ target });
    },
    async flushTimers() {
      const callbacks = [...timers.values()]; timers.clear();
      for (const callback of callbacks) await callback();
      await run('typeof resumeSaveQueue === "undefined" ? Promise.resolve() : resumeSaveQueue');
    },
  };
}

test('importing two different resumes displays and persists each file without copying the previous editor', async () => {
  const app = setup();
  await app.edit('resume-content', '旧简历尚未自动保存的修改');
  app.imports.push(backendResume, algorithmResume);
  for (const imported of [backendResume, algorithmResume]) {
    await app.click('import-resume');
    await app.flushTimers();
    assert.equal(app.field('resume-name').value, imported.name);
    assert.equal(app.field('resume-content').value, imported.content);
    assert.equal(app.run('selectedResumeId'), imported.id);
    assert.deepEqual(app.records.get(imported.id), imported);
  }
  assert.equal(app.records.get('old').content, '旧简历尚未自动保存的修改');
  await app.click('select-resume', 'backend');
  assert.equal(app.field('resume-content').value, backendResume.content);
  await app.click('select-resume', 'old');
  assert.equal(app.field('resume-content').value, '旧简历尚未自动保存的修改');
});

test('saving binds to the rendered editor even if the selected ID has changed', async () => {
  const app = setup([oldResume, backendResume]);
  app.run('selectedResumeId = "backend"');
  await app.edit('resume-content', '只能属于旧简历的编辑内容');
  await app.run('persistResumeEditor(false)');
  assert.equal(app.records.get('old').content, '只能属于旧简历的编辑内容');
  assert.equal(app.records.get('backend').content, backendResume.content);
});

test('canceling import preserves the current selection and edits', async () => {
  const app = setup();
  await app.edit('resume-name', '我的前端简历');
  await app.click('import-resume');
  assert.equal(app.records.size, 1);
  assert.equal(app.run('selectedResumeId'), 'old');
  assert.equal(app.records.get('old').name, '我的前端简历');
});

test('importing the first resume works with an empty list', async () => {
  const app = setup([]);
  app.imports.push(backendResume);
  await app.click('import-resume');
  assert.equal(app.field('resume-content').value, backendResume.content);
  assert.equal(app.records.size, 1);
});

test('failed saves keep the existing editor and prevent importing or switching', async () => {
  const app = setup([oldResume, backendResume]);
  app.failSaves();
  app.imports.push(algorithmResume);
  await app.click('import-resume');
  await app.click('select-resume', 'backend');
  assert.equal(app.calls.some(call => call.command === 'import_resume'), false);
  assert.equal(app.run('selectedResumeId'), 'old');
  assert.equal(app.field('resume-content').value, oldResume.content);
});

test('deleting the selected resume clears its autosave and selects the remaining one', async () => {
  const app = setup([oldResume, backendResume]);
  await app.edit('resume-content', '即将删除的内容');
  await app.click('delete-resume', 'old');
  await app.flushTimers();
  assert.equal(app.records.has('old'), false);
  assert.equal(app.field('resume-content').value, backendResume.content);
  assert.equal(app.run('selectedResumeId'), 'backend');
  await app.click('delete-resume', 'backend');
  assert.equal(app.records.size, 0);
  assert.equal(app.run('selectedResumeId'), null);
  assert.equal(app.field('resume-content'), undefined);
});
