import './boss-scanner.css';

let runId = localStorage.getItem('campus-boss-run-id');
let status = null;
let polling = false;
let dialog;
let busy = false;
let pollTimer;
let completedRun;
const invoke = (...args) => window.__TAURI__.core.invoke(...args);

function makeDialog() {
  if (dialog) return;
  dialog = document.createElement('dialog');
  dialog.className = 'boss-scanner-dialog';
  dialog.setAttribute('aria-label', 'BOSS 近三天沟通读取');
  dialog.innerHTML = `<div class="boss-scanner-head"><h2>BOSS 近三天沟通</h2><button type="button" class="button small" data-boss="close">关闭</button></div>
    <p>手机停在聊天列表，点击开始后，脚本会自动读取每位 HR 的岗位并汇总到知识积累。</p>
    <ol><li>用 USB 连接 Android 手机，开启 USB 调试，在手机上允许此电脑调试。</li>
    <li>打开 BOSS 直聘 → 消息 → 聊天 → 全部，保持手机解锁。脚本会自动回到列表顶部。</li>
    <li>点击「开始新扫描」。脚本先完整收集近三天清单，再逐条进入聊天、滑到顶部查看岗位。扫描时请让手机停留在 BOSS；结束后自动保存表格。</li></ol>
    <div class="boss-scanner-rule"><strong>日期怎么判断</strong><p>按手机上的今天、昨天、前天三个自然日筛选。条目右下角 20:52 表示今天 20:52，星期和月日也会换成实际日期。按双方最新消息时间统计，重复沟通的联系人归到最新时间对应日期。遇到首条早于范围的非置顶记录就停止下滑。</p></div>
    <div class="boss-scanner-status" role="status" aria-live="polite"><strong data-boss="state">准备就绪</strong><p data-boss="message">本地 Python + ADB 脚本自动执行，无需逐条操作。首次使用需要 Python 3 和 Android Platform Tools。</p><p data-boss="count"></p></div>
    <p data-boss="dates"></p><p data-boss="boundary"></p><p data-boss="notes" class="boss-scanner-notes"></p><p data-boss="output" class="boss-scanner-output"></p>
    <details class="boss-scanner-settings"><summary>设备设置</summary><label>ADB 可执行文件路径（可留空自动寻找）<input data-boss="adb-path" placeholder="D:\\Android\\platform-tools\\adb.exe"></label><label>手机序列号（单设备可留空）<input data-boss="serial" placeholder="adb devices 显示的序列号"></label></details>
    <div class="boss-scanner-actions"><button type="button" class="button" data-boss="stop" hidden>停止并保留已读结果</button><button type="button" class="button" data-boss="resume" hidden>继续未完成的扫描</button><button type="button" class="button" data-boss="document" hidden>查看汇总文档</button><button type="button" class="button primary" data-boss="start">开始新扫描</button></div>`;
  dialog.querySelector('[data-boss="adb-path"]').value = localStorage.getItem('campus-boss-adb') || '';
  dialog.querySelector('[data-boss="serial"]').value = localStorage.getItem('campus-boss-serial') || '';
  document.body.append(dialog);
  dialog.addEventListener('click', async event => {
    const action = event.target.closest('[data-boss]')?.dataset.boss;
    if (action === 'close') dialog.close();
    if (action === 'start') await start();
    if (action === 'resume') await start(true);
    if (action === 'stop') {
      const stop = dialog.querySelector('[data-boss="stop"]');
      stop.disabled = true;
      try {
        await invoke('boss_scan_cancel', { runId });
        dialog.querySelector('[data-boss="message"]').textContent = '正在停止，完成当前读取并返回列表后保存已有结果…';
      } catch (error) {
        stop.disabled = false;
        dialog.querySelector('[data-boss="message"]').textContent = String(error);
      }
    }
    if (action === 'document' && status?.documentId) {
      try {
        const opened = await window.BossScanner.openDocument(status.documentId);
        if (opened !== false) dialog.close();
      } catch (error) { dialog.querySelector('[data-boss="message"]').textContent = `文档打开失败：${error}`; }
    }
  });
}

function paint() {
  if (!dialog || !status) return;
  const running = status.state === 'running';
  dialog.querySelector('[data-boss="state"]').textContent = ({running:'正在自动读取', completed:'完整读取完成', listed:'仅列表校验完成', cancelled:'已停止 · 可继续', error:'读取中断 · 可继续'})[status.state] || '准备就绪';
  dialog.querySelector('[data-boss="message"]').textContent = status.message;
  const phase = ({checking:'检查手机',listing:'遍历消息清单',details:'核对岗位卡片',saving:'保存文档'})[status.phase] || '';
  dialog.querySelector('[data-boss="count"]').textContent = `${phase} · 发现 ${status.discovered || 0} 位联系人 · 已处理 ${status.count || 0} 个岗位 · 待处理 ${status.pending || 0} 个 · 已查看 ${status.pages || 0} 页${status.startDate ? ` · ${status.startDate} 至 ${status.endDate}` : ''}`;
  dialog.querySelector('[data-boss="notes"]').textContent = (status.notes || []).join('；');
  dialog.querySelector('[data-boss="dates"]').textContent = Object.entries(status.dateCounts || {}).map(([day,count])=>`${day}：${count} 位`).join(' · ');
  const edge = status.coverage?.boundary;
  dialog.querySelector('[data-boss="boundary"]').textContent = edge ? `截止依据：第 ${edge.page} 页的「${edge.label}」= ${edge.date}，已早于范围；此后停止下滑。` : (status.coverage?.complete ? `覆盖确认：${status.coverage.reason}` : '覆盖范围尚在确认，当前数量不代表最终完成。');
  dialog.querySelector('[data-boss="output"]').textContent = status.outputDir ? `脚本、原始 JSON 和 Markdown 同时保存在 ${status.outputDir}` : '';
  dialog.querySelector('[data-boss="start"]').disabled = running || busy;
  dialog.querySelector('[data-boss="start"]').textContent = '开始新扫描';
  dialog.querySelector('[data-boss="resume"]').hidden = !['error','cancelled','listed'].includes(status.state) || status.version !== 2;
  dialog.querySelector('[data-boss="resume"]').disabled = running || busy;
  dialog.querySelector('[data-boss="stop"]').hidden = !running;
  dialog.querySelector('[data-boss="document"]').hidden = !status.documentId;
}

async function poll() {
  if (polling || !runId) return;
  clearTimeout(pollTimer);
  polling = true;
  try {
    status = await invoke('boss_scan_status', { runId });
    paint();
    if (status.state !== 'running' && status.documentId && completedRun !== runId) {
      completedRun = runId;
      await window.BossScanner.onComplete(status);
    }
  } catch (error) {
    if (dialog) dialog.querySelector('[data-boss="message"]').textContent = `状态读取失败：${error}。再次打开面板可重试，脚本仍会将结果保存到本机。`;
  } finally {
    polling = false;
    if (status?.state === 'running') pollTimer = setTimeout(poll, 1200);
  }
}

async function start(resume = false) {
  if (busy || status?.state === 'running') return;
  if (!window.__TAURI__?.core?.invoke) {
    dialog.querySelector('[data-boss="message"]').textContent = '手机读取功能请通过「启动求职进度台.cmd」打开桌面应用使用。';
    return;
  }
  try {
    if (await window.BossScanner.beforeStart() === false) return;
  } catch (error) {
    dialog.querySelector('[data-boss="message"]').textContent = `当前文档保存失败：${error}`;
    return;
  }
  busy = true;
  dialog.querySelector('[data-boss="start"]').disabled = true;
  try {
    const adbPath = dialog.querySelector('[data-boss="adb-path"]').value.trim();
    const serial = dialog.querySelector('[data-boss="serial"]').value.trim();
    localStorage.setItem('campus-boss-adb', adbPath);
    localStorage.setItem('campus-boss-serial', serial);
    const result = await invoke('boss_scan_start', {resumeRunId:resume ? runId : null, adbPath, serial});
    runId = result.runId;
    localStorage.setItem('campus-boss-run-id', runId);
    status = { state:'running', message:'正在检查手机与 BOSS 界面…', count:0, pages:0 };
    dialog.querySelector('[data-boss="stop"]').disabled = false;
    paint();
    await poll();
  } catch (error) {
    status = { state:'error', message:String(error), count:0, pages:0 };
    paint();
  } finally {
    busy = false;
    paint();
  }
}

window.BossScanner = {
  beforeStart: async () => true,
  openDocument: async () => false,
  onComplete: async () => {},
  open() {
    makeDialog();
    if (!dialog.open) dialog.showModal();
    paint();
    if (runId && window.__TAURI__?.core?.invoke) poll();
  },
};
document.dispatchEvent(new Event('boss-scanner-ready'));
if (runId && window.__TAURI__?.core?.invoke) poll();
