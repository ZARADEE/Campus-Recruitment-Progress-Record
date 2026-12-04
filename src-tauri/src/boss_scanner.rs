use crate::database::AppState;
use rusqlite::params;
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use tauri::State;
use uuid::Uuid;

static ACTIVE_SCAN: Mutex<Option<(String, Child)>> = Mutex::new(None);
const SCRIPT: &str = include_str!("../../scripts/boss_recent_contacts.py");

fn hidden_command(program: &str) -> Command {
    let mut command = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    command
}

fn scan_folder(state: &AppState, run_id: &str) -> Result<PathBuf, String> {
    Uuid::parse_str(run_id).map_err(|_| "无效的扫描编号".to_owned())?;
    Ok(state.data_dir.join("boss-import").join(run_id))
}

fn process_alive(pid: u64) -> bool {
    #[cfg(windows)]
    {
        hidden_command("tasklist").args(["/FI", &format!("PID eq {pid}"), "/FO", "CSV", "/NH"])
            .output().is_ok_and(|output| String::from_utf8_lossy(&output.stdout).contains(&format!("\"{pid}\"")))
    }
    #[cfg(not(windows))]
    {
        Command::new("kill").args(["-0", &pid.to_string()]).status().is_ok_and(|status|status.success())
    }
}

#[tauri::command]
pub fn boss_scan_start(state: State<'_, AppState>, resume_run_id: Option<String>, adb_path: Option<String>, serial: Option<String>) -> Result<Value, String> {
    let mut active = ACTIVE_SCAN.lock().map_err(|e| e.to_string())?;
    if let Some((_, child)) = active.as_mut() {
        if child.try_wait().map_err(|e| e.to_string())?.is_none() {
            return Err("BOSS 扫描正在进行，请先停止或等待完成。".into());
        }
    }
    let mut python = None;
    for (program, prefix) in [("python", vec![]), ("py", vec!["-3"])] {
        if let Ok(output) = hidden_command(program).args(&prefix).arg("--version").output() {
            let version = String::from_utf8_lossy(&output.stdout);
            if output.status.success() && version.starts_with("Python 3.") {
                python = Some((program, prefix));
                break;
            }
        }
    }
    let (program, prefix) = python.ok_or("未找到 Python 3。请安装 Python 3 并加入 PATH，重启应用后重试。")?;
    let resuming = resume_run_id.is_some();
    let run_id = resume_run_id.unwrap_or_else(|| Uuid::new_v4().to_string());
    let folder = scan_folder(&state, &run_id)?;
    if resuming {
        if let Ok(raw) = fs::read_to_string(folder.join("status.json")) {
            if let Ok(old) = serde_json::from_str::<Value>(&raw) {
                if old["state"] == "running" && old["pid"].as_u64().is_some_and(process_alive) {
                    return Err("原扫描仍在运行，请查看进度或先停止。".into());
                }
            }
        }
        let previous: Value = serde_json::from_str(&fs::read_to_string(folder.join("result.json")).map_err(|_| "原扫描没有可恢复的检查点，请开始新扫描。".to_owned())?).map_err(|e| e.to_string())?;
        if previous["version"] != 2 { return Err("旧版本扫描不支持恢复，请开始新扫描。".into()); }
    }
    fs::create_dir_all(&folder).map_err(|e| e.to_string())?;
    let script_path = folder.join("boss_recent_contacts.py");
    fs::write(&script_path, SCRIPT).map_err(|e| e.to_string())?;
    let initial = json!({"state":"running", "message":"正在启动本地扫描脚本…", "count":0, "pages":0,"version":2,"phase":"checking","updatedAt":chrono::Utc::now().to_rfc3339()});
    fs::write(folder.join("status.json"), initial.to_string()).map_err(|e| e.to_string())?;
    let error_log = fs::File::create(folder.join("process.log")).map_err(|e| e.to_string())?;
    let mut command = hidden_command(program);
    command.args(prefix).arg(script_path)
        .arg("--output").arg(&folder)
        .arg("--database").arg(state.data_dir.join("career.sqlite"))
        .arg("--document-id").arg(format!("boss-{}",Uuid::new_v4()))
        .current_dir(state.data_dir.parent().unwrap_or(&state.data_dir))
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(error_log);
    if resuming { command.arg("--resume"); }
    if let Some(path) = adb_path.filter(|v| !v.trim().is_empty()) { command.arg("--adb").arg(path); }
    if let Some(device) = serial.filter(|v| !v.trim().is_empty()) { command.arg("--serial").arg(device); }
    let child = match command.spawn() {
        Ok(child) => child,
        Err(error) => {
            fs::write(folder.join("status.json"), json!({"state":"error","message":format!("扫描脚本启动失败：{error}"),"version":2}).to_string()).map_err(|e| e.to_string())?;
            return Err(format!("扫描脚本启动失败：{error}"));
        }
    };
    *active = Some((run_id.clone(), child));
    Ok(json!({"runId":run_id}))
}

#[tauri::command]
pub fn boss_scan_status(state: State<'_, AppState>, run_id: String) -> Result<Value, String> {
    read_scan_status(&state, &run_id)
}

fn read_scan_status(state: &AppState, run_id: &str) -> Result<Value, String> {
    let folder = scan_folder(state, run_id)?;
    let raw = fs::read_to_string(folder.join("status.json")).map_err(|e| e.to_string())?;
    let mut status: Value = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    if status["state"] == "running" {
        let mut active = ACTIVE_SCAN.lock().map_err(|e| e.to_string())?;
        let exited = if let Some((id, child)) = active.as_mut() {
            if id == run_id { child.try_wait().map_err(|e| e.to_string())?.is_some() } else { false }
        } else { status["pid"].as_u64().is_some_and(|pid| !process_alive(pid)) };
        if exited {
            // Re-read: the process may have written the final state since the
            // first read. A crash is never presented as a completed scan.
            status = serde_json::from_str(&fs::read_to_string(folder.join("status.json")).map_err(|e| e.to_string())?)
                .map_err(|e| e.to_string())?;
            if status["state"] == "running" {
                status["state"] = json!("error");
                status["message"] = json!("脚本意外退出，已保留中间结果，请检查输出目录中的 process.log。");
                fs::write(folder.join("status.json"), status.to_string()).map_err(|e| e.to_string())?;
            }
        }
    }
    // Version 2 owns its export and signals completion after saving. Reading
    // status must have no side effects on a user-editable document.
    if status["version"] == 2 {
        status["outputDir"] = json!(folder.to_string_lossy());
        return Ok(status);
    }
    if status["state"] != "running" && folder.join("result.json").exists() {
        let result: Value = serde_json::from_str(&fs::read_to_string(folder.join("result.json")).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
        if result["rows"].as_array().is_some_and(|rows| !rows.is_empty()) {
            let document_id = format!("boss-{run_id}");
            let mut content = result["content"].as_str().ok_or("扫描结果缺少文档正文")?.to_owned();
            // An unexpected script exit can leave a checkpoint. Surface that
            // state inside the saved document as well as in the control panel.
            if status["state"] == "error" {
                let mut document: Value = serde_json::from_str(&content).map_err(|e| e.to_string())?;
                if let Some(nodes) = document["doc"]["content"].as_array_mut() {
                    nodes.insert(1, json!({"type":"paragraph","content":[{"type":"text","text":format!("部分结果：{}",status["message"].as_str().unwrap_or("扫描异常"))}]}));
                }
                content = document.to_string();
            }
            let db = state.db.lock().map_err(|e| e.to_string())?;
            let title = format!("{}{}", result["title"].as_str().unwrap_or("BOSS 沟通岗位"),
                if status["state"] == "completed" { "" } else { "（部分结果）" });
            let now = chrono::Utc::now().to_rfc3339();
            // One scan -> one document. Polling must not overwrite user edits.
            db.execute("INSERT OR IGNORE INTO knowledge_documents(id,category,title,content,created_at,updated_at) VALUES(?1,?2,?3,?4,?5,?5)",
                params![document_id, "求职记录/BOSS沟通", title, content, now]).map_err(|e| e.to_string())?;
            status["documentId"] = json!(document_id);
        }
    }
    status["outputDir"] = json!(folder.to_string_lossy());
    Ok(status)
}

#[tauri::command]
pub fn boss_scan_cancel(state: State<'_, AppState>, run_id: String) -> Result<(), String> {
    let folder = scan_folder(&state, &run_id)?;
    fs::write(folder.join("cancel"), "stop").map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finished_scan_imports_once_and_preserves_user_edits() {
        let root = std::env::temp_dir().join(format!("campus-boss-test-{}", Uuid::new_v4()));
        let state = AppState::open(&root.join("career.sqlite")).unwrap();
        let run_id = Uuid::new_v4().to_string();
        let folder = scan_folder(&state, &run_id).unwrap();
        fs::create_dir_all(&folder).unwrap();
        fs::write(folder.join("status.json"), json!({"state":"cancelled", "message":"用户停止", "count":1}).to_string()).unwrap();
        let content = json!({"format":"campus-knowledge-v1","doc":{"type":"doc","content":[{"type":"paragraph","content":[{"type":"text","text":"岗位表"}]}]}}).to_string();
        fs::write(folder.join("result.json"), json!({"title":"BOSS 沟通", "rows":[{}], "content":content}).to_string()).unwrap();
        let status = read_scan_status(&state, &run_id).unwrap();
        let id = status["documentId"].as_str().unwrap();
        {
            let db = state.db.lock().unwrap();
            let title: String = db.query_row("SELECT title FROM knowledge_documents WHERE id=?1", [id], |row| row.get(0)).unwrap();
            assert!(title.contains("部分结果"));
            db.execute("UPDATE knowledge_documents SET content='用户修订' WHERE id=?1", [id]).unwrap();
        }
        read_scan_status(&state, &run_id).unwrap();
        {
            let db = state.db.lock().unwrap();
            let (count, content): (i64, String) = db.query_row("SELECT COUNT(*),content FROM knowledge_documents WHERE id=?1", [id], |row| Ok((row.get(0)?,row.get(1)?))).unwrap();
            assert_eq!(count, 1);
            assert_eq!(content, "用户修订");
        }
        assert!(scan_folder(&state, "../other").is_err());
        drop(state);
        fs::remove_dir_all(root).unwrap();
    }
}
