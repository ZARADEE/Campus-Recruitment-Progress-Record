import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

// Uses a separate browser profile; never touches the desktop application's storage.
const port = 9351;
const profile = path.resolve('.toolchain/chrome-todos');
await mkdir(profile, { recursive: true });
const browser = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [
  '--headless=new', '--disable-gpu', '--disable-extensions', '--no-first-run', '--no-default-browser-check',
  `--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, 'http://127.0.0.1:1420/',
], { windowsHide: true, stdio: 'ignore' });
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
let ws;
try {
  let target;
  for (let i = 0; i < 60; i++) {
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page'); } catch {}
    if (target) break;
    await delay(200);
  }
  assert(target, 'Chrome debugging endpoint is available');
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  let id = 0;
  const pending = new Map();
  const errors = [];
  ws.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.method === 'Runtime.exceptionThrown') errors.push(message.params.exceptionDetails);
    if (!message.id) return;
    const task = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) task.reject(message.error); else task.resolve(message.result);
  };
  const cdp = (method, params = {}) => new Promise((resolve, reject) => {
    pending.set(++id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async expression => {
    const result = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const until = async expression => {
    for (let i = 0; i < 80; i++) {
      if (await evaluate(expression)) return;
      await delay(100);
    }
    throw new Error(`Timed out: ${expression}`);
  };
  const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const resize = (width, height) => cdp('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
  await cdp('Runtime.enable');
  await cdp('Page.enable');
  await resize(1440, 900);
  await until('typeof todoItems !== "undefined"');
  await evaluate(`(() => {
    localStorage.clear();
    const today = localDateKey(new Date());
    const prior = new Date(); prior.setDate(prior.getDate() - 1);
    const yesterday = localDateKey(prior);
    const older = new Date(prior); older.setDate(older.getDate() - 1);
    todoItems = [
      {id:'legacy',title:'往日完成',note:'<script>unsafe</script>',quadrant:'do',due:yesterday,repeat:'once',done:true},
      {id:'unknown',title:'无日期旧记录',quadrant:'later',repeat:'once',done:true},
      {id:'overdue',title:'过期待处理',quadrant:'do',due:yesterday,repeat:'once',done:false},
      {id:'once',title:'今日一次任务',quadrant:'plan',due:today,repeat:'once',done:false},
      {id:'daily',title:'每日准备',quadrant:'plan',due:today,repeat:'daily',done:false},
      {id:'weekly',title:'每周复盘',quadrant:'delegate',due:today,repeat:'weekly',done:false},
      {id:'legacy-repeat',title:'已有周期记录',quadrant:'later',due:today,repeat:'daily',done:false,lastDone:older.toISOString()},
      ...['do','plan','delegate','later'].flatMap(quadrant => Array.from({length:25}, (_,i) => ({id:quadrant+i,title:'滚动任务 '+i,quadrant,due:today,repeat:'once',done:false})))
    ];
    flushTodoSave();
  })()`);
  await cdp('Page.reload');
  await until('typeof todoItems !== "undefined" && todoItems.some(t => t.id === "legacy")');
  await click('[data-view="todos"]');
  assert.equal(await evaluate('document.querySelector(".todo-grid [data-todo-id=legacy]")'), null);
  assert.equal(await evaluate('document.querySelector(".todo-history-drawer").inert'), true);
  assert.equal(await evaluate('getComputedStyle(document.querySelector(".todo-history-drawer")).visibility'), 'hidden');
  assert.equal(await evaluate('document.querySelectorAll(".todo-history-item").length'), 3);
  assert(await evaluate('!!document.querySelector(".todo-grid [data-todo-id=overdue]")'));
  await evaluate('document.querySelector("#todo-title").value = "尚未提交的内容"');
  await click('[data-action=toggle-todo-history]');
  assert.equal(await evaluate('document.querySelector(".todo-history-toggle").getAttribute("aria-expanded")'), 'true');
  assert.equal(await evaluate('document.querySelector("#todo-title").value'), '尚未提交的内容');
  assert.equal(await evaluate('document.querySelector(".todo-history-item script")'), null);
  await cdp('Input.dispatchKeyEvent', { type:'keyDown', key:'Escape', code:'Escape', windowsVirtualKeyCode:27 });
  assert.equal(await evaluate('document.querySelector(".todo-history-drawer").inert'), true);
  assert(await evaluate('document.activeElement.classList.contains("todo-history-toggle")'));
  for (const item of ['once', 'daily', 'weekly']) await click(`[data-action=toggle-todo][data-todo-id=${item}]`);
  assert(await evaluate('todoItems.find(t => t.id === "once").completedAt && todoItems.find(t => t.id === "once").done'));
  assert.equal(await evaluate('todoItems.filter(t => t.sourceId === "daily").length'), 1);
  assert.equal(await evaluate('todoItems.filter(t => t.sourceId === "weekly").length'), 1);
  assert(await evaluate('todoItems.find(t => t.id === "daily").due > localDateKey(new Date())'));
  assert(await evaluate('!!document.querySelector(".todo-grid [data-todo-id=once]")'), 'Today stays visible');
  await until('JSON.parse(localStorage.getItem(todoStorageKey)).some(t => t.id === "once" && t.done)');
  await cdp('Page.reload');
  await until('typeof todoItems !== "undefined" && todoItems.some(t => t.id === "once" && t.done)');
  await click('[data-view=todos]');
  assert.equal(await evaluate('todoItems.filter(t => t.sourceId === "legacy-repeat").length'), 1, 'Migration is idempotent');
  assert.equal(await evaluate('todoItems.filter(t => t.sourceId === "daily").length'), 1, 'Reload preserves each occurrence once');

  // Exercise period recurrence through the real forms and completion handlers.
  await evaluate('localStorage.setItem("todos-period-test-baseline", JSON.stringify(todoItems))');
  const change = (selector, value) => evaluate(`(() => { const field=document.querySelector(${JSON.stringify(selector)}); field.value=${JSON.stringify(value)}; field.dispatchEvent(new Event('change',{bubbles:true})); })()`);
  const today = await evaluate('localDateKey(new Date())');
  const later = days => evaluate(`(() => {const date=new Date(); date.setDate(date.getDate()+${days}); return localDateKey(date);})()`);
  const end = await later(14);
  await change('#todo-repeat', 'period');
  assert.equal(await evaluate('document.querySelector("#todo-period-fields").hidden'), false);
  assert.equal(await evaluate('document.querySelector("#todo-due-field").hidden'), true);
  await change('#todo-title', '周期面试练习');
  await change('#todo-period-start', today);
  await change('#todo-period-end', end);
  await change('#todo-period-interval', '3');
  await evaluate('document.querySelector("#todo-form").requestSubmit()');
  const periodId = await evaluate('todoItems.find(t => t.title === "周期面试练习").id');
  assert.equal(await evaluate(`todoItems.find(t => t.id === ${JSON.stringify(periodId)}).due`), today);
  await click(`[data-action=toggle-todo][data-todo-id="${periodId}"]`);
  assert.equal(await evaluate(`todoItems.find(t => t.id === ${JSON.stringify(periodId)}).due`), await later(3));
  assert.equal(await evaluate(`todoItems.filter(t => t.sourceId === ${JSON.stringify(periodId)}).length`), 1);
  await click(`[data-action=edit-todo-repeat][data-todo-id="${periodId}"]`);
  assert.equal(await evaluate('document.querySelector("#todo-edit-period-start").type'), 'date');
  await evaluate('document.querySelector("#todo-repeat-settings-form").requestSubmit()');
  assert.equal(await evaluate(`todoItems.find(t => t.id === ${JSON.stringify(periodId)}).due`), await later(3), 'Saving unchanged settings does not repeat a completed date');
  await click(`[data-action=edit-todo-repeat][data-todo-id="${periodId}"]`);
  await change('#todo-edit-period-interval', '2');
  await evaluate('document.querySelector("#todo-repeat-settings-form").requestSubmit()');
  assert.equal(await evaluate(`todoItems.find(t => t.id === ${JSON.stringify(periodId)}).due`), await later(2));
  assert.equal(await evaluate(`todoItems.filter(t => t.sourceId === ${JSON.stringify(periodId)}).length`), 1, 'Editing keeps the completion record');
  await change('#todo-title', '保留输入中的任务');
  await change('#todo-repeat-filter', 'period');
  assert.equal(await evaluate('document.querySelector("#todo-title").value'), '保留输入中的任务');
  assert.equal(await evaluate('document.querySelectorAll(".todo-item").length'), 2);
  await change('#global-search', '周期面试');
  await evaluate('document.querySelector("#global-search").dispatchEvent(new Event("input", {bubbles:true}))');
  assert.equal(await evaluate('document.querySelectorAll(".todo-item").length'), 2, 'Search combines with recurrence filter');
  await change('#todo-repeat-filter', 'once');
  assert.equal(await evaluate('document.querySelectorAll(".todo-item").length'), 0);
  await change('#global-search', '');
  await evaluate('document.querySelector("#global-search").dispatchEvent(new Event("input", {bubbles:true})); flushTodoSave()');
  await cdp('Page.reload');
  await until(`typeof todoItems !== "undefined" && todoItems.some(t => t.id === ${JSON.stringify(periodId)})`);
  await click('[data-view=todos]');
  assert.equal(await evaluate(`todoItems.find(t => t.id === ${JSON.stringify(periodId)}).repeatInterval`), 2, 'Custom rule persists after reload');

  await change('#todo-repeat', 'period');
  await change('#todo-title', '周期最后一次');
  await change('#todo-period-start', today);
  await change('#todo-period-end', await later(-1));
  assert.equal(await evaluate('document.querySelector("#todo-form").checkValidity()'), false, 'Reversed range rejected');
  await change('#todo-period-end', today);
  await change('#todo-period-interval', '0');
  assert.equal(await evaluate('document.querySelector("#todo-form").checkValidity()'), false, 'Zero frequency rejected');
  await change('#todo-period-interval', '1');
  await evaluate('document.querySelector("#todo-form").requestSubmit()');
  const finalId = await evaluate('todoItems.find(t => t.title === "周期最后一次").id');
  await click(`[data-action=toggle-todo][data-todo-id="${finalId}"]`);
  assert.equal(await evaluate(`todoItems.find(t => t.id === ${JSON.stringify(finalId)}).done`), true);
  assert.equal(await evaluate(`todoItems.filter(t => t.sourceId === ${JSON.stringify(finalId)}).length`), 0, 'Final occurrence has one completion and no next task');

  await change('#todo-repeat', 'period');
  const periodScreenshot = await cdp('Page.captureScreenshot', { format:'png', fromSurface:true });
  await writeFile(path.resolve('.toolchain/todos-period.png'), Buffer.from(periodScreenshot.data, 'base64'));
  await resize(390, 844);
  assert(await evaluate('document.documentElement.scrollWidth <= 390'), 'Expanded period fields fit narrow viewports');
  await resize(1440, 900);
  // Keep the original layout and midnight regression fixtures intact.
  await evaluate(`todoItems = JSON.parse(localStorage.getItem('todos-period-test-baseline')); todoRepeatFilter='all'; searchQuery=''; render(); flushTodoSave()`);

  const layout = () => evaluate(`(() => ({height:innerHeight, bottom:document.querySelector('.todo-grid').getBoundingClientRect().bottom,
    width:document.documentElement.scrollWidth, quadrants:[...document.querySelectorAll('.todo-quadrant')].map(q => ({height:q.clientHeight, list:q.querySelector('.todo-list').clientHeight, content:q.querySelector('.todo-list').scrollHeight}))}))()`);
  const large = await layout();
  assert(large.bottom <= 900);
  assert(large.quadrants.every(q => q.content > q.list && q.list > 0));
  const rect = await evaluate(`(() => {const r=document.querySelector('.todo-list').getBoundingClientRect();return {x:r.x+40,y:r.y+40};})()`);
  await cdp('Input.dispatchMouseEvent', { type:'mouseMoved', ...rect });
  await cdp('Input.dispatchMouseEvent', { type:'mouseWheel', ...rect, deltaX:0, deltaY:350 });
  await until('document.querySelector(".todo-list").scrollTop > 0');
  assert.equal(await evaluate('window.scrollY'), 0, 'Wheel scrolls within quadrant');
  await resize(1000, 720);
  const small = await layout();
  assert(small.bottom <= 720);
  assert(small.quadrants.every(q => q.list > 0 && q.content > q.list));
  assert(small.quadrants[0].height < large.quadrants[0].height, 'Quadrants follow viewport size');
  await resize(390, 844);
  assert((await layout()).width <= 390, 'Narrow viewport has no horizontal overflow');
  await click('[data-action=toggle-todo-history]');
  await delay(250);
  assert(await evaluate(`(() => {const r=document.querySelector('.todo-history-drawer').getBoundingClientRect();return r.left >= 30 && r.right <= innerWidth;})()`));
  await resize(1440, 900);

  // Move the browser clock into tomorrow and let the real midnight refresh timer run.
  await evaluate(`window.RealDate = Date; window.Date = class extends RealDate {
    constructor(...args) { super(...(args.length ? args : [RealDate.now() + 86400000])); }
    static now() { return RealDate.now() + 86400000; }
  };`);
  await cdp('Emulation.setVirtualTimePolicy', { policy:'advance', budget:31000 });
  await until('!document.querySelector(".todo-grid [data-todo-id=once]")');
  assert(await evaluate('!!document.querySelector(".todo-history-item[data-todo-id=once]")'));
  assert.equal(await evaluate('document.querySelectorAll(".todo-history-item").length'), 6);
  await evaluate(`document.querySelector('#global-search').value='每日准备'; document.querySelector('#global-search').dispatchEvent(new Event('input',{bubbles:true}));`);
  assert.equal(await evaluate('document.querySelectorAll(".todo-history-item").length'), 1);
  assert.equal(await evaluate('document.querySelectorAll(".todo-item").length'), 1);
  await evaluate(`document.querySelector('#global-search').value=''; document.querySelector('#global-search').dispatchEvent(new Event('input',{bubbles:true}));`);
  await cdp('Emulation.setVirtualTimePolicy', { policy:'pause' });
  const screenshot = await cdp('Page.captureScreenshot', { format:'png', fromSurface:true });
  await writeFile(path.resolve('.toolchain/todos-history.png'), Buffer.from(screenshot.data, 'base64'));
  assert.deepEqual(errors, []);
  console.log('PASS: custom period creation, frequency editing, date validation, end boundary, recurrence filters, persistence, legacy records, recurring history, midnight archive, drawer, search, wheel scrolling, viewport resizing, narrow layout.');
} finally {
  ws?.close();
  browser.kill();
}
