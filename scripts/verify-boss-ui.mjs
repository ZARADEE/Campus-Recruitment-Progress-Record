import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

// Run against a desktop window started with isolated CAMPUS_DATA_DIR and
// WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9348.
// A deliberately missing ADB path verifies real script launch without touching
// a connected phone. No mock IPC or hardcoded completed scan is used.
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
let target;
for (let attempt=0; attempt<80; attempt++) {
  try { target=(await(await fetch('http://127.0.0.1:9348/json/list')).json()).find(t=>t.type==='page'); if(target)break; } catch {}
  await delay(150);
}
assert(target,'Native desktop debugging target must be available');
const ws=new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve,reject)=>{ws.onopen=resolve;ws.onerror=reject;});
let nextId=0;
const pending=new Map();
ws.onmessage=({data})=>{
  const message=JSON.parse(data);
  if(!message.id)return;
  const task=pending.get(message.id);
  if(!task)return;
  pending.delete(message.id);
  message.error ? task.reject(message.error) : task.resolve(message.result);
};
const cdp=(method,params={})=>new Promise((resolve,reject)=>{
  const id=++nextId;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));
});
const evaluate=async expression=>{
  const result=await cdp('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
  if(result.exceptionDetails)throw Error(JSON.stringify(result.exceptionDetails));
  return result.result.value;
};
const until=async expression=>{
  for(let attempt=0;attempt<100;attempt++) {
    if(await evaluate(expression))return;
    await delay(150);
  }
  throw Error('Timed out: '+expression);
};
try {
  await until('typeof isDesktop!=="undefined" && isDesktop && !!window.BossScanner && !!window.KnowledgeEditor');
  await evaluate('setView("knowledge")');
  await evaluate('document.querySelector("[data-action=open-boss-scanner]").click()');
  assert(await evaluate('document.querySelector(".boss-scanner-dialog").open'));
  assert(await evaluate('document.querySelector(".boss-scanner-dialog").textContent.includes("先完整收集近三天清单")'));
  await evaluate(`document.querySelector('[data-boss="adb-path"]').value=${JSON.stringify(path.resolve('.local/nonexistent-adb.exe'))}`);
  await evaluate('document.querySelector("[data-boss=start]").click()');
  await until('document.querySelector("[data-boss=state]").textContent.includes("中断")');
  const runId=await evaluate('localStorage.getItem("campus-boss-run-id")');
  assert(runId);
  const status=await evaluate(`desktopInvoke('boss_scan_status',{runId:${JSON.stringify(runId)}})`);
  assert.equal(status.version,2);
  assert.equal(status.state,'error');
  assert(status.message.includes('ADB 路径不存在'));
  assert.equal(status.count,0);
  assert.equal(await evaluate('document.querySelector("[data-boss=resume]").hidden'),false);
  await evaluate('document.querySelector("[data-boss=resume]").click()');
  await until('!document.querySelector("[data-boss=start]").disabled && document.querySelector("[data-boss=state]").textContent.includes("中断")');
  assert.equal(await evaluate('localStorage.getItem("campus-boss-run-id")'),runId);
  const invalid=await evaluate('desktopInvoke("boss_scan_status",{runId:"../outside"}).then(()=>false,()=>true)');
  assert(invalid);
  await mkdir('.local/boss-verification',{recursive:true});
  const shot=await cdp('Page.captureScreenshot',{format:'png',fromSurface:true});
  await writeFile('.local/boss-verification/v2-panel.png',Buffer.from(shot.data,'base64'));
  await evaluate('document.querySelector("[data-boss=adb-path]").value=""; localStorage.removeItem("campus-boss-adb")');
  console.log(JSON.stringify({result:'PASS',native:true,realScriptLaunch:true,errorGuidance:true,resume:true,phoneActions:0}));
} finally {ws.close();}
