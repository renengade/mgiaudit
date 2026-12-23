//! mgiaudit native desktop — Rune UI shell.
//!
//! The Python desktop daemon keeps owning the masking/vault/OCR logic; this
//! native Rune app ensures that daemon is running and drives every workflow
//! over the local `/api/*` endpoints with a real native GPU-rendered window.

#![forbid(unsafe_code)]

use std::cell::RefCell;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant, SystemTime};

use rune::{
    App, AppHandle, AppSpec, Color, Curve, Cursor, Cx, Easing, El, Icon, Key, KeyEvent, Live,
    ScrollSpec, Shape, Spring, TextEdit, TextStyle, Transition,
    Tx, canvas_with, col, el, icon, row, spacer, text, text_input,
};
use rune_theme_opencode::{FAMILIES as OC_FAMILIES, FONTS as OC_FONTS, icons as ic};
use serde_json::{Value, json};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Page {
    Task,
    Mask,
    Restore,
    Files,
    Settings,
}

impl Page {
    const ALL: [(Page, &'static str, &'static str); 5] = [
        (Page::Task, "新建", "Agent"),
        (Page::Mask, "脱敏", "Mask"),
        (Page::Restore, "还原", "Restore"),
        (Page::Files, "下载", "Files"),
        (Page::Settings, "设置", "Settings"),
    ];

    fn labels(self) -> (&'static str, &'static str) {
        Self::ALL
            .into_iter()
            .find(|(p, _, _)| *p == self)
            .map(|(_, a, b)| (a, b))
            .unwrap_or(("", ""))
    }
}

struct DocField {
    value: TextEdit,
    kind: String,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum PickerPurpose {
    Task,
    Excel,
    Doc,
    Folder,
}

impl PickerPurpose {
    fn title(self) -> &'static str {
        match self {
            Self::Task => "选择分析数据文件",
            Self::Excel => "选择 Excel 工作簿",
            Self::Doc => "选择 Word / PDF 文档",
            Self::Folder => "选择本地工作区文件夹",
        }
    }

    fn accepts(self, path: &Path) -> bool {
        let ext = path
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        match self {
            Self::Task => matches!(ext.as_str(), "xlsx" | "xls" | "csv"),
            Self::Excel => matches!(ext.as_str(), "xlsx" | "xls"),
            Self::Doc => matches!(ext.as_str(), "docx" | "pdf"),
            Self::Folder => false,
        }
    }
}

#[derive(Clone)]
struct PickerEntry {
    name: String,
    path: PathBuf,
    is_dir: bool,
    size: u64,
}

struct PickerState {
    purpose: PickerPurpose,
    cwd: PathBuf,
    path_edit: TextEdit,
    entries: Vec<PickerEntry>,
    error: Option<String>,
}

#[derive(Clone)]
struct ActiveJob {
    id: String,
    label: String,
    started: Instant,
    paused: bool,
}

thread_local! {
    static CURRENT_JOB_ID: RefCell<Option<String>> = const { RefCell::new(None) };
}

fn with_job_id<T>(job_id: String, f: impl FnOnce() -> T) -> T {
    CURRENT_JOB_ID.with(|cell| *cell.borrow_mut() = Some(job_id));
    let out = f();
    CURRENT_JOB_ID.with(|cell| *cell.borrow_mut() = None);
    out
}

fn current_job_id() -> Option<String> {
    CURRENT_JOB_ID.with(|cell| cell.borrow().clone())
}

struct State {
    handle: AppHandle<State>,
    base_url: String,
    page: Page,
    busy: bool,
    busy_msg: String,
    error: Option<String>,
    notice: Option<String>,
    runs: Vec<Value>,
    files: Vec<Value>,
    audits: Vec<Value>,
    settings: Value,
    task_question: TextEdit,
    task_files: Vec<(String, String)>,
    task_result: Option<Value>,
    excel: Option<Value>,
    excel_states: Value,
    excel_output: TextEdit,
    doc: Option<Value>,
    active_job: Option<ActiveJob>,
    job_seq: u64,
    job_elapsed: String,
    spin_angle: Live<f32>,
    spin_tick: u64,
    doc_fields: Vec<DocField>,
    doc_new: TextEdit,
    doc_output: TextEdit,
    mask_result: Option<Value>,
    restore_result: Option<Value>,
    workspace: TextEdit,
    sidebar_open: bool,
    sidebar_w: Live<f32>,
    picker: Option<PickerState>,
    recent_dir: PathBuf,
    pipeline_modal: bool,
    help_modal: bool,
    task_popup_index: usize,
    task_popup_dismissed: String,
    api_base_url: TextEdit,
    api_model: TextEdit,
    api_key: TextEdit,
    api_temperature: TextEdit,
    api_timeout: TextEdit,
    api_mode: String,
    api_mock: bool,
    api_loaded: bool,
    wordmark_anim_active: bool,
    wordmark_anim_start: Option<f64>,
    wordmark_anim_tick: i64,
    wordmark_anim_t: f32,
    wordmark_anim_seed: u32,
    wordmark_hover: bool,
}

impl State {
    fn placeholder() -> Self {
        unreachable!("State is always created via App::init")
    }

    fn new(handle: AppHandle<State>, base_url: String) -> Self {
        let mut state = Self {
            handle,
            base_url,
            page: Page::Task,
            busy: false,
            busy_msg: String::new(),
            error: None,
            notice: None,
            runs: Vec::new(),
            files: Vec::new(),
            audits: Vec::new(),
            settings: json!({}),
            task_question: TextEdit::default(),
            task_files: Vec::new(),
            task_result: None,
            excel: None,
            excel_states: json!({}),
            excel_output: TextEdit::default(),
            doc: None,
            active_job: None,
            job_seq: 0,
            job_elapsed: String::new(),
            spin_angle: Live::new(0.0),
            spin_tick: 0,
            doc_fields: Vec::new(),
            doc_new: TextEdit::default(),
            doc_output: TextEdit::default(),
            mask_result: None,
            restore_result: None,
            workspace: TextEdit::default(),
            sidebar_open: true,
            sidebar_w: Live::new(SIDEBAR_W),
            picker: None,
            recent_dir: default_picker_dir(),
            pipeline_modal: false,
            help_modal: false,
            task_popup_index: 0,
            task_popup_dismissed: String::new(),
            api_base_url: TextEdit::default(),
            api_model: TextEdit::default(),
            api_key: TextEdit::default().secure(),
            api_temperature: TextEdit::default(),
            api_timeout: TextEdit::default(),
            api_mode: "code".to_owned(),
            api_mock: false,
            api_loaded: false,
            wordmark_anim_active: false,
            wordmark_anim_start: None,
            wordmark_anim_tick: -1,
            wordmark_anim_t: 0.0,
            wordmark_anim_seed: 0,
            wordmark_hover: false,
        };
        if !state.base_url.is_empty() {
            match fetch_refresh(&state.base_url) {
                Ok(value) => state.apply_refresh(&value),
                Err(err) => state.error = Some(err),
            }
        }
        state
    }

    fn apply_refresh(&mut self, value: &Value) {
        self.runs = value["boot"]["runs"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        self.settings = value["boot"]["settings"].clone();
        if let Some(ws) = self.settings["workspace_dir"].as_str() {
            self.workspace.replace_text(ws);
        }
        if !self.api_loaded {
            let llm = &self.settings["llm"];
            self.api_base_url.replace_text(
                llm["base_url"]
                    .as_str()
                    .unwrap_or("https://api.deepseek.com/v1"),
            );
            self.api_model
                .replace_text(llm["model"].as_str().unwrap_or("deepseek-chat"));
            self.api_temperature.replace_text(
                &format!("{:.2}", llm["temperature"].as_f64().unwrap_or(0.2)),
            );
            self.api_timeout
                .replace_text(&format!("{:.0}", llm["timeout"].as_f64().unwrap_or(120.0)));
            self.api_mode = llm["mode"].as_str().unwrap_or("code").to_owned();
            self.api_mock = llm["mock"].as_bool().unwrap_or(false);
            self.api_loaded = true;
        }
        self.files = value["files"]["files"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        self.audits = value["audit"]["events"]
            .as_array()
            .cloned()
            .unwrap_or_default();
    }

    fn spawn_job<J, D>(&mut self, msg: &str, job: J, done: D)
    where
        J: FnOnce(String) -> Result<Value, String> + Send + 'static,
        D: FnOnce(&mut State, Value) + Send + 'static,
    {
        self.spawn_job_with(msg, true, job, done);
    }

    fn spawn_job_with<J, D>(&mut self, msg: &str, show_progress: bool, job: J, done: D)
    where
        J: FnOnce(String) -> Result<Value, String> + Send + 'static,
        D: FnOnce(&mut State, Value) + Send + 'static,
    {
        self.job_seq = self.job_seq.wrapping_add(1);
        let seq = self.job_seq;
        let job_id = format!("{}-{}", std::process::id(), seq);
        self.busy = true;
        self.busy_msg = msg.to_owned();
        self.error = None;
        if show_progress {
            self.active_job = Some(ActiveJob {
                id: job_id.clone(),
                label: msg.to_owned(),
                started: Instant::now(),
                paused: false,
            });
            self.job_elapsed = "0.0 秒".to_owned();
        } else {
            self.active_job = None;
        }
        let base = self.base_url.clone();
        let handle = self.handle.clone();
        std::thread::spawn(move || {
            let res = with_job_id(job_id, move || job(base));
            handle.update(move |s: &mut State, tx: &mut Tx| {
                if s.job_seq != seq {
                    return;
                }
                s.busy = false;
                s.busy_msg.clear();
                if show_progress {
                    s.active_job = None;
                    s.job_elapsed.clear();
                }
                match res {
                    Ok(value) => {
                        s.error = None;
                        done(s, value);
                    }
                    Err(err) => {
                        s.error = Some(err);
                    }
                }
                tx.instant();
            });
        });
    }

    fn play_wordmark_animation(&mut self, tx: &mut Tx) {
        self.wordmark_anim_active = true;
        self.wordmark_anim_start = None;
        self.wordmark_anim_tick = -1;
        self.wordmark_anim_t = 0.0;
        self.wordmark_anim_seed = self.wordmark_anim_seed.wrapping_add(1);
        tx.wake_after(Duration::ZERO);
        tx.instant();
    }

    fn toggle_pause_job(&mut self, tx: &mut Tx) {
        let Some(job) = self.active_job.as_mut() else {
            return;
        };
        job.paused = !job.paused;
        let action = if job.paused { "pause" } else { "resume" };
        let id = job.id.clone();
        send_job_control_async(self.base_url.clone(), id, action, 3);
        tx.instant();
    }

    fn cancel_active_job(&mut self, tx: &mut Tx) {
        let Some(job) = self.active_job.take() else {
            return;
        };
        self.job_seq = self.job_seq.wrapping_add(1);
        self.busy = false;
        self.busy_msg.clear();
        self.job_elapsed.clear();
        self.notice = Some("已取消当前任务。".into());
        send_job_control_async(self.base_url.clone(), job.id, "cancel", 20);
        tx.instant();
    }

    fn refresh_all(&mut self) {
        self.spawn_job_with(
            "正在刷新本地数据…",
            false,
            |base| fetch_refresh(&base),
            |s, value| {
                let value = value;
                s.apply_refresh(&value);
            },
        );
    }

    fn begin_upload_task(&mut self, path: PathBuf) {
        let Some(filename) = path
            .file_name()
            .and_then(|name| name.to_str())
            .map(str::to_owned)
        else {
            self.error = Some("无法读取文件名。".into());
            return;
        };
        self.spawn_job(
            "正在上传工作区文件…",
            move |base| {
                let data = std::fs::read(&path).map_err(|err| format!("读取文件失败：{err}"))?;
                post_bytes(&base, "/api/workspace/upload", &filename, &data)
            },
            |s, value| {
                let rel = as_str(&value, "path");
                let name = as_str(&value, "name");
                s.task_files.push((rel, name.clone()));
                s.notice = Some(format!("已上传 {name}，输入需求后点击“发送”。"));
            },
        );
    }

    fn begin_agent(&mut self) {
        let question = self.task_question.text.trim().to_owned();
        if question.is_empty() {
            self.error = Some("请输入分析需求。".into());
            return;
        }
        if self.task_files.is_empty() {
            self.error = Some("请先添加一个数据文件（.xlsx / .xls / .csv）。".into());
            return;
        }
        let paths: Vec<String> = self.task_files.iter().map(|(path, _)| path.clone()).collect();
        let payload = json!({"paths": paths, "question": question});
        self.spawn_job(
            "正在先脱敏，再基于脱敏数据分析…",
            move |base| post_json(&base, "/api/agent/run", &payload),
            |s, value| {
                s.task_result = Some(value);
                s.notice = Some("分析完成；脱敏副本与报告已保存到本地工作区。".into());
                s.refresh_all();
            },
        );
    }

    fn pick_task_file(&mut self) {
        self.open_picker(PickerPurpose::Task);
    }

    fn pick_excel(&mut self) {
        self.open_picker(PickerPurpose::Excel);
    }

    fn pick_doc(&mut self) {
        self.open_picker(PickerPurpose::Doc);
    }

    fn open_picker(&mut self, purpose: PickerPurpose) {
        let dir = if purpose == PickerPurpose::Folder {
            let typed = normalize_picker_path(Path::new(self.workspace.text.trim()));
            if typed.is_dir() {
                typed
            } else if self.recent_dir.is_dir() {
                self.recent_dir.clone()
            } else {
                default_picker_dir()
            }
        } else if self.recent_dir.is_dir() {
            self.recent_dir.clone()
        } else {
            default_picker_dir()
        };
        let mut picker = PickerState {
            purpose,
            cwd: dir.clone(),
            path_edit: TextEdit::new(dir.to_string_lossy().as_ref()),
            entries: Vec::new(),
            error: None,
        };
        match read_picker_entries(&dir, purpose) {
            Ok(entries) => picker.entries = entries,
            Err(err) => picker.error = Some(err),
        }
        self.picker = Some(picker);
    }

    fn set_picker_dir(&mut self, path: PathBuf) {
        let dir = normalize_picker_path(&path);
        let Some(picker) = self.picker.as_mut() else {
            return;
        };
        if !dir.is_dir() {
            picker.error = Some(format!("目录不存在：{}", dir.display()));
            return;
        }
        match read_picker_entries(&dir, picker.purpose) {
            Ok(entries) => {
                picker.cwd = dir.clone();
                picker.path_edit.replace_text(dir.to_string_lossy().as_ref());
                picker.entries = entries;
                picker.error = None;
            }
            Err(err) => picker.error = Some(err),
        }
    }

    fn picker_up(&mut self) {
        let parent = self
            .picker
            .as_ref()
            .and_then(|p| p.cwd.parent().map(Path::to_path_buf));
        if let Some(parent) = parent {
            self.set_picker_dir(parent);
        }
    }

    fn picker_choose(&mut self, path: PathBuf) {
        let Some(picker) = self.picker.take() else {
            return;
        };
        if let Some(parent) = path.parent() {
            self.recent_dir = parent.to_path_buf();
        }
        match picker.purpose {
            PickerPurpose::Task => self.begin_upload_task(path),
            PickerPurpose::Excel => self.begin_inspect_excel(path),
            PickerPurpose::Doc => self.begin_inspect_doc(path),
            PickerPurpose::Folder => {}
        }
    }

    fn picker_choose_folder(&mut self, tx: &mut Tx) {
        let Some(picker) = self.picker.take() else {
            return;
        };
        self.recent_dir = picker.cwd.clone();
        self.workspace.replace_text(picker.cwd.to_string_lossy().as_ref());
        self.notice = Some(format!(
            "已选择工作区目录：{}，点击“保存并切换”生效。",
            picker.cwd.display()
        ));
        tx.instant();
    }

    fn open_workspace_picker(&mut self) {
        self.open_picker(PickerPurpose::Folder);
    }

    fn apply_api_preset(&mut self, label: &str, base_url: &str, model: &str) {
        self.api_base_url.replace_text(base_url);
        self.api_model.replace_text(model);
        self.notice = Some(format!("已填入 {label} 预设，填写 API Key 后点击“保存 API 设置”。"));
    }

    fn save_api_settings(&mut self) {
        let base_url = self.api_base_url.text.trim().trim_end_matches('/').to_owned();
        let model = self.api_model.text.trim().to_owned();
        if base_url.is_empty() || !(base_url.starts_with("http://") || base_url.starts_with("https://")) {
            self.error = Some("API Base URL 需以 http:// 或 https:// 开头。".into());
            return;
        }
        if model.is_empty() {
            self.error = Some("请填写模型名称。".into());
            return;
        }
        let temperature = self
            .api_temperature
            .text
            .trim()
            .parse::<f64>()
            .unwrap_or(0.2)
            .clamp(0.0, 2.0);
        let timeout = self
            .api_timeout
            .text
            .trim()
            .parse::<f64>()
            .unwrap_or(120.0)
            .clamp(5.0, 600.0);
        let mut llm = json!({
            "base_url": base_url,
            "model": model,
            "temperature": temperature,
            "timeout": timeout,
            "mode": self.api_mode,
            "mock": self.api_mock,
        });
        let key = self.api_key.text.trim().to_owned();
        if !key.is_empty() {
            llm["api_key"] = Value::String(key);
        }
        let payload = json!({"llm": llm});
        self.spawn_job(
            "正在保存 API 设置…",
            move |base| put_json(&base, "/api/settings", &payload),
            |s, value| {
                s.settings = value["settings"].clone();
                s.api_key.replace_text("");
                s.notice = Some("API 设置已保存。".into());
            },
        );
    }

    fn clear_api_key(&mut self) {
        let payload = json!({"llm": {"clear_api_key": true}});
        self.spawn_job(
            "正在清除 API Key…",
            move |base| put_json(&base, "/api/settings", &payload),
            |s, value| {
                s.settings = value["settings"].clone();
                s.api_key.replace_text("");
                s.notice = Some("API Key 已清除。".into());
            },
        );
    }

    fn toggle_sidebar(&mut self) {
        self.sidebar_open = !self.sidebar_open;
        self.sidebar_w.set(if self.sidebar_open {
            SIDEBAR_W
        } else {
            SIDEBAR_COLLAPSED_W
        });
    }

    fn close_picker_modal(&mut self, tx: &mut Tx) {
        self.picker = None;
        tx.instant();
    }

    fn close_pipeline_modal(&mut self, tx: &mut Tx) {
        self.pipeline_modal = false;
        tx.instant();
    }

    fn close_help_modal(&mut self, tx: &mut Tx) {
        self.help_modal = false;
        tx.instant();
    }

    fn begin_inspect_excel(&mut self, path: PathBuf) {
        let Some(filename) = path
            .file_name()
            .and_then(|name| name.to_str())
            .map(str::to_owned)
        else {
            self.error = Some("无法读取文件名。".into());
            return;
        };
        self.excel = None;
        self.excel_states = json!({});
        self.mask_result = None;
        let msg = format!("正在读取 Excel 工作簿 {filename}…");
        self.spawn_job(
            &msg,
            move |base| {
                let data = std::fs::read(&path).map_err(|err| format!("读取文件失败：{err}"))?;
                post_bytes(&base, "/api/inspect", &filename, &data)
            },
            |s, value| {
                s.excel_states = value["states"].clone();
                if let Some(out) = value["output_name"].as_str() {
                    s.excel_output.replace_text(out);
                }
                s.excel = Some(value);
                s.notice = Some("工作簿已读取，可调整策略后开始脱敏。".into());
            },
        );
    }

    fn begin_inspect_doc(&mut self, path: PathBuf) {
        let Some(filename) = path
            .file_name()
            .and_then(|name| name.to_str())
            .map(str::to_owned)
        else {
            self.error = Some("无法读取文件名。".into());
            return;
        };
        self.doc = None;
        self.doc_fields.clear();
        self.doc_new.replace_text("");
        self.mask_result = None;
        let msg = format!("正在读取文档 {filename}（扫描版 PDF 会自动 OCR）…");
        self.spawn_job(
            &msg,
            move |base| {
                let data = std::fs::read(&path).map_err(|err| format!("读取文件失败：{err}"))?;
                post_bytes(&base, "/api/doc/inspect", &filename, &data)
            },
            |s, value| {
                if let Some(out) = value["output_name"].as_str() {
                    s.doc_output.replace_text(out);
                }
                s.doc = Some(value);
                s.notice = Some("文档读取完成；添加要脱敏的字段后点击“生成脱敏文档”。".into());
            },
        );
    }

    fn cycle_policy(&mut self, sheet: &str, column: &str) {
        let allowed = self
            .excel
            .as_ref()
            .and_then(|info| {
                info["sheets"].as_array()?.iter().find_map(|item| {
                    if item["sheet"].as_str() != Some(sheet) {
                        return None;
                    }
                    item["columns"].as_array()?.iter().find_map(|col| {
                        if col["name"].as_str() != Some(column) {
                            return None;
                        }
                        Some(
                            col["allowed"]
                                .as_array()?
                                .iter()
                                .filter_map(|v| v.as_str().map(str::to_owned))
                                .collect::<Vec<_>>(),
                        )
                    })
                })
            })
            .unwrap_or_else(|| {
                vec![
                    "token".into(),
                    "text_redact".into(),
                    "affine".into(),
                    "scale".into(),
                    "date_shift".into(),
                    "keep".into(),
                ]
            });
        if allowed.is_empty() {
            return;
        }
        let current = self.excel_states[sheet][column]["kind"]
            .as_str()
            .unwrap_or("keep")
            .to_owned();
        let pos = allowed.iter().position(|k| *k == current).unwrap_or(0);
        let next = &allowed[(pos + 1) % allowed.len()];
        if !self.excel_states.is_object() {
            self.excel_states = json!({});
        }
        if !self.excel_states[sheet].is_object() {
            self.excel_states[sheet] = json!({});
        }
        self.excel_states[sheet][column] = json!({
            "kind": next,
            "type": if next == "text_redact" { "text" } else { "generic" },
            "note": "",
        });
    }

    fn begin_mask_excel(&mut self) {
        let Some(info) = self.excel.clone() else {
            self.error = Some("请先选择 Excel 工作簿。".into());
            return;
        };
        let file_id = as_str(&info, "file_id");
        let sheets: Vec<String> = info["sheets"]
            .as_array()
            .map(|list| list.iter().map(|s| as_str(s, "sheet")).collect())
            .unwrap_or_default();
        if sheets.is_empty() {
            self.error = Some("工作簿没有可用工作表。".into());
            return;
        }
        let output_name = self.excel_output.text.trim().to_owned();
        let payload = json!({
            "file_id": file_id,
            "selected_sheets": sheets,
            "states": self.excel_states.clone(),
            "output_name": output_name,
        });
        let msg = if output_name.is_empty() {
            "正在应用脱敏策略并生成脱敏副本…".to_owned()
        } else {
            format!("正在生成脱敏副本 {output_name}…")
        };
        self.spawn_job(
            &msg,
            move |base| post_json(&base, "/api/mask", &payload),
            |s, value| {
                let out = as_str(&value, "output_name");
                let path = as_str(&value, "saved_path");
                s.mask_result = Some(value);
                s.notice = Some(format!("脱敏完成：{out}（{path}）"));
                s.refresh_all();
            },
        );
    }

    fn add_doc_field(&mut self, value: String) {
        let value = value.trim().to_owned();
        if value.is_empty() {
            self.error = Some("请填写要脱敏的字段内容。".into());
            return;
        }
        if self.doc_fields.iter().any(|f| f.value.text.trim() == value) {
            self.notice = Some("该字段已在列表中。".into());
            return;
        }
        self.doc_fields.push(DocField {
            value: TextEdit::new(&value),
            kind: "token".into(),
        });
    }

    fn begin_mask_doc(&mut self) {
        let Some(info) = self.doc.clone() else {
            self.error = Some("请先选择 Word / PDF 文档。".into());
            return;
        };
        let file_id = as_str(&info, "file_id");
        let fields: Vec<Value> = self
            .doc_fields
            .iter()
            .filter_map(|field| {
                let value = field.value.text.trim();
                if value.is_empty() {
                    None
                } else {
                    Some(json!({"value": value, "kind": field.kind}))
                }
            })
            .collect();
        if fields.is_empty() {
            self.error = Some("请至少添加一个脱敏字段。".into());
            return;
        }
        let output_name = self.doc_output.text.trim().to_owned();
        let payload = json!({"file_id": file_id, "fields": fields, "output_name": output_name});
        let msg = if output_name.is_empty() {
            "正在生成脱敏文档并写入 vault…".to_owned()
        } else {
            format!("正在生成脱敏文档 {output_name}…")
        };
        self.spawn_job(
            &msg,
            move |base| post_json(&base, "/api/doc/mask", &payload),
            |s, value| {
                let out = as_str(&value, "output_name");
                let path = as_str(&value, "saved_path");
                s.mask_result = Some(value);
                s.notice = Some(format!("文档脱敏完成：{out}（{path}）"));
                s.refresh_all();
            },
        );
    }

    fn begin_restore(&mut self, run_id: String) {
        let payload = json!({"run_id": run_id});
        let msg = format!("正在从本机 vault 还原任务 {run_id}…");
        self.spawn_job(
            &msg,
            move |base| post_json(&base, "/api/restore/run", &payload),
            |s, value| {
                let path = as_str(&value, "saved_path");
                s.restore_result = Some(value);
                s.notice = Some(format!("还原完成：{path}"));
                s.refresh_all();
            },
        );
    }

    fn save_workspace(&mut self) {
        let workspace = self.workspace.text.trim().to_owned();
        if workspace.is_empty() {
            self.error = Some("工作区目录不能为空。".into());
            return;
        }
        let payload = json!({"workspace_dir": workspace});
        self.spawn_job(
            "正在切换工作区…",
            move |base| put_json(&base, "/api/settings", &payload),
            |s, value| {
                s.settings = value["settings"].clone();
                if let Some(ws) = s.settings["workspace_dir"].as_str() {
                    s.workspace.replace_text(ws);
                }
                s.notice = Some("工作区已保存。".into());
                s.refresh_all();
            },
        );
    }
}

fn home_dir() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

fn windows_users_root() -> Option<PathBuf> {
    for drive in ["c", "d", "e", "f"] {
        let root = PathBuf::from(format!("/mnt/{drive}/Users"));
        if root.is_dir() {
            return Some(root);
        }
    }
    None
}

fn windows_user_dir() -> Option<PathBuf> {
    let users = windows_users_root()?;
    let mut dirs: Vec<PathBuf> = std::fs::read_dir(users)
        .ok()?
        .filter_map(|entry| entry.ok().map(|e| e.path()))
        .filter(|path| path.is_dir())
        .filter(|path| {
            let name = path
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            !matches!(
                name.as_str(),
                "public" | "default" | "default user" | "all users"
            )
        })
        .collect();
    dirs.sort();
    let linux_user = std::env::var("USER").unwrap_or_default().to_ascii_lowercase();
    if !linux_user.is_empty()
        && let Some(hit) = dirs.iter().find(|path| {
            path.file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n.eq_ignore_ascii_case(&linux_user))
        })
    {
        return Some(hit.clone());
    }
    let preferred = dirs
        .iter()
        .find(|path| {
            ["Downloads", "Desktop", "Documents"]
                .iter()
                .any(|sub| path.join(sub).is_dir())
        })
        .cloned();
    preferred.or_else(|| dirs.into_iter().next())
}

fn windows_special_dirs() -> Vec<(&'static str, PathBuf)> {
    let mut out = Vec::new();
    if let Some(user) = windows_user_dir() {
        for (label, name) in [
            ("下载", "Downloads"),
            ("桌面", "Desktop"),
            ("文档", "Documents"),
        ] {
            let path = user.join(name);
            if path.is_dir() {
                out.push((label, path));
            }
        }
        if let Some(onedrive) = std::fs::read_dir(&user)
            .ok()
            .and_then(|entries| {
                entries
                    .flatten()
                    .map(|e| e.path())
                    .find(|p| {
                        p.is_dir()
                            && p.file_name()
                                .and_then(|n| n.to_str())
                                .is_some_and(|n| n.to_ascii_lowercase().starts_with("onedrive"))
                            && p.join("Desktop").is_dir()
                    })
            })
        {
            for (label, name) in [
                ("OneDrive 下载", "Downloads"),
                ("OneDrive 桌面", "Desktop"),
                ("OneDrive 文档", "Documents"),
            ] {
                let path = onedrive.join(name);
                if path.is_dir() {
                    out.push((label, path));
                }
            }
        }
        if !out.iter().any(|(_, p)| p == &user) {
            out.push(("Windows 主目录", user));
        }
    }
    out
}

fn default_picker_dir() -> PathBuf {
    if let Ok(raw) = std::env::var("MGIAUDIT_PICKER_DIR") {
        let path = normalize_picker_path(Path::new(raw.trim()));
        if path.is_dir() {
            return path;
        }
    }
    if let Some(user) = windows_user_dir() {
        for name in ["Downloads", "Desktop", "Documents"] {
            let path = user.join(name);
            if path.is_dir() {
                return path;
            }
        }
        if user.is_dir() {
            return user;
        }
    }
    let downloads = home_dir().join("Downloads");
    if downloads.is_dir() {
        return downloads;
    }
    home_dir()
}

fn normalize_picker_path(path: &Path) -> PathBuf {
    let raw = path.to_string_lossy();
    let mut text = raw.trim().to_owned();
    // 支持直接粘贴 Windows 路径：C:\Users\... -> /mnt/c/Users/...
    let bytes = text.as_bytes();
    if bytes.len() >= 3
        && bytes[0].is_ascii_alphabetic()
        && bytes[1] == b':'
        && (bytes[2] == b'\\' || bytes[2] == b'/')
    {
        let drive = (bytes[0] as char).to_ascii_lowercase();
        let rest = text[3..].replace('\\', "/");
        text = format!("/mnt/{drive}/{}", rest.trim_start_matches('/'));
    } else if text == "~" {
        text = home_dir().to_string_lossy().to_string();
    } else if let Some(rest) = text.strip_prefix("~/") {
        text = home_dir().join(rest).to_string_lossy().to_string();
    }
    let path = PathBuf::from(text);
    if path.is_absolute() {
        path
    } else {
        home_dir().join(path)
    }
}

fn is_suggestion_file(path: &Path) -> bool {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    matches!(ext.as_str(), "xlsx" | "xls" | "csv" | "docx" | "pdf")
}

fn format_file_size(bytes: u64) -> String {
    if bytes < 1024 {
        format!("{bytes} B")
    } else if bytes < 1024 * 1024 {
        format!("{:.1} KB", bytes as f64 / 1024.0)
    } else {
        format!("{:.1} MB", bytes as f64 / (1024.0 * 1024.0))
    }
}

fn read_picker_entries(dir: &Path, purpose: PickerPurpose) -> Result<Vec<PickerEntry>, String> {
    let read = std::fs::read_dir(dir).map_err(|err| format!("无法读取目录：{err}"))?;
    let mut entries = Vec::new();
    for item in read.flatten() {
        let path = item.path();
        let Ok(file_type) = item.file_type() else {
            continue;
        };
        let name = item.file_name().to_string_lossy().to_string();
        if name.starts_with('.') {
            continue;
        }
        let is_dir = file_type.is_dir();
        if purpose == PickerPurpose::Folder {
            if !is_dir {
                continue;
            }
        } else if !is_dir && !purpose.accepts(&path) {
            continue;
        }
        let size = if is_dir {
            0
        } else {
            item.metadata().map(|m| m.len()).unwrap_or(0)
        };
        entries.push(PickerEntry {
            name,
            path,
            is_dir,
            size,
        });
    }
    entries.sort_by(|a, b| {
        b.is_dir
            .cmp(&a.is_dir)
            .then_with(|| a.name.to_ascii_lowercase().cmp(&b.name.to_ascii_lowercase()))
    });
    entries.truncate(400);
    Ok(entries)
}

// ---------------------------------------------------------------------------
// Task composer suggestions (@ file references and / commands)
// ---------------------------------------------------------------------------

const TASK_COMMANDS: &[(&str, &str)] = &[
    ("/mask", "打开脱敏页，选择 Excel / Word / PDF"),
    ("/restore", "打开还原页，从本机 vault 还原"),
    ("/analyze", "先脱敏再用当前模型分析任务"),
    ("/files", "打开下载页，查看生成文件"),
    ("/policy", "打开脱敏页调整逐列策略"),
    ("/audit", "打开设置中的审计日志"),
    ("/model", "打开设置配置模型 API 连接"),
    ("/workspace", "打开设置中的本地工作区"),
    ("/clear", "清空当前输入与已添加文件"),
    ("/help", "查看 @ 与 / 使用帮助"),
];

#[derive(Clone, Debug)]
enum TaskTriggerKind {
    Files,
    Commands,
}

#[derive(Clone, Debug)]
struct TaskTrigger {
    kind: TaskTriggerKind,
    query: String,
    start: usize,
    end: usize,
    token: String,
}

#[derive(Clone)]
enum SuggestionAction {
    AttachFile {
        path: PathBuf,
        name: String,
        workspace_rel: Option<String>,
    },
    Command(&'static str),
}

#[derive(Clone)]
struct SuggestionItem {
    key: String,
    title: String,
    detail: String,
    is_command: bool,
    action: SuggestionAction,
}

fn floor_char_boundary(text: &str, mut index: usize) -> usize {
    index = index.min(text.len());
    while index > 0 && !text.is_char_boundary(index) {
        index -= 1;
    }
    index
}

fn task_trigger(s: &State) -> Option<TaskTrigger> {
    let edit = &s.task_question;
    let text = &edit.text;
    if text.is_empty() {
        return None;
    }
    let end = floor_char_boundary(text, edit.focus);
    let before = &text[..end];
    let start = before
        .char_indices()
        .rev()
        .find(|(_, c)| c.is_whitespace())
        .map(|(i, c)| i + c.len_utf8())
        .unwrap_or(0);
    let token = &before[start..];
    if let Some(rest) = token.strip_prefix('@') {
        return Some(TaskTrigger {
            kind: TaskTriggerKind::Files,
            query: rest.to_lowercase(),
            start,
            end,
            token: token.to_owned(),
        });
    }
    if let Some(rest) = token.strip_prefix('/') {
        return Some(TaskTrigger {
            kind: TaskTriggerKind::Commands,
            query: rest.to_lowercase(),
            start,
            end,
            token: token.to_owned(),
        });
    }
    None
}

fn list_local_suggestions(dir: &Path, query: &str, limit: usize) -> Vec<(String, PathBuf, u64)> {
    let Ok(read) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut items = Vec::new();
    for entry in read.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if name.starts_with('.') {
            continue;
        }
        let path = entry.path();
        if !is_suggestion_file(&path) {
            continue;
        }
        if !query.is_empty() && !name.to_lowercase().contains(query) {
            continue;
        }
        let Ok(meta) = std::fs::metadata(&path) else {
            continue;
        };
        if !meta.is_file() {
            continue;
        }
        items.push((
            name,
            path,
            meta.len(),
            meta.modified().unwrap_or(SystemTime::UNIX_EPOCH),
        ));
    }
    items.sort_by(|a, b| b.3.cmp(&a.3));
    items
        .into_iter()
        .take(limit)
        .map(|(name, path, size, _)| (name, path, size))
        .collect()
}

fn task_suggestions(s: &State, trigger: &TaskTrigger) -> Vec<SuggestionItem> {
    let mut out: Vec<SuggestionItem> = Vec::new();
    match trigger.kind {
        TaskTriggerKind::Commands => {
            let query = trigger.query.as_str();
            for (cmd, desc) in TASK_COMMANDS {
                let name = cmd.trim_start_matches('/');
                if !query.is_empty() && !name.starts_with(query) && !name.contains(query) {
                    continue;
                }
                out.push(SuggestionItem {
                    key: format!("suggest-cmd-{}", name),
                    title: (*cmd).to_owned(),
                    detail: (*desc).to_owned(),
                    is_command: true,
                    action: SuggestionAction::Command(cmd),
                });
                if out.len() >= 8 {
                    break;
                }
            }
        }
        TaskTriggerKind::Files => {
            let query = trigger.query.as_str();
            let per_root = if query.is_empty() { 4 } else { 4 };
            let mut seen: Vec<PathBuf> = Vec::new();
            let mut roots: Vec<(String, PathBuf)> = Vec::new();
            if s.recent_dir.is_dir() {
                roots.push((format!("当前目录 {}", s.recent_dir.display()), s.recent_dir.clone()));
            }
            for (label, path) in windows_special_dirs() {
                if path == s.recent_dir || roots.iter().any(|(_, p)| p == &path) {
                    continue;
                }
                roots.push((format!("Windows {label}"), path));
            }
            for (source, dir) in roots {
                for (name, path, size) in list_local_suggestions(&dir, query, per_root) {
                    if seen.contains(&path) {
                        continue;
                    }
                    seen.push(path.clone());
                    out.push(SuggestionItem {
                        key: format!("suggest-file-{}", out.len()),
                        title: name.clone(),
                        detail: format!("{source} · {}", format_file_size(size)),
                        is_command: false,
                        action: SuggestionAction::AttachFile {
                            path,
                            name,
                            workspace_rel: None,
                        },
                    });
                    if out.len() >= 6 {
                        break;
                    }
                }
                if out.len() >= 6 {
                    break;
                }
            }
            // 其次列出工作区中的已有文件，方便直接 @ 引用上传/下载结果
            let workspace_root = s.settings["workspace"]["root"]
                .as_str()
                .map(PathBuf::from)
                .or_else(|| {
                    s.settings["workspace_dir"]
                        .as_str()
                        .map(PathBuf::from)
                })
                .unwrap_or_else(|| home_dir().join("mgiaudit-workspace"));
            for item in &s.files {
                if out.len() >= 8 {
                    break;
                }
                let name = as_str(item, "name");
                let rel = as_str(item, "path");
                if name.is_empty() || rel.is_empty() {
                    continue;
                }
                let path = workspace_root.join(&rel);
                if !is_suggestion_file(&path) {
                    continue;
                }
                if !query.is_empty()
                    && !name.to_lowercase().contains(query)
                    && !rel.to_lowercase().contains(query)
                {
                    continue;
                }
                if seen.contains(&path) {
                    continue;
                }
                seen.push(path.clone());
                out.push(SuggestionItem {
                    key: format!("suggest-workspace-{}", out.len()),
                    title: name.clone(),
                    detail: format!("工作区 · {rel}"),
                    is_command: false,
                    action: SuggestionAction::AttachFile {
                        path,
                        name,
                        workspace_rel: Some(rel),
                    },
                });
            }
        }
    }
    out
}

impl State {
    fn replace_task_range(&mut self, start: usize, end: usize, replacement: &str) {
        let mut next = self.task_question.text.clone();
        let start = floor_char_boundary(&next, start.min(next.len()));
        let end = floor_char_boundary(&next, end.min(next.len())).max(start);
        next.replace_range(start..end, replacement);
        self.task_question.replace_text(&next);
        let cursor = (start + replacement.len()).min(next.len());
        self.task_question.focus = cursor;
        self.task_question.anchor = cursor;
    }

    fn task_edit_changed(&mut self) -> &mut TextEdit {
        self.task_popup_index = 0;
        self.task_popup_dismissed.clear();
        &mut self.task_question
    }

    fn run_command(&mut self, cmd: &'static str, tx: &mut Tx) {
        match cmd {
            "/mask" | "/policy" => {
                self.page = Page::Mask;
                if cmd == "/policy" {
                    self.notice = Some("在脱敏页选择文件并调整逐列脱敏策略。".into());
                }
            }
            "/restore" => self.page = Page::Restore,
            "/files" => self.page = Page::Files,
            "/audit" => {
                self.page = Page::Settings;
                self.notice = Some("审计日志已移入“设置”页底部。".into());
            }
            "/model" => {
                self.page = Page::Settings;
                self.notice = Some("可在“设置 → LLM API 连接”中自定义 Base URL、模型与 API Key。".into());
            }
            "/workspace" => {
                self.page = Page::Settings;
                self.notice = Some("可在“设置 → 本地工作区”中点击“浏览…”选择目录。".into());
            }
            "/analyze" => {
                if self.task_question.text.trim().is_empty() {
                    self.notice = Some("请输入分析需求，然后点击“发送”开始分析。".into());
                } else {
                    self.begin_agent();
                }
            }
            "/clear" => {
                self.task_question.replace_text("");
                self.task_files.clear();
                self.task_result = None;
                self.error = None;
                self.notice = Some("已清空当前会话。".into());
            }
            "/help" => self.help_modal = true,
            _ => {}
        }
        self.task_popup_index = 0;
        self.task_popup_dismissed.clear();
        tx.color_motion(Spring::new(0.18, 0.0));
        tx.motion(Spring::new(0.25, 0.0));
    }

    fn apply_suggestion(
        &mut self,
        action: SuggestionAction,
        start: usize,
        end: usize,
        tx: &mut Tx,
    ) {
        match action {
            SuggestionAction::Command(cmd) => {
                self.replace_task_range(start, end, "");
                self.run_command(cmd, tx);
            }
            SuggestionAction::AttachFile {
                path,
                name,
                workspace_rel,
            } => {
                self.replace_task_range(start, end, &format!("@{name} "));
                if let Some(parent) = path.parent() {
                    self.recent_dir = parent.to_path_buf();
                }
                self.task_popup_index = 0;
                self.task_popup_dismissed.clear();
                let ext = path
                    .extension()
                    .and_then(|e| e.to_str())
                    .unwrap_or("")
                    .to_ascii_lowercase();
                if matches!(ext.as_str(), "xlsx" | "xls" | "csv") {
                    if let Some(rel) = workspace_rel {
                        if !self.task_files.iter().any(|(p, _)| p == &rel) {
                            self.task_files.push((rel, name.clone()));
                        }
                        self.notice = Some(format!("已引用工作区文件 {name}。"));
                    } else if path.is_file() {
                        self.begin_upload_task(path);
                    } else {
                        self.error = Some(format!("文件不存在：{}", path.display()));
                    }
                } else if matches!(ext.as_str(), "docx" | "pdf") {
                    self.page = Page::Mask;
                    if path.is_file() {
                        self.begin_inspect_doc(path);
                    } else if let Some(rel) = workspace_rel {
                        let root = self.settings["workspace"]["root"]
                            .as_str()
                            .map(PathBuf::from)
                            .unwrap_or_else(|| home_dir().join("mgiaudit-workspace"));
                        self.begin_inspect_doc(root.join(rel));
                    }
                } else {
                    self.error = Some("仅支持 .xlsx/.xls/.csv 分析数据，或 .docx/.pdf 文档。".into());
                }
                tx.color_motion(Spring::new(0.18, 0.0));
                tx.motion(Spring::new(0.25, 0.0));
            }
        }
    }
}

fn task_composer_suggestions(s: &State) -> Option<(TaskTrigger, Vec<SuggestionItem>)> {
    let trigger = task_trigger(s)?;
    if !s.task_popup_dismissed.is_empty() && s.task_popup_dismissed == trigger.token {
        return None;
    }
    let items = task_suggestions(s, &trigger);
    if items.is_empty() {
        return None;
    }
    Some((trigger, items))
}

// ---------------------------------------------------------------------------
// Local HTTP client (127.0.0.1 daemon, no extra dependency)
// ---------------------------------------------------------------------------

fn find_bytes(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

fn http_request(
    base: &str,
    method: &str,
    path: &str,
    headers: &[(&str, String)],
    body: Option<&[u8]>,
) -> Result<Vec<u8>, String> {
    let rest = base
        .strip_prefix("http://")
        .ok_or_else(|| "仅支持本地 http:// 服务。".to_string())?;
    let (host, port) = rest
        .split_once(':')
        .map(|(h, p)| (h, p.parse::<u16>().unwrap_or(80)))
        .unwrap_or((rest, 80));
    let addr = format!("{host}:{port}");
    let mut stream =
        TcpStream::connect(&addr).map_err(|err| format!("无法连接本地服务 {addr}：{err}"))?;
    stream
        .set_read_timeout(Some(Duration::from_secs(600)))
        .map_err(|err| err.to_string())?;
    stream
        .set_write_timeout(Some(Duration::from_secs(30)))
        .map_err(|err| err.to_string())?;
    let mut req = format!(
        "{method} {path} HTTP/1.1\r\nHost: {host}:{port}\r\nAccept: application/json\r\nConnection: close\r\n"
    );
    for (key, value) in headers {
        req.push_str(&format!("{key}: {value}\r\n"));
    }
    if let Some(job_id) = current_job_id() {
        req.push_str(&format!("X-Job-Id: {job_id}\r\n"));
    }
    if let Some(data) = body {
        req.push_str(&format!("Content-Length: {}\r\n", data.len()));
    }
    req.push_str("\r\n");
    stream
        .write_all(req.as_bytes())
        .map_err(|err| format!("请求发送失败：{err}"))?;
    if let Some(data) = body {
        stream
            .write_all(data)
            .map_err(|err| format!("请求体发送失败：{err}"))?;
    }
    let mut buf = Vec::new();
    stream
        .read_to_end(&mut buf)
        .map_err(|err| format!("响应读取失败：{err}"))?;
    let split = find_bytes(&buf, b"\r\n\r\n").ok_or_else(|| "本地服务响应格式错误。".to_string())?;
    let head = String::from_utf8_lossy(&buf[..split]);
    let status = head
        .lines()
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|code| code.parse::<u16>().ok())
        .ok_or_else(|| "无法解析本地服务响应状态。".to_string())?;
    let body = &buf[split + 4..];
    if !(200..300).contains(&status) {
        let message = serde_json::from_slice::<Value>(body)
            .ok()
            .and_then(|value| value.get("error").and_then(Value::as_str).map(str::to_owned))
            .unwrap_or_else(|| String::from_utf8_lossy(body).to_string());
        return Err(if message.trim().is_empty() {
            format!("本地服务请求失败（HTTP {status}）")
        } else {
            message
        });
    }
    Ok(body.to_vec())
}

fn get_json(base: &str, path: &str) -> Result<Value, String> {
    let body = http_request(base, "GET", path, &[], None)?;
    serde_json::from_slice(&body).map_err(|err| format!("响应 JSON 解析失败：{err}"))
}

fn post_json(base: &str, path: &str, payload: &Value) -> Result<Value, String> {
    let data = serde_json::to_vec(payload).map_err(|err| err.to_string())?;
    let headers = vec![("Content-Type", "application/json".to_string())];
    let body = http_request(base, "POST", path, &headers, Some(&data))?;
    serde_json::from_slice(&body).map_err(|err| format!("响应 JSON 解析失败：{err}"))
}

fn put_json(base: &str, path: &str, payload: &Value) -> Result<Value, String> {
    let data = serde_json::to_vec(payload).map_err(|err| err.to_string())?;
    let headers = vec![("Content-Type", "application/json".to_string())];
    let body = http_request(base, "PUT", path, &headers, Some(&data))?;
    serde_json::from_slice(&body).map_err(|err| format!("响应 JSON 解析失败：{err}"))
}

fn send_job_control_async(base: String, job_id: String, action: &'static str, attempts: usize) {
    std::thread::spawn(move || {
        let payload = json!({"job_id": job_id, "action": action});
        for attempt in 0..attempts.max(1) {
            if let Ok(value) = post_json(&base, "/api/job/control", &payload)
                && value.get("ok").and_then(Value::as_bool).unwrap_or(false)
            {
                return;
            }
            if attempt + 1 < attempts {
                std::thread::sleep(Duration::from_millis(80));
            }
        }
    });
}

fn encode_component(raw: &str) -> String {
    let mut out = String::new();
    for byte in raw.as_bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~') {
            out.push(*byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

fn post_bytes(base: &str, path: &str, filename: &str, data: &[u8]) -> Result<Value, String> {
    let headers = vec![
        ("Content-Type", "application/octet-stream".to_string()),
        ("X-Filename", encode_component(filename)),
    ];
    let body = http_request(base, "POST", path, &headers, Some(data))?;
    serde_json::from_slice(&body).map_err(|err| format!("响应 JSON 解析失败：{err}"))
}

// ---------------------------------------------------------------------------
// Daemon bootstrap
// ---------------------------------------------------------------------------

fn find_project_root() -> PathBuf {
    if let Ok(root) = std::env::var("MGIAUDIT_PROJECT_ROOT") {
        let path = PathBuf::from(root);
        if path.exists() {
            return path;
        }
    }
    let cwd = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    let mut dir = cwd.clone();
    for _ in 0..8 {
        if dir.join("mgiaudit-desktop").is_file() && dir.join(".venv").is_dir() {
            return dir;
        }
        if !dir.pop() {
            break;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors() {
            if ancestor.join("mgiaudit-desktop").is_file() && ancestor.join(".venv").is_dir() {
                return ancestor.to_path_buf();
            }
        }
    }
    cwd
}

fn ensure_backend() -> Result<String, String> {
    if let Ok(url) = std::env::var("MGIAUDIT_DESKTOP_URL") {
        let url = url.trim().trim_end_matches('/').to_owned();
        if !url.is_empty() {
            return Ok(url);
        }
    }
    let root = find_project_root();
    let venv_python = root.join(".venv").join("bin").join("python");
    let python = if venv_python.is_file() {
        venv_python.to_string_lossy().to_string()
    } else {
        std::env::var("MGIAUDIT_PYTHON").unwrap_or_else(|_| "python3".into())
    };
    let output = Command::new(&python)
        .current_dir(&root)
        .args(["-m", "mgiaudit.desktop", "--no-window"])
        .output()
        .map_err(|err| format!("无法启动 Python 后端（{python}）：{err}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        return Err(format!(
            "后台服务启动失败：{}{}",
            stderr.trim(),
            stdout.trim()
        ));
    }
    let home = std::env::var("MGIAUDIT_DESKTOP_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|_| {
            PathBuf::from(std::env::var("HOME").unwrap_or_else(|_| ".".into()))
                .join(".config")
                .join("mgiaudit-desktop")
        });
    if let Ok(text) = std::fs::read_to_string(home.join("daemon.json"))
        && let Ok(value) = serde_json::from_str::<Value>(&text)
        && let Some(url) = value["url"].as_str()
    {
        return Ok(url.trim_end_matches('/').to_owned());
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    if let Some(pos) = stdout.find("http://") {
        let tail = &stdout[pos..];
        let end = tail
            .find(|c: char| c.is_whitespace() || c == '（' || c == '）')
            .unwrap_or(tail.len());
        return Ok(tail[..end].trim_end_matches('/').to_owned());
    }
    Err("后台服务已启动，但无法读取监听地址。".into())
}

// ---------------------------------------------------------------------------
// JSON helpers
// ---------------------------------------------------------------------------

fn as_str(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned()
}

fn as_u64(value: &Value, key: &str) -> u64 {
    value.get(key).and_then(Value::as_u64).unwrap_or(0)
}

fn kind_label(kind: &str) -> &'static str {
    match kind {
        "token" => "一致性 Token",
        "text_redact" => "文本内嵌替换",
        "affine" => "数值仿射",
        "scale" => "比例缩放",
        "date_shift" => "日期平移",
        "keep" => "保留原值",
        _ => "未知策略",
    }
}

fn fetch_refresh(base: &str) -> Result<Value, String> {
    let boot = get_json(base, "/api/bootstrap")?;
    let files = get_json(base, "/api/workspace/files")?;
    let audit = get_json(base, "/api/audit?limit=200")?;
    Ok(json!({"boot": boot, "files": files, "audit": audit}))
}

// ---------------------------------------------------------------------------
// Everforest visual language (original mgiaudit desktop / OpenCode Rune v1)
// ---------------------------------------------------------------------------

const SIDEBAR_W: f32 = 302.0;
const SIDEBAR_COLLAPSED_W: f32 = 62.0;
const TITLEBAR_H: f32 = 36.0;

const WORDMARK_ANIM_DUR: f32 = 1.95;

// `mgiaudit` in a 5x7 pin grid. The grid is rendered as independent pins so a click can pop the
// letters apart and let them settle back, inspired by OpenCode Rune's new-session wordmark egg.
const WORDMARK_GLYPHS: [[u8; 7]; 8] = [
    // m
    [0b00000, 0b00000, 0b11011, 0b10101, 0b10101, 0b10101, 0b10001],
    // g
    [0b00000, 0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b01110],
    // i
    [0b00100, 0b00000, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100],
    // a
    [0b00000, 0b00000, 0b01110, 0b00001, 0b01111, 0b10001, 0b01111],
    // u
    [0b00000, 0b00000, 0b10001, 0b10001, 0b10001, 0b10001, 0b01111],
    // d
    [0b00001, 0b00001, 0b01111, 0b10001, 0b10001, 0b10001, 0b01111],
    // i
    [0b00100, 0b00000, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100],
    // t
    [0b00100, 0b00100, 0b11111, 0b00100, 0b00100, 0b00100, 0b00011],
];

const WM_COLS: f32 = 47.0;
const WM_ROWS: f32 = 7.0;

fn mix_color(a: Color, b: Color, t: f32) -> Color {
    let t = t.clamp(0.0, 1.0);
    Color {
        r: a.r + (b.r - a.r) * t,
        g: a.g + (b.g - a.g) * t,
        b: a.b + (b.b - a.b) * t,
        a: a.a + (b.a - a.a) * t,
    }
}

fn scale_color(c: Color, factor: f32) -> Color {
    Color {
        r: (c.r * factor).clamp(0.0, 1.0),
        g: (c.g * factor).clamp(0.0, 1.0),
        b: (c.b * factor).clamp(0.0, 1.0),
        a: c.a,
    }
}

fn pin_hash(seed: u32, idx: u32) -> f32 {
    let mut x = seed
        .wrapping_mul(0x9E37_79B9)
        .wrapping_add(idx.wrapping_mul(0x85EB_CA6B))
        .wrapping_add(0x1656_67B1);
    x ^= x >> 15;
    x = x.wrapping_mul(0x2C1B_3C6D);
    x ^= x >> 12;
    x = x.wrapping_mul(0x297A_2D39);
    x ^= x >> 15;
    (x & 0x00FF_FFFF) as f32 / 16_777_215.0
}

fn ease_out_cubic(x: f32) -> f32 {
    let x = x.clamp(0.0, 1.0);
    1.0 - (1.0 - x).powi(3)
}

fn ease_in_out(x: f32) -> f32 {
    let x = x.clamp(0.0, 1.0);
    if x < 0.5 {
        2.0 * x * x
    } else {
        1.0 - (-2.0 * x + 2.0).powi(2) / 2.0
    }
}

fn ease_out_back(x: f32) -> f32 {
    let x = x.clamp(0.0, 1.0);
    let c1 = 1.70158_f32;
    let c3 = c1 + 1.0;
    1.0 + c3 * (x - 1.0).powi(3) + c1 * (x - 1.0).powi(2)
}

fn wordmark_flight(t: f32, delay: f32) -> f32 {
    let t = (t - delay).max(0.0);
    if t <= 0.0 {
        0.0
    } else if t < 0.26 {
        1.12 * ease_out_cubic(t / 0.26)
    } else if t < 0.94 {
        let p = (t - 0.26) / 0.68;
        1.12 - 0.24 * ease_in_out(p)
    } else if t < 1.68 {
        let p = (t - 0.94) / 0.74;
        0.88 * (1.0 - ease_out_back(p))
    } else {
        0.0
    }
}

fn wordmark_pin_shape(w: f32, h: f32, o: Pal, t: f32, seed: u32, hover: bool) -> Shape {
    let margin_x = (w * 0.035).clamp(2.0, 16.0);
    let margin_y = (h * 0.08).clamp(1.0, 12.0);
    let pitch = ((w - margin_x * 2.0) / WM_COLS)
        .min((h - margin_y * 2.0) / WM_ROWS)
        .max(1.0);
    let content_w = WM_COLS * pitch;
    let content_h = WM_ROWS * pitch;
    let ox = (w - content_w) * 0.5;
    let oy = (h - content_h) * 0.5;
    let gap = pitch * 0.20;
    let block = (pitch - gap).max(0.6);
    let radius = (block * 0.24).min(4.0);
    let center_x = ox + content_w * 0.5;
    let center_y = oy + content_h * 0.5;
    let half_w = (content_w * 0.5).max(1.0);
    let half_h = (content_h * 0.5).max(1.0);

    let rest_base = mix_color(o.muted, o.fg_soft, if hover { 0.48 } else { 0.18 })
        .alpha(if hover { 0.95 } else { 0.82 });

    let mut shape = Shape::new();
    let mut pin_idx = 0u32;
    for (letter_idx, glyph) in WORDMARK_GLYPHS.iter().enumerate() {
        let letter_col = letter_idx as f32 * 6.0;
        for (row, mask) in glyph.iter().enumerate() {
            for col in 0..5 {
                if (mask >> (4 - col)) & 1 == 0 {
                    continue;
                }
                let gx = letter_col + col as f32;
                let gy = row as f32;
                let x = ox + gx * pitch + gap * 0.5;
                let y = oy + gy * pitch + gap * 0.5;
                let r1 = pin_hash(seed, pin_idx.wrapping_mul(7).wrapping_add(1));
                let r2 = pin_hash(seed, pin_idx.wrapping_mul(7).wrapping_add(2));
                let r3 = pin_hash(seed, pin_idx.wrapping_mul(7).wrapping_add(3));
                let r4 = pin_hash(seed, pin_idx.wrapping_mul(7).wrapping_add(4));
                let r5 = pin_hash(seed, pin_idx.wrapping_mul(7).wrapping_add(5));
                let delay = r5 * 0.10 + (gx / WM_COLS) * 0.05;
                let flight = if t > 0.0 {
                    wordmark_flight(t, delay)
                } else {
                    0.0
                };
                let rest_shade = 0.90 + 0.18 * pin_hash(0, pin_idx);
                let mut color = scale_color(rest_base, rest_shade);
                if hover && t <= 0.0 {
                    color = mix_color(color, o.fg_soft, 0.16);
                }
                if flight.abs() > 0.001 || t > 0.0 {
                    let burst = (flight.abs() / 1.12).clamp(0.0, 1.0);
                    let wave = if t > 1.22 && t < 1.88 {
                        let col_norm = gx / WM_COLS;
                        let sweep = ((t - 1.22) / 0.56).clamp(0.0, 1.0) * 1.15 - 0.08;
                        (1.0 - (col_norm - sweep).abs() * 5.5).max(0.0)
                    } else {
                        0.0
                    };
                    color = mix_color(color, o.accent, burst * 0.82);
                    color = mix_color(color, o.accent_hover, wave * 0.88);
                    color = mix_color(color, o.text, wave * burst * 0.25);
                    color = color.alpha(1.0);
                    let cx = x + block * 0.5;
                    let cy = y + block * 0.5;
                    if flight.abs() > 0.001 {
                        let nx = (cx - center_x) / half_w;
                        let ny = (cy - center_y) / half_h;
                        let ang = ny.atan2(nx) + (r1 - 0.5) * 2.25;
                        let mag = 2.1 + 3.6 * r2 + 0.8 * (nx.abs() + ny.abs());
                        let dx = ang.cos() * mag * pitch * flight;
                        let dy = ang.sin() * mag * pitch * flight * 0.82
                            + (0.9 + 1.9 * r4) * pitch * flight.max(0.0).powf(1.35);
                        let scale = (1.0 + 0.30 * flight).clamp(0.78, 1.38);
                        let rot = (r3 * 2.0 - 1.0) * (2.4 + 0.9 * r4) * flight;
                        let half = block * 0.5 * scale;
                        let (sin_r, cos_r) = rot.sin_cos();
                        let mut pts = [[0.0_f32; 2]; 4];
                        for (i, (sx, sy)) in [
                            (-1.0_f32, -1.0_f32),
                            (1.0, -1.0),
                            (1.0, 1.0),
                            (-1.0, 1.0),
                        ]
                        .into_iter()
                        .enumerate()
                        {
                            let lx = sx * half;
                            let ly = sy * half;
                            pts[i] = [
                                cx + dx + lx * cos_r - ly * sin_r,
                                cy + dy + lx * sin_r + ly * cos_r,
                            ];
                        }
                        shape = shape.fill(pts.to_vec(), color);
                    } else {
                        shape = shape.rounded_rect([x, y, block, block], radius, color);
                    }
                } else {
                    shape = shape.rounded_rect([x, y, block, block], radius, color);
                }
                pin_idx += 1;
            }
        }
    }

    // A pair of eyes peeks out of the `d` counter on hover (a nod to the lodger in OpenCode Rune).
    let eyes_visible = hover && (t <= 0.0 || wordmark_flight(t, 0.0).abs() < 0.04);
    if eyes_visible {
        let d_col = 5.0 * 6.0;
        let eye_size = (block * 0.48).max(1.0);
        let eye_y = oy + 4.0 * pitch;
        for eye_col in [1.35_f32, 2.65_f32] {
            let eye_x = ox + (d_col + eye_col) * pitch;
            shape = shape.rounded_rect(
                [
                    eye_x - eye_size * 0.5,
                    eye_y - eye_size * 0.5,
                    eye_size,
                    eye_size,
                ],
                eye_size * 0.42,
                o.text,
            );
        }
    }
    shape
}

fn wordmark_pin_el(s: &State, o: Pal) -> El {
    let t = s.wordmark_anim_t;
    let seed = s.wordmark_anim_seed;
    let hover = s.wordmark_hover;
    el().key("landing-wordmark")
        .role("button")
        .label("mgiaudit 标志，点击播放动画")
        .focusable(true)
        .press_on_return()
        .hit()
        .cursor(Cursor::Pointer)
        .w_full()
        .max_w(660.0)
        .h(106.0)
        .mb(30.0)
        .on_hover_change(|s: &mut State, inside, tx| {
            if s.wordmark_hover != inside {
                s.wordmark_hover = inside;
                tx.instant();
            }
        })
        .on_press(|s: &mut State, tx: &mut Tx| s.play_wordmark_animation(tx))
        .child(
            canvas_with(move |[w, h], _scale| wordmark_pin_shape(w, h, o, t, seed, hover))
                .key("landing-wordmark-canvas")
                .w_full()
                .h_full()
                .a11y_hidden(),
        )
}

fn wordmark_static_el(o: Pal) -> El {
    canvas_with(move |[w, h], _scale| wordmark_pin_shape(w, h, o, 0.0, 0, false))
}

static TARGET_ICON: Icon = Icon {
    name: "target",
    view: 16.0,
    body: r#"<circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" stroke-width="1.4"/><circle cx="8" cy="8" r="1.6" fill="currentColor"/>"#,
};

static WIN_MIN: Icon = Icon {
    name: "win-minimize",
    view: 12.0,
    body: r#"<path d="M1 6h10" fill="none" stroke="currentColor" stroke-width="1.15" stroke-linecap="round"/>"#,
};

static WIN_MAX: Icon = Icon {
    name: "win-maximize",
    view: 12.0,
    body: r#"<rect x="1.5" y="1.5" width="9" height="9" rx="1" fill="none" stroke="currentColor" stroke-width="1.1"/>"#,
};

static WIN_RESTORE: Icon = Icon {
    name: "win-restore",
    view: 12.0,
    body: r#"<path d="M3.5 3.5V2.5c0-.55.45-1 1-1h5c.55 0 1 .45 1 1v5c0 .55-.45 1-1 1H8.5" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round" stroke-linejoin="round"/><rect x="1.5" y="3.5" width="7" height="7" rx="1" fill="none" stroke="currentColor" stroke-width="1.1"/>"#,
};

static WIN_CLOSE: Icon = Icon {
    name: "win-close",
    view: 12.0,
    body: r#"<path d="M2 2l8 8M10 2 2 10" fill="none" stroke="currentColor" stroke-width="1.15" stroke-linecap="round"/>"#,
};

#[derive(Clone, Copy)]
struct Pal {
    root: Color,
    panel: Color,
    surface: Color,
    layer2: Color,
    input: Color,
    border: Color,
    border_weak: Color,
    text: Color,
    fg_soft: Color,
    muted: Color,
    faint: Color,
    accent: Color,
    accent_hover: Color,
    accent_ink: Color,
    hover: Color,
    pick_hover: Color,
    success: Color,
    danger: Color,
}

fn pal() -> Pal {
    let cream = Color::srgb(0xd3c6aa);
    let green = Color::srgb(0xa7c080);
    Pal {
        root: Color::srgb(0x21282d),
        panel: Color::srgb(0x2d353b),
        surface: Color::srgb(0x353d43),
        layer2: Color::srgb(0x3e454b),
        input: Color::srgb(0x2d353b),
        border: cream.alpha(0.13),
        border_weak: cream.alpha(0.075),
        text: cream,
        fg_soft: Color::srgb(0xc5bba3),
        muted: Color::srgb(0x96a093),
        faint: Color::srgb(0x7a8176),
        accent: green,
        accent_hover: Color::srgb(0xb6cb95),
        accent_ink: Color::srgb(0x1f272b),
        hover: Color::srgb(0x2e3539),
        pick_hover: Color::srgb(0x39433f),
        success: green,
        danger: Color::srgb(0xe67e80),
    }
}

fn f_body() -> TextStyle {
    TextStyle::new(13.5, 400.0).lh(20.0)
}

fn f_label() -> TextStyle {
    TextStyle::new(13.0, 500.0).lh(18.0)
}

fn f_small() -> TextStyle {
    TextStyle::new(12.0, 400.0).lh(16.0)
}

fn f_title() -> TextStyle {
    TextStyle::new(14.5, 600.0).lh(21.0)
}

fn f_heading() -> TextStyle {
    TextStyle::new(21.0, 600.0).lh(29.0)
}

fn f_mono() -> TextStyle {
    TextStyle::new(12.0, 400.0).lh(19.0).mono()
}

fn f_nav() -> TextStyle {
    TextStyle::new(14.0, 400.0).lh(20.0)
}

fn f_input() -> TextStyle {
    TextStyle::new(15.0, 400.0).lh(22.0)
}

fn ui_button(
    key: impl Into<String>,
    label: impl Into<String>,
    glyph: Option<&'static Icon>,
    primary: bool,
    disabled: bool,
    o: Pal,
) -> El {
    let key = key.into();
    let label = label.into();
    let ink = if primary { o.accent_ink } else { o.fg_soft };
    let fill = if primary { o.accent } else { Color::TRANSPARENT };
    let content = if let Some(glyph) = glyph {
        row()
            .gap(7.0)
            .center_y()
            .child(icon(glyph, 16.0).color(ink))
            .child(
                text(label.clone())
                    .font(if primary {
                        TextStyle::new(13.5, 600.0).lh(18.0)
                    } else {
                        f_label()
                    })
                    .color(ink),
            )
    } else {
        row().child(
            text(label.clone())
                .font(if primary {
                    TextStyle::new(13.5, 600.0).lh(18.0)
                } else {
                    f_label()
                })
                .color(ink),
        )
    };
    el().key(key)
        .role("button")
        .label(label)
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .disabled(disabled)
        .h(if primary { 36.0 } else { 34.0 })
        .px(14.0)
        .center()
        .radius(9.0)
        .fill(fill)
        .border(1.0, if primary { Color::TRANSPARENT } else { o.border })
        .opacity(if disabled { 0.55 } else { 1.0 })
        .hover_fill(if primary {
            o.accent_hover
        } else {
            o.text.alpha(0.06)
        })
        .press_fill(if primary {
            Color::srgb(0x94ad70)
        } else {
            o.text.alpha(0.10)
        })
        .child(content)
}

fn ui_icon_button(
    key: impl Into<String>,
    glyph: &'static Icon,
    label: impl Into<String>,
    disabled: bool,
    tint: Color,
    o: Pal,
) -> El {
    el().key(key.into())
        .role("button")
        .label(label.into())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .disabled(disabled)
        .size(32.0, 32.0)
        .center()
        .radius(7.0)
        .fill(Color::TRANSPARENT)
        .opacity(if disabled { 0.5 } else { 1.0 })
        .hover_fill(o.text.alpha(0.07))
        .press_fill(o.text.alpha(0.12))
        .child(icon(glyph, 18.0).color(tint))
}

fn ui_card(o: Pal) -> El {
    col()
        .w_full()
        .gap(10.0)
        .padding(14.0)
        .radius(12.0)
        .fill(o.surface)
        .border(1.0, o.border_weak)
}

fn hairline(key: impl Into<String>, color: Color) -> El {
    el().key(key.into()).w_full().h(1.0).fill(color).a11y_hidden()
}

fn ui_input(
    edit: &TextEdit,
    key: impl Into<String>,
    label: impl Into<String>,
    placeholder: impl Into<String>,
    o: Pal,
    on_edit: impl Fn(&mut State) -> &mut TextEdit + 'static,
) -> El {
    text_input(edit, f_body())
        .key(key.into())
        .label(label.into())
        .placeholder(placeholder.into(), o.faint)
        .color(o.text)
        .w_full()
        .h(34.0)
        .px(10.0)
        .radius(8.0)
        .fill(o.input)
        .border(1.0, o.border_weak)
        .focus_border(o.accent.alpha(0.6))
        .on_edit(on_edit)
}

fn parsed_date(value: &str) -> String {
    value.replace('T', " ").chars().take(19).collect()
}

fn page_icon(page: Page) -> &'static Icon {
    match page {
        Page::Task => &ic::NEW_SESSION,
        Page::Mask => &ic::SHIELD,
        Page::Restore => &ic::ARROW_UNDO_DOWN,
        Page::Files => &ic::DOWNLOAD,
        Page::Settings => &ic::SETTINGS_GEAR,
    }
}

fn file_badge(glyph: &'static Icon, o: Pal) -> El {
    row()
        .size(38.0, 38.0)
        .center()
        .radius(10.0)
        .fill(o.panel)
        .border(1.0, o.border_weak)
        .child(icon(glyph, 20.0).color(o.accent))
}

// ---------------------------------------------------------------------------
// Custom titlebar — Windows 11 caption controls
// ---------------------------------------------------------------------------

fn caption_button(
    key: &'static str,
    glyph: &'static Icon,
    label: &'static str,
    close: bool,
) -> El {
    el().key(key)
        .role("button")
        .label(label)
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .w(46.0)
        .h(TITLEBAR_H)
        .center()
        .fill(Color::TRANSPARENT)
        .hover_fill(if close {
            Color::srgb(0xc42b1c)
        } else {
            Color::WHITE.alpha(0.09)
        })
        .press_fill(if close {
            Color::srgb(0xb32a1c)
        } else {
            Color::WHITE.alpha(0.15)
        })
        .no_window_drag()
        .child(icon(glyph, 15.0).color(if close {
            Color::srgb(0xf0f0f0)
        } else {
            Color::srgb(0xe4e4e4)
        }))
}

fn titlebar(o: Pal, maximized: bool) -> El {
    let max_icon = if maximized { &WIN_RESTORE } else { &WIN_MAX };
    row()
        .key("titlebar")
        .w_full()
        .h(TITLEBAR_H)
        .fill(o.root)
        .window_drag()
        .child(
            row()
                .h_full()
                .px(14.0)
                .center_y()
                .child(
                    wordmark_static_el(o)
                        .key("brand-wordmark")
                        .size(98.0, 17.0),
                ),
        )
        .child(spacer())
        .child(
            caption_button("win-min", &WIN_MIN, "最小化", false)
                .on_press(|_: &mut State, tx: &mut Tx| tx.minimize()),
        )
        .child(
            caption_button(
                "win-max",
                max_icon,
                if maximized { "还原窗口" } else { "最大化" },
                false,
            )
            .on_press(|_: &mut State, tx: &mut Tx| tx.toggle_maximized()),
        )
        .child(
            caption_button("win-close", &WIN_CLOSE, "关闭窗口", true)
                .on_press(|_: &mut State, tx: &mut Tx| tx.close_window()),
        )
}

// ---------------------------------------------------------------------------
// Sidebar
// ---------------------------------------------------------------------------

fn nav_button(
    page: Page,
    label: &str,
    glyph: &'static Icon,
    o: Pal,
    active: bool,
    expanded: bool,
) -> El {
    let ink = if active { o.text } else { o.faint };
    let hover_ink = if active { o.text } else { o.muted };
    let mut item = row()
        .key(format!("nav-{page:?}"))
        .role("button")
        .label(label.to_owned())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .h(40.0)
        .center_y()
        .radius(8.0)
        .fill(if active { o.hover } else { Color::TRANSPARENT })
        .hover_fill(o.hover)
        .press_fill(o.layer2)
        .hover_group()
        .on_press(move |s: &mut State, tx: &mut Tx| {
            if s.page != page {
                s.page = page;
                tx.color_motion(Spring::new(0.18, 0.0));
                tx.motion(Spring::new(0.26, 0.0));
            }
        });
    if expanded {
        item = item
            .w_full()
            .px(13.0)
            .gap(13.0)
            .child(icon(glyph, 19.0).color(ink).group_color(hover_ink))
            .child(
                text(label.to_owned())
                    .font(f_nav())
                    .color(ink)
                    .group_color(hover_ink)
                    .grow(1.0)
                    .truncate(),
            );
    } else {
        item = item
            .w(46.0)
            .center()
            .child(icon(glyph, 19.0).color(ink).group_color(hover_ink));
    }
    item
}

fn sidebar(s: &State, o: Pal) -> El {
    let expanded = s.sidebar_open;
    let mut inner = col()
        .key("sidebar-inner")
        .w(SIDEBAR_W)
        .h_full()
        .min_h(0.0)
        .fill(o.root);

    inner = inner.child(
        row()
            .w_full()
            .h(46.0)
            .px(if expanded { 14.0 } else { 15.0 })
            .gap(8.0)
            .center_y()
            .child(
                ui_icon_button(
                    "sidebar-toggle",
                    if expanded {
                        &ic::SIDEBAR_ACTIVE
                    } else {
                        &ic::SIDEBAR
                    },
                    if expanded { "收起侧栏" } else { "展开侧栏" },
                    false,
                    o.faint,
                    o,
                )
                .on_press(|s: &mut State, tx: &mut Tx| {
                    s.toggle_sidebar();
                    tx.color_motion(Spring::new(0.2, 0.0));
                }),
            ),
    );

    let mut nav = col()
        .w_full()
        .gap(2.0)
        .px(if expanded { 10.0 } else { 8.0 })
        .pt(8.0);
    for (page, label, glyph) in [
        (Page::Task, "新建", &ic::NEW_SESSION),
        (Page::Mask, "脱敏", &ic::SHIELD),
        (Page::Restore, "还原", &ic::ARROW_UNDO_DOWN),
        (Page::Files, "下载", &ic::DOWNLOAD),
        (Page::Settings, "设置", &ic::SETTINGS_GEAR),
    ] {
        nav = nav.child(nav_button(page, label, glyph, o, s.page == page, expanded));
    }
    inner = inner.child(nav);

    if expanded {
        inner = inner.child(
            row()
                .w_full()
                .h(32.0)
                .mt(22.0)
                .px(20.0)
                .gap(8.0)
                .center_y()
                .child(text("任务记录").font(f_nav()).color(o.faint).grow(1.0))
                .child(
                    text(format!("{}", s.runs.len()))
                        .font(f_small())
                        .color(o.faint.alpha(0.85)),
                ),
        );

        let mut runs_col = col().w_full().gap(2.0).px(10.0).pt(2.0);
        for run in s.runs.iter().take(12) {
            let id = as_str(run, "id");
            let label = as_str(run, "masked_filename");
            let source = as_str(run, "source_filename");
            let name = if label.is_empty() { source } else { label };
            let id_click = id.clone();
            let name_for_label = name.clone();
            runs_col = runs_col.child(
                row()
                    .key(format!("side-run-{id}"))
                    .role("button")
                    .label(name_for_label.clone())
                    .focusable(true)
                    .press_on_return()
                    .cursor(Cursor::Pointer)
                    .w_full()
                    .h(36.0)
                    .px(12.0)
                    .gap(11.0)
                    .center_y()
                    .radius(8.0)
                    .fill(Color::TRANSPARENT)
                    .hover_fill(o.hover)
                    .press_fill(o.layer2)
                    .hover_group()
                    .on_press(move |s: &mut State, tx: &mut Tx| {
                        s.page = Page::Restore;
                        s.notice = Some(format!("已切换到还原记录：{id_click}"));
                        tx.color_motion(Spring::new(0.18, 0.0));
                        tx.motion(Spring::new(0.26, 0.0));
                    })
                    .child(icon(&ic::FILE_DOCUMENT, 17.0).color(o.faint).group_color(o.muted))
                    .child(
                        text(name)
                            .font(f_label())
                            .color(o.faint)
                            .group_color(o.muted)
                            .grow(1.0)
                            .truncate(),
                    ),
            );
        }
        inner = inner.child(
            col()
                .key("sidebar-runs")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec { stick_bottom: false })
                .child(runs_col),
        );
    } else {
        inner = inner.child(col().w_full().grow(1.0).min_h(0.0));
    }

    el().key("sidebar")
        .h_full()
        .min_h(0.0)
        .w(0.0)
        .min_w(0.0)
        .shrink_by(0.0)
        .live_width(s.sidebar_w.smooth(Spring::new(0.28, 0.0)).rest_within(0.25))
        .fill(o.root)
        .clip_rounded(0.0)
        .child(inner)
}

// ---------------------------------------------------------------------------
// Pages
// ---------------------------------------------------------------------------

fn task_chip(idx: usize, name: &str, o: Pal) -> El {
    row()
        .key(format!("task-file-{idx}"))
        .h(28.0)
        .px(9.0)
        .gap(6.0)
        .center_y()
        .radius(7.0)
        .fill(o.panel)
        .border(1.0, o.border_weak)
        .child(icon(&ic::FILE_DOCUMENT, 14.0).color(o.muted))
        .child(text(name.to_owned()).font(f_label()).color(o.fg_soft))
}

fn ui_tool_button(
    key: impl Into<String>,
    glyph: &'static Icon,
    label: impl Into<String>,
    o: Pal,
) -> El {
    let label = label.into();
    row()
        .key(key.into())
        .role("button")
        .label(label.clone())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .h(32.0)
        .px(8.0)
        .gap(7.0)
        .center_y()
        .radius(8.0)
        .fill(Color::TRANSPARENT)
        .hover_fill(o.text.alpha(0.06))
        .press_fill(o.text.alpha(0.10))
        .hover_group()
        .child(icon(glyph, 16.0).color(o.faint).group_color(o.muted))
        .child(
            text(label)
                .font(f_label())
                .color(o.muted)
                .group_color(o.text),
        )
        .child(icon(&ic::CHEVRON_DOWN, 13.0).color(o.faint))
}

fn page_task(s: &State, o: Pal) -> El {
    let mut composer = col()
        .key("task-composer")
        .w_full()
        .gap(0.0)
        .padding(16.0)
        .pb(10.0)
        .radius(18.0)
        .fill(o.surface)
        .border(1.0, o.border_weak)
        .shadow(18.0, 40.0, Color::BLACK.alpha(0.22));

    if !s.task_files.is_empty() {
        let mut chips = row().w_full().gap(6.0).flex_wrap().pb(8.0).px(2.0);
        for (idx, (path, name)) in s.task_files.iter().enumerate() {
            let path_remove = path.clone();
            let name_for_label = name.clone();
            chips = chips.child(
                task_chip(idx, name, o).child(
                    ui_icon_button(
                        format!("task-rm-{idx}"),
                        &ic::CLOSE_SMALL,
                        format!("移除 {name_for_label}"),
                        s.busy,
                        o.faint,
                        o,
                    )
                    .size(20.0, 20.0)
                    .on_press(move |s: &mut State| {
                        s.task_files.retain(|(p, _)| p != &path_remove);
                    }),
                ),
            );
        }
        composer = composer.child(chips);
    }

    let input = text_input(&s.task_question, f_input())
        .key("task-question")
        .label("分析需求")
        .placeholder(
            "输入需求，@ 引用当前目录文件，/ 调用命令…",
            o.faint,
        )
        .color(o.text)
        .w_full()
        .h(82.0)
        .px(6.0)
        .pt(6.0)
        .pb(10.0)
        .radius(0.0)
        .fill(Color::TRANSPARENT)
        .border(0.0, Color::TRANSPARENT)
        .focus_border(Color::TRANSPARENT)
        .on_edit(|s: &mut State| s.task_edit_changed())
        .on_key_preview(|s: &mut State, ev: &KeyEvent, tx: &mut Tx| {
            let Some((trigger, items)) = task_composer_suggestions(s) else {
                return false;
            };
            match &ev.key {
                Key::Down => {
                    s.task_popup_index = (s.task_popup_index + 1) % items.len();
                    tx.instant();
                    true
                }
                Key::Up => {
                    s.task_popup_index = if s.task_popup_index == 0 {
                        items.len() - 1
                    } else {
                        s.task_popup_index - 1
                    };
                    tx.instant();
                    true
                }
                Key::Enter | Key::Tab => {
                    let idx = s.task_popup_index.min(items.len() - 1);
                    let action = items[idx].action.clone();
                    s.apply_suggestion(action, trigger.start, trigger.end, tx);
                    true
                }
                Key::Escape => {
                    s.task_popup_dismissed = trigger.token.clone();
                    tx.instant();
                    true
                }
                _ => false,
            }
        })
        .on_submit(|s: &mut State, _| s.begin_agent());

    let suggestion_popup = task_composer_suggestions(s).map(|(trigger, items)| {
        let active = s.task_popup_index.min(items.len().saturating_sub(1));
        let is_files = matches!(trigger.kind, TaskTriggerKind::Files);
        let header_label = if is_files {
            format!("@ 当前目录文件 · {}", s.recent_dir.display())
        } else {
            "/ 可用命令".to_owned()
        };
        let mut list = col()
            .key("task-suggestions")
            .role("listbox")
            .label(if is_files { "当前目录文件" } else { "命令" })
            .w_full()
            .gap(2.0)
            .padding(6.0)
            .mb(8.0)
            .radius(10.0)
            .fill(o.panel)
            .border(1.0, o.border_weak)
            .shadow(12.0, 24.0, Color::BLACK.alpha(0.28))
            .child(
                row()
                    .w_full()
                    .h(22.0)
                    .px(6.0)
                    .center_y()
                    .child(
                        text(header_label)
                            .font(f_small())
                            .color(o.faint)
                            .truncate(),
                    ),
            );
        for (idx, item) in items.into_iter().enumerate() {
            let SuggestionItem {
                key,
                title,
                detail,
                is_command,
                action,
            } = item;
            let start = trigger.start;
            let end = trigger.end;
            list = list.child(
                row()
                    .key(key)
                    .role("button")
                    .label(format!("{title} {detail}"))
                    .focusable(true)
                    .press_on_return()
                    .cursor(Cursor::Pointer)
                    .w_full()
                    .h(36.0)
                    .px(8.0)
                    .gap(10.0)
                    .center_y()
                    .radius(7.0)
                    .fill(if idx == active {
                        o.layer2
                    } else {
                        Color::TRANSPARENT
                    })
                    .hover_fill(o.pick_hover)
                    .press_fill(o.layer2)
                    .on_press(move |s: &mut State, tx: &mut Tx| {
                        s.apply_suggestion(action.clone(), start, end, tx);
                    })
                    .child(
                        icon(
                            if is_command {
                                &ic::CODE
                            } else {
                                &ic::FILE_DOCUMENT
                            },
                            16.0,
                        )
                        .color(if is_command { o.accent } else { o.muted }),
                    )
                    .child(text(title).font(f_label()).color(o.text).truncate())
                    .child(text(detail).font(f_small()).color(o.faint).grow(1.0).truncate()),
            );
        }
        list
    });

    let llm = &s.settings["llm"];
    let model_label = if llm["mock"].as_bool().unwrap_or(false) {
        "本地 / Mock".to_owned()
    } else if llm["has_api_key"].as_bool().unwrap_or(false) {
        format!(
            "{} · {}",
            llm["model"].as_str().unwrap_or("API"),
            if llm["mode"].as_str() == Some("direct") {
                "直出"
            } else {
                "代码"
            }
        )
    } else {
        "未配置 API".to_owned()
    };

    let toolbar = row()
        .w_full()
        .min_h(36.0)
        .gap(4.0)
        .center_y()
        .child(
            ui_icon_button(
                "task-pick",
                &ic::PLUS,
                "上传文件",
                s.busy,
                o.faint,
                o,
            )
            .on_press(|s: &mut State| s.pick_task_file()),
        )
        .child(
            ui_tool_button(
                "task-pipeline",
                &ic::SHIELD,
                "先脱敏 · 再分析",
                o,
            )
            .on_press(|s: &mut State, tx: &mut Tx| {
                s.pipeline_modal = true;
                tx.instant();
            }),
        )
        .child(
            ui_tool_button("task-model", &ic::MODELS, model_label, o)
                .on_press(|s: &mut State, tx: &mut Tx| {
                    s.page = Page::Settings;
                    s.notice = Some(
                        "可在“设置 → LLM API 连接”中自定义 Base URL、模型与 API Key。"
                            .into(),
                    );
                    tx.color_motion(Spring::new(0.18, 0.0));
                    tx.motion(Spring::new(0.26, 0.0));
                }),
        )
        .child(spacer())
        .child(
            ui_button(
                "task-run",
                if s.busy { "分析中…" } else { "发送" },
                Some(&ic::ARROW_UP),
                true,
                s.busy,
                o,
            )
            .h(34.0)
            .px(15.0)
            .on_press(|s: &mut State| s.begin_agent()),
        );

    composer = composer.child(input);
    if let Some(popup) = suggestion_popup {
        composer = composer.child(popup);
    }
    composer = composer.child(toolbar);

    if s.task_result.is_none() {
        let mut root = col().w_full().max_w(800.0).items_center();

        root = root.child(wordmark_pin_el(s, o));

        let mut composer_area = col().w_full().max_w(760.0).child(composer);
        let mut ws_row = row()
            .w_full()
            .mt(16.0)
            .px(10.0)
            .gap(8.0)
            .center_y()
            .child(icon(&TARGET_ICON, 18.0).color(o.muted));
        let ws_text = match s.settings["workspace"]["root"].as_str() {
            Some(ws) => format!("本地工作区 · {ws}"),
            None => "本地工作区".to_owned(),
        };
        ws_row = ws_row
            .child(text(ws_text).font(f_label()).color(o.muted).grow(1.0).truncate())
            .child(icon(&ic::CHEVRON_DOWN, 14.0).color(o.faint));
        composer_area = composer_area.child(ws_row);
        root = root.child(composer_area);
        return root;
    }

    let mut root = col().w_full().max_w(780.0).gap(14.0);
    root = root.child(
        row()
            .w_full()
            .gap(12.0)
            .center_y()
            .child(file_badge(&ic::CIRCLE_CHECK_BOLD, o))
            .child(
                col()
                    .gap(2.0)
                    .grow(1.0)
                    .child(text("分析完成").font(f_heading()).color(o.text))
                    .child(
                        text("脱敏副本与分析报告已保存到本地工作区，结果已按 vault 还原。")
                            .font(f_body())
                            .color(o.muted),
                    ),
            ),
    );
    root = root.child(composer);

    let result = s.task_result.as_ref().unwrap();
    let masked = &result["masked"];
    let analysis = &result["analysis"];
    let mut out = ui_card(o)
        .padding(16.0)
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::SHIELD, 16.0).color(o.accent))
                .child(
                    text(format!("脱敏副本：{}", as_str(masked, "output_name")))
                        .font(f_title())
                        .color(o.text),
                ),
        )
        .child(
            text(as_str(masked, "saved_path"))
                .font(f_small())
                .color(o.faint),
        )
        .child(hairline("task-result-rule", o.border_weak))
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::FILE_DOCUMENT, 15.0).color(o.muted))
                .child(
                    text(format!("分析报告：{}", as_str(analysis, "report_name")))
                        .font(f_label())
                        .color(o.text),
                ),
        )
        .child(
            text(as_str(analysis, "report_path"))
                .font(f_small())
                .color(o.faint),
        );
    if let Some(narratives) = analysis["narratives"].as_object() {
        for (sheet, narrative) in narratives {
            out = out.child(
                col()
                    .w_full()
                    .gap(4.0)
                    .padding(12.0)
                    .radius(8.0)
                    .fill(o.input)
                    .child(text(sheet.clone()).font(f_small()).color(o.faint))
                    .child(
                        text(narrative.as_str().unwrap_or("").to_owned())
                            .font(f_body())
                            .color(o.fg_soft)
                            .w_full()
                            .wrap(),
                    ),
            );
        }
    }
    if let Some(preview) = analysis["result_preview"].as_object() {
        if let Some(columns) = preview.get("columns").and_then(Value::as_array) {
            let header = columns
                .iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join("  │  ");
            out = out.child(
                col()
                    .w_full()
                    .gap(4.0)
                    .padding(12.0)
                    .radius(8.0)
                    .fill(o.input)
                    .child(
                        text(format!(
                            "还原后的结果预览（前 {} 行）",
                            preview.get("rows").and_then(Value::as_array).map(|r| r.len()).unwrap_or(0)
                        ))
                        .font(f_small())
                        .color(o.faint),
                    )
                    .child(text(header).font(f_mono()).color(o.text).wrap()),
            );
            if let Some(rows) = preview.get("rows").and_then(Value::as_array) {
                for row_values in rows {
                    let line = row_values
                        .as_array()
                        .map(|cells| {
                            cells
                                .iter()
                                .map(|c| {
                                    c.as_str()
                                        .map(str::to_owned)
                                        .unwrap_or_else(|| c.to_string())
                                })
                                .collect::<Vec<_>>()
                                .join("  │  ")
                        })
                        .unwrap_or_default();
                    out = out.child(text(line).font(f_mono()).color(o.muted).wrap());
                }
            }
        }
    }
    root = root.child(out);
    root
}

fn pick_tile(
    key: impl Into<String>,
    title: impl Into<String>,
    subtitle: impl Into<String>,
    glyph: &'static Icon,
    o: Pal,
) -> El {
    let title = title.into();
    col().key(key.into())
        .role("button")
        .label(title.clone())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .grow(1.0)
        .min_w(0.0)
        .padding(20.0)
        .gap(7.0)
        .radius(13.0)
        .fill(o.surface)
        .border(1.0, o.border_weak)
        .hover_fill(o.pick_hover)
        .hover_border(o.accent.alpha(0.4))
        .press_fill(o.layer2)
        .child(
            row()
                .size(38.0, 38.0)
                .center()
                .radius(10.0)
                .fill(o.panel)
                .border(1.0, o.border_weak)
                .child(icon(glyph, 20.0).color(o.accent)),
        )
        .child(
            text(title)
                .font(TextStyle::new(14.5, 600.0).lh(21.0))
                .color(o.text),
        )
        .child(text(subtitle.into()).font(f_small()).color(o.faint))
}

fn mask_result_card(s: &State, o: Pal) -> Option<El> {
    let result = s.mask_result.as_ref()?;
    let mut card = ui_card(o)
        .padding(16.0)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::CIRCLE_CHECK_BOLD, 16.0).color(o.success))
                .child(text("脱敏完成").font(f_title()).color(o.text)),
        )
        .child(hairline("mask-result-rule", o.border_weak))
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::FILE_DOCUMENT, 14.0).color(o.muted))
                .child(
                    text(as_str(result, "output_name"))
                        .font(f_label())
                        .color(o.text),
                )
                .child(
                    text(as_str(result, "saved_path"))
                        .font(f_small())
                        .color(o.faint),
                ),
        );
    if let Some(summary) = result["summary"].as_object() {
        let parts: Vec<String> = summary
            .iter()
            .filter(|(_, v)| v.as_u64().unwrap_or(0) > 0)
            .map(|(k, v)| format!("{} {}", kind_label(k), v.as_u64().unwrap_or(0)))
            .collect();
        if !parts.is_empty() {
            card = card.child(text(parts.join("  ·  ")).font(f_small()).color(o.muted));
        }
    }
    if result.get("field_stats").is_some() {
        let total = as_u64(result, "total_replacements");
        let tokens = as_u64(result, "token_count");
        card = card.child(
            text(format!("替换 {total} 处 · 注册 Token {tokens} 个"))
                .font(f_small())
                .color(o.muted),
        );
    }
    Some(card)
}

fn page_mask(s: &State, o: Pal) -> El {
    let mut root = col().w_full().max_w(760.0).gap(14.0).pt(2.0);
    root = root
        .child(text("选择脱敏文件").font(f_heading()).color(o.text))
        .child(
            text("支持 Excel（.xlsx / .xls）、Word（.docx）与 PDF（.pdf，扫描版自动 OCR）。文件只在本机处理。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        )
        .child(
            row()
                .w_full()
                .gap(14.0)
                .child(
                    pick_tile(
                        "pick-excel",
                        "Excel 工作簿",
                        ".xlsx / .xls · 逐列策略脱敏",
                        &ic::FILE_TREE_ACTIVE,
                        o,
                    )
                    .on_press(|s: &mut State| s.pick_excel()),
                )
                .child(
                    pick_tile(
                        "pick-doc",
                        "Word / PDF 文档",
                        ".docx / .pdf · 字段级 Token 脱敏",
                        &ic::FILE_DOCUMENT,
                        o,
                    )
                    .on_press(|s: &mut State| s.pick_doc()),
                ),
        )
        .child(
            col()
                .w_full()
                .items_center()
                .child(text("也可以把文件拖到窗口中").font(f_small()).color(o.faint)),
        );

    if let Some(info) = &s.excel {
        let mut excel_card = ui_card(o)
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(10.0)
                    .child(file_badge(&ic::FILE_TREE_ACTIVE, o))
                    .child(
                        col()
                            .grow(1.0)
                            .min_w(0.0)
                            .gap(2.0)
                            .child(text(as_str(info, "filename")).font(f_title()).color(o.text))
                            .child(
                                text(format!("上传副本：{}", as_str(info, "upload_path")))
                                    .font(f_small())
                                    .color(o.faint),
                            ),
                    )
                    .child(
                        ui_button(
                            "excel-mask",
                            "开始脱敏",
                            Some(&ic::ARROW_RIGHT),
                            true,
                            s.busy,
                            o,
                        )
                        .on_press(|s: &mut State| s.begin_mask_excel()),
                    ),
            )
            .child(hairline("excel-rule", o.border_weak))
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(10.0)
                    .child(
                        text("输出文件名")
                            .font(f_label())
                            .color(o.muted)
                            .w(84.0),
                    )
                    .child(
                        ui_input(
                            &s.excel_output,
                            "excel-output",
                            "输出文件名",
                            "输出文件名",
                            o,
                            |s: &mut State| &mut s.excel_output,
                        )
                        .grow(1.0),
                    ),
            );
        if let Some(sheets) = info["sheets"].as_array() {
            for sheet in sheets {
                let sheet_name = as_str(sheet, "sheet");
                excel_card = excel_card.child(
                    row()
                        .w_full()
                        .px(2.0)
                        .pt(8.0)
                        .gap(8.0)
                        .center_y()
                        .child(
                            text(sheet_name.clone())
                                .font(f_label())
                                .color(o.text)
                                .grow(1.0),
                        )
                        .child(
                            text(format!(
                                "{} 行 × {} 列",
                                as_u64(sheet, "rows"),
                                as_u64(sheet, "cols")
                            ))
                            .font(f_small())
                            .color(o.faint),
                        ),
                );
                if let Some(columns) = sheet["columns"].as_array() {
                    for column in columns {
                        let name = as_str(column, "name");
                        let sample = as_str(column, "sample");
                        let family = as_str(column, "family");
                        let current = s.excel_states[&sheet_name][&name]["kind"]
                            .as_str()
                            .unwrap_or_else(|| column["kind"].as_str().unwrap_or("keep"))
                            .to_owned();
                        let sheet_key = sheet_name.clone();
                        let name_key = name.clone();
                        excel_card = excel_card.child(
                            row()
                                .w_full()
                                .h(36.0)
                                .px(8.0)
                                .gap(10.0)
                                .center_y()
                                .radius(7.0)
                                .fill(o.input)
                                .child(
                                    col()
                                        .grow(1.0)
                                        .min_w(0.0)
                                        .gap(1.0)
                                        .child(
                                            text(format!("{name}  ·  {family}"))
                                                .font(f_body())
                                                .color(o.text),
                                        )
                                        .child(
                                            text(if sample.is_empty() {
                                                "示例：—".to_string()
                                            } else {
                                                format!("示例：{sample}")
                                            })
                                            .font(f_small())
                                            .color(o.muted)
                                            .truncate(),
                                        ),
                                )
                                .child(
                                    ui_button(
                                        format!("policy-{sheet_name}-{name}"),
                                        kind_label(&current),
                                        None,
                                        false,
                                        s.busy,
                                        o,
                                    )
                                    .h(26.0)
                                    .on_press(move |s: &mut State| {
                                        s.cycle_policy(&sheet_key, &name_key);
                                    }),
                                ),
                        );
                    }
                }
            }
        }
        root = root.child(excel_card);
    }

    if let Some(info) = &s.doc {
        let file_kind = as_str(info, "file_kind");
        let doc_title = if file_kind == "word" { "Word 文档" } else { "PDF 文档" };
        let info_obj = &info["info"];
        let ocr = if info_obj["ocr_applied"].as_bool().unwrap_or(false)
            || info_obj["ocr_used"].as_bool().unwrap_or(false)
        {
            " · 已自动 OCR（PP-OCRv6）"
        } else {
            ""
        };
        let mut doc_card = ui_card(o)
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(10.0)
                    .child(file_badge(&ic::FILE_DOCUMENT, o))
                    .child(
                        col()
                            .grow(1.0)
                            .min_w(0.0)
                            .gap(2.0)
                            .child(text(as_str(info, "filename")).font(f_title()).color(o.text))
                            .child(
                                text(format!("{doc_title}{ocr} · 仅在本机处理"))
                                    .font(f_small())
                                    .color(o.muted),
                            ),
                    )
                    .child(
                        ui_button(
                            "doc-mask",
                            "生成脱敏文档",
                            Some(&ic::ARROW_RIGHT),
                            true,
                            s.busy,
                            o,
                        )
                        .on_press(|s: &mut State| s.begin_mask_doc()),
                    ),
            )
            .child(hairline("doc-rule-1", o.border_weak))
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(10.0)
                    .child(
                        text("输出文件名")
                            .font(f_label())
                            .color(o.muted)
                            .w(84.0),
                    )
                    .child(
                        ui_input(
                            &s.doc_output,
                            "doc-output",
                            "输出文件名",
                            "输出文件名",
                            o,
                            |s: &mut State| &mut s.doc_output,
                        )
                        .grow(1.0),
                    ),
            );
        if let Some(err) = info_obj["ocr_error"].as_str() {
            doc_card = doc_card.child(
                row()
                    .w_full()
                    .padding(10.0)
                    .radius(8.0)
                    .fill(o.danger.alpha(0.12))
                    .border(1.0, o.danger.alpha(0.4))
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::WARNING, 14.0).color(o.danger))
                    .child(text(err.to_owned()).font(f_label()).color(o.text).wrap()),
            );
        }
        let candidates: Vec<String> = info_obj["candidates"]
            .as_array()
            .map(|items| {
                items
                    .iter()
                    .filter_map(|item| {
                        item.as_str().map(str::to_owned).or_else(|| {
                            item.get("value").and_then(Value::as_str).map(str::to_owned)
                        })
                    })
                    .take(12)
                    .collect()
            })
            .unwrap_or_default();
        if !candidates.is_empty() {
            let mut chips = row().w_full().gap(6.0).center_y();
            for (idx, value) in candidates.into_iter().enumerate() {
                let val = value.clone();
                chips = chips.child(
                    ui_button(format!("candidate-{idx}"), value, Some(&ic::PLUS), false, s.busy, o)
                        .h(26.0)
                        .on_press(move |s: &mut State| s.add_doc_field(val.clone())),
                );
            }
            doc_card = doc_card
                .child(text("识别到的候选字段").font(f_label()).color(o.muted))
                .child(chips);
        }
        let mut field_rows = col().w_full().gap(6.0);
        for idx in 0..s.doc_fields.len() {
            let kind = s.doc_fields[idx].kind.clone();
            let field = ui_input(
                &s.doc_fields[idx].value,
                format!("doc-field-{idx}"),
                format!("脱敏字段 {idx}"),
                "要脱敏的字段内容",
                o,
                move |s: &mut State| &mut s.doc_fields[idx].value,
            )
            .grow(1.0);
            field_rows = field_rows.child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .child(field)
                    .child(
                        ui_button(
                            format!("doc-kind-{idx}"),
                            if kind == "mask" { "打码 ▇" } else { "Token" },
                            None,
                            false,
                            s.busy,
                            o,
                        )
                        .on_press(move |s: &mut State| {
                            if let Some(field) = s.doc_fields.get_mut(idx) {
                                field.kind = if field.kind == "mask" {
                                    "token".into()
                                } else {
                                    "mask".into()
                                };
                            }
                        }),
                    )
                    .child(
                        ui_icon_button(
                            format!("doc-remove-{idx}"),
                            &ic::TRASH,
                            format!("移除字段 {idx}"),
                            s.busy,
                            o.muted,
                            o,
                        )
                        .on_press(move |s: &mut State| {
                            if idx < s.doc_fields.len() {
                                s.doc_fields.remove(idx);
                            }
                        }),
                    ),
            );
        }
        let add_row = row()
            .w_full()
            .center_y()
            .gap(8.0)
            .child(
                ui_input(
                    &s.doc_new,
                    "doc-new-field",
                    "新增字段内容",
                    "例如：公司名 / 手机号",
                    o,
                    |s: &mut State| &mut s.doc_new,
                )
                .grow(1.0)
                .on_submit(|s: &mut State, _| {
                    let value = s.doc_new.text.clone();
                    s.add_doc_field(value);
                    s.doc_new.replace_text("");
                }),
            )
            .child(
                ui_button("doc-add", "添加字段", Some(&ic::PLUS), false, s.busy, o)
                    .on_press(|s: &mut State| {
                        let value = s.doc_new.text.clone();
                        s.add_doc_field(value);
                        s.doc_new.replace_text("");
                    }),
            );
        doc_card = doc_card
            .child(text("脱敏字段").font(f_label()).color(o.muted))
            .child(field_rows)
            .child(add_row);
        root = root.child(doc_card);
    }

    if let Some(result) = mask_result_card(s, o) {
        root = root.child(result);
    }
    root
}

fn page_restore(s: &State, o: Pal) -> El {
    let mut root = col().w_full().max_w(760.0).gap(14.0).pt(2.0);
    root = root
        .child(text("还原").font(f_heading()).color(o.text))
        .child(
            text("从本机加密 vault 一键还原脱敏副本或处理后的表格；Token、数值与日期自动匹配。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        );
    if let Some(result) = &s.restore_result {
        let mut card = ui_card(o)
            .padding(16.0)
            .child(
                row()
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::CIRCLE_CHECK_BOLD, 16.0).color(o.success))
                    .child(text("还原完成").font(f_title()).color(o.text)),
            )
            .child(hairline("restore-result-rule", o.border_weak))
            .child(
                row()
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::FILE_DOCUMENT, 14.0).color(o.muted))
                    .child(
                        text(format!(
                            "{} · {}",
                            as_str(result, "output_name"),
                            as_str(result, "saved_path")
                        ))
                        .font(f_label())
                        .color(o.text)
                        .wrap(),
                    ),
            )
            .child(
                text(format!(
                    "替换 Token {} 处 · 未匹配 {} 处 · 还原数值 {} / 日期 {}",
                    as_u64(result, "replaced_tokens"),
                    as_u64(result, "unresolved_tokens"),
                    as_u64(result, "restored_numbers"),
                    as_u64(result, "restored_dates"),
                ))
                .font(f_small())
                .color(o.muted),
            );
        if let Some(preview) = result.get("preview").and_then(Value::as_object) {
            let mut blocks: Vec<(&str, &Value)> = Vec::new();
            if let Some(sheets) = preview.get("sheets").and_then(Value::as_array) {
                for sheet in sheets {
                    blocks.push((
                        sheet.get("sheet").and_then(Value::as_str).unwrap_or("Sheet"),
                        sheet,
                    ));
                }
            } else {
                blocks.push(("还原结果", result.get("preview").unwrap_or(&Value::Null)));
            }
            for (sheet_name, sheet) in blocks {
                let Some(obj) = sheet.as_object() else { continue };
                let Some(columns) = obj.get("columns").and_then(Value::as_array) else {
                    continue;
                };
                let header = columns
                    .iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join("  │  ");
                let mut table = col()
                    .w_full()
                    .gap(4.0)
                    .padding(10.0)
                    .radius(8.0)
                    .fill(o.input)
                    .border(1.0, o.border_weak)
                    .child(text(sheet_name.to_owned()).font(f_small()).color(o.faint))
                    .child(text(header).font(f_mono()).color(o.text).wrap());
                if let Some(rows) = obj.get("rows").and_then(Value::as_array) {
                    for row_values in rows {
                        let line = row_values
                            .as_array()
                            .map(|cells| {
                                cells
                                    .iter()
                                    .map(|c| {
                                        c.as_str()
                                            .map(str::to_owned)
                                            .unwrap_or_else(|| c.to_string())
                                    })
                                    .collect::<Vec<_>>()
                                    .join("  │  ")
                            })
                            .unwrap_or_default();
                        table = table.child(text(line).font(f_mono()).color(o.muted).wrap());
                    }
                }
                card = card.child(table);
            }
        }
        root = root.child(card);
    }

    let mut list = ui_card(o).padding(8.0);
    list = list.child(
        row()
            .w_full()
            .h(36.0)
            .px(8.0)
            .gap(8.0)
            .center_y()
            .child(icon(&ic::ARROW_UNDO_DOWN, 16.0).color(o.muted))
            .child(text("本机还原记录").font(f_title()).color(o.text).grow(1.0))
            .child(
                ui_icon_button("restore-refresh", &ic::REFRESH, "刷新还原记录", s.busy, o.muted, o)
                    .on_press(|s: &mut State| s.refresh_all()),
            ),
    );
    if s.runs.is_empty() {
        list = list.child(
            col()
                .w_full()
                .padding(18.0)
                .gap(4.0)
                .child(text("还没有脱敏记录").font(f_label()).color(o.text))
                .child(
                    text("请先在“脱敏”页完成一次生成；加密 vault 会保存在本机。")
                        .font(f_small())
                        .color(o.muted),
                ),
        );
    } else {
        for run in s.runs.iter().take(80) {
            let run_id = as_str(run, "id");
            let source = as_str(run, "source_filename");
            let masked = as_str(run, "masked_filename");
            let created = parsed_date(&as_str(run, "created_at"));
            let restorable = as_u64(run, "restorable_count");
            let id_click = run_id.clone();
            list = list.child(
                row()
                    .key(format!("restore-row-{run_id}"))
                    .w_full()
                    .h(42.0)
                    .px(8.0)
                    .gap(10.0)
                    .center_y()
                    .radius(7.0)
                    .fill(Color::TRANSPARENT)
                    .hover_fill(o.pick_hover)
                    .child(
                        row()
                            .size(32.0, 32.0)
                            .center()
                            .radius(8.0)
                            .fill(o.panel)
                            .border(1.0, o.border_weak)
                            .child(icon(&ic::FILE_DOCUMENT, 16.0).color(o.muted)),
                    )
                    .child(
                        col()
                            .grow(1.0)
                            .min_w(0.0)
                            .gap(1.0)
                            .child(text(masked).font(f_body()).color(o.text).truncate())
                            .child(
                                text(format!("{source} · {created} · 可还原 {restorable} 项"))
                                    .font(f_small())
                                    .color(o.muted)
                                    .truncate(),
                            ),
                    )
                    .child(
                        ui_button(
                            format!("restore-{run_id}"),
                            "还原",
                            Some(&ic::ARROW_UNDO_DOWN),
                            false,
                            s.busy,
                            o,
                        )
                        .h(28.0)
                        .on_press(move |s: &mut State| {
                            s.begin_restore(id_click.clone());
                        }),
                    ),
            );
        }
    }
    root = root.child(list);
    root
}

fn page_files(s: &State, o: Pal) -> El {
    let mut root = col().w_full().max_w(820.0).gap(14.0).pt(2.0);
    root = root
        .child(text("下载").font(f_heading()).color(o.text))
        .child(
            text("查看已生成与下载的脱敏文件、还原文件、上传文件、分析报告与日志。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        );
    let mut panel = ui_card(o).padding(8.0);
    panel = panel.child(
        row()
            .w_full()
            .h(38.0)
            .px(8.0)
            .gap(8.0)
            .center_y()
            .child(icon(&ic::FOLDER, 16.0).color(o.muted))
            .child(text("工作区文件与下载").font(f_title()).color(o.text).grow(1.0))
            .child(
                ui_icon_button("files-refresh", &ic::REFRESH, "刷新文件列表", s.busy, o.muted, o)
                    .on_press(|s: &mut State| s.refresh_all()),
            ),
    );
    if let Some(ws) = s.settings["workspace"]["root"].as_str() {
        panel = panel.child(
            row()
                .w_full()
                .px(8.0)
                .pb(4.0)
                .gap(6.0)
                .center_y()
                .child(icon(&ic::FOLDER, 13.0).color(o.faint))
                .child(text(ws.to_owned()).font(f_small()).color(o.faint)),
        );
    }
    panel = panel.child(hairline("files-rule", o.border_weak));
    if s.files.is_empty() {
        panel = panel.child(
            col()
                .w_full()
                .padding(18.0)
                .gap(4.0)
                .child(text("工作区暂无文件").font(f_label()).color(o.text))
                .child(
                    text("脱敏副本、还原文件、报告与上传文件都会出现在这里。")
                        .font(f_small())
                        .color(o.muted),
                ),
        );
    } else {
        for item in s.files.iter().take(160) {
            let name = as_str(item, "name");
            let kind = as_str(item, "kind_label");
            let path = as_str(item, "path");
            let size = as_u64(item, "size");
            let modified = parsed_date(&as_str(item, "modified_at"));
            panel = panel.child(
                row()
                    .w_full()
                    .h(44.0)
                    .px(8.0)
                    .gap(10.0)
                    .center_y()
                    .child(icon(&ic::FILE_DOCUMENT, 16.0).color(o.muted))
                    .child(
                        col()
                            .grow(1.0)
                            .min_w(0.0)
                            .gap(1.0)
                            .child(text(name).font(f_body()).color(o.text).truncate())
                            .child(
                                text(format!("{path} · {kind} · {size} B · {modified}"))
                                    .font(f_small())
                                    .color(o.muted)
                                    .truncate(),
                            ),
                    ),
            );
        }
    }
    root = root.child(panel);
    root
}

fn audit_card(s: &State, o: Pal) -> El {
    let mut panel = col()
        .key("audit-card")
        .w_full()
        .gap(0.0)
        .radius(12.0)
        .fill(o.surface)
        .border(1.0, o.border_weak)
        .child(
            row()
                .w_full()
                .h(42.0)
                .px(14.0)
                .gap(8.0)
                .center_y()
                .child(icon(&ic::CHECKLIST, 16.0).color(o.muted))
                .child(text("审计日志").font(f_title()).color(o.text).grow(1.0))
                .child(
                    text(format!("{} 条", s.audits.len()))
                        .font(f_small())
                        .color(o.faint),
                )
                .child(
                    ui_icon_button(
                        "audit-refresh",
                        &ic::REFRESH,
                        "刷新审计日志",
                        s.busy,
                        o.muted,
                        o,
                    )
                    .on_press(|s: &mut State| s.refresh_all()),
                ),
        )
        .child(
            row()
                .w_full()
                .px(14.0)
                .pb(10.0)
                .child(
                    text("仅记录操作元数据，不包含原始单元格值；审计菜单已并入设置。")
                        .font(f_small())
                        .color(o.faint)
                        .wrap(),
                ),
        )
        .child(hairline("audit-rule", o.border_weak));
    if s.audits.is_empty() {
        panel = panel.child(
            col()
                .w_full()
                .padding(18.0)
                .child(text("暂无审计记录").font(f_label()).color(o.muted)),
        );
    } else {
        let mut list = col().w_full().gap(0.0);
        for (idx, event) in s.audits.iter().take(120).enumerate() {
            let action = event
                .get("event")
                .and_then(Value::as_str)
                .or_else(|| event.get("action").and_then(Value::as_str))
                .unwrap_or("unknown");
            let raw_time = event
                .get("timestamp")
                .and_then(Value::as_str)
                .or_else(|| event.get("created_at").and_then(Value::as_str))
                .unwrap_or("");
            let time = parsed_date(raw_time);
            let target = event
                .get("source_filename")
                .and_then(Value::as_str)
                .or_else(|| event.get("input_filename").and_then(Value::as_str))
                .or_else(|| event.get("run_id").and_then(Value::as_str))
                .unwrap_or("");
            let user = event.get("user").and_then(Value::as_str).unwrap_or("");
            if idx > 0 {
                list = list.child(hairline(format!("audit-sep-{idx}"), o.border_weak));
            }
            list = list.child(
                row()
                    .w_full()
                    .h(36.0)
                    .px(14.0)
                    .gap(10.0)
                    .center_y()
                    .child(icon(&ic::OUTLINE_ARROW_UP_RIGHT, 14.0).color(o.muted))
                    .child(text(action.to_owned()).font(f_body()).color(o.text))
                    .child(
                        text(target.to_owned())
                            .font(f_small())
                            .color(o.muted)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(text(user.to_owned()).font(f_small()).color(o.faint))
                    .child(text(time).font(f_small()).color(o.faint)),
            );
        }
        panel = panel.child(list);
    }
    panel
}

fn page_settings(s: &State, o: Pal) -> El {
    let mut root = col().w_full().max_w(760.0).gap(14.0).pt(2.0);
    root = root
        .child(text("设置").font(f_heading()).color(o.text))
        .child(
            text("管理本地工作区、模型 API 连接与审计日志。配置文件：~/.config/mgiaudit-desktop/settings.json。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        );

    // 本地工作区（可通过文件夹选择器修改）
    let workspace_card = ui_card(o)
        .padding(16.0)
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::FOLDER, 16.0).color(o.accent))
                .child(text("本地工作区").font(f_title()).color(o.text)),
        )
        .child(
            text("上传、下载、脱敏副本、还原文件、vault、报告与审计日志统一保存在该目录。Windows 目录优先（默认 Downloads / Desktop / Documents）。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    ui_input(
                        &s.workspace,
                        "workspace-input",
                        "工作区目录",
                        "工作区目录，支持 C:\\Users\\... 路径",
                        o,
                        |s: &mut State| &mut s.workspace,
                    )
                    .grow(1.0),
                )
                .child(
                    ui_button(
                        "workspace-browse",
                        "浏览…",
                        Some(&ic::FOLDER),
                        false,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State| s.open_workspace_picker()),
                )
                .child(
                    ui_button("workspace-save", "保存并切换", None, true, s.busy, o)
                        .on_press(|s: &mut State| s.save_workspace()),
                ),
        );
    root = root.child(workspace_card);

    // LLM API 连接（可自定义 Base URL / 模型 / Key）
    let llm = &s.settings["llm"];
    let has_key = llm["has_api_key"].as_bool().unwrap_or(false);
    let current_model = llm["model"].as_str().unwrap_or("未配置");
    let current_base = llm["base_url"].as_str().unwrap_or("未配置");
    let mut api_card = ui_card(o)
        .padding(16.0)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::LOCK, 16.0).color(o.accent))
                .child(text("LLM API 连接").font(f_title()).color(o.text).grow(1.0))
                .child(
                    text(format!(
                        "当前：{current_model} · {}",
                        if has_key { "Key 已配置" } else { "未配置 Key" }
                    ))
                    .font(f_small())
                    .color(o.faint),
                ),
        )
        .child(
            text("支持任意 OpenAI 兼容接口：自定义 Base URL、模型与 API Key；API Key 仅保存在本机（0600）。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        )
        .child(
            text(format!("当前地址：{current_base}"))
                .font(f_small())
                .color(o.faint)
                .wrap(),
        )
        .child(
            col()
                .w_full()
                .gap(6.0)
                .child(text("快捷预设").font(f_small()).color(o.faint))
                .child({
                    let mut presets = row().w_full().gap(6.0).flex_wrap();
                    for (label, url, model) in [
                        ("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
                        ("OpenCode", "https://opencode.ai/zen/v1", "kimi-k2"),
                        ("GLM（智谱）", "https://open.bigmodel.cn/api/paas/v4", "glm-4.6"),
                        ("Kimi（Moonshot）", "https://api.moonshot.cn/v1", "kimi-latest"),
                        (
                            "Qwen（通义千问）",
                            "https://dashscope.aliyuncs.com/compatible-mode/v1",
                            "qwen-plus",
                        ),
                    ] {
                        presets = presets.child(
                            ui_button(
                                format!("api-preset-{label}"),
                                label,
                                None,
                                false,
                                s.busy,
                                o,
                            )
                            .h(28.0)
                            .px(10.0)
                            .on_press(move |s: &mut State| s.apply_api_preset(label, url, model)),
                        );
                    }
                    presets
                }),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(text("Base URL").font(f_label()).color(o.muted).w(82.0))
                .child(
                    ui_input(
                        &s.api_base_url,
                        "api-base-url",
                        "API Base URL",
                        "https://api.example.com/v1",
                        o,
                        |s: &mut State| &mut s.api_base_url,
                    )
                    .grow(1.0),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(text("模型").font(f_label()).color(o.muted).w(82.0))
                .child(
                    ui_input(
                        &s.api_model,
                        "api-model",
                        "模型名称",
                        "例如 deepseek-chat",
                        o,
                        |s: &mut State| &mut s.api_model,
                    )
                    .grow(1.0),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(10.0)
                .child(text("API Key").font(f_label()).color(o.muted).w(82.0))
                .child(
                    ui_input(
                        &s.api_key,
                        "api-key",
                        "API Key",
                        if has_key {
                            "已配置（留空保持不变）"
                        } else {
                            "输入 API Key"
                        },
                        o,
                        |s: &mut State| &mut s.api_key,
                    )
                    .grow(1.0),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(text("温度").font(f_label()).color(o.muted))
                .child(
                    ui_input(
                        &s.api_temperature,
                        "api-temperature",
                        "温度",
                        "0.2",
                        o,
                        |s: &mut State| &mut s.api_temperature,
                    )
                    .w(76.0),
                )
                .child(text("超时(s)").font(f_label()).color(o.muted))
                .child(
                    ui_input(
                        &s.api_timeout,
                        "api-timeout",
                        "超时",
                        "120",
                        o,
                        |s: &mut State| &mut s.api_timeout,
                    )
                    .w(76.0),
                )
                .child(
                    ui_button(
                        "api-mode",
                        if s.api_mode == "direct" {
                            "模式：direct · 直出"
                        } else {
                            "模式：code · 本地执行"
                        },
                        None,
                        false,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State| {
                        s.api_mode = if s.api_mode == "direct" {
                            "code".to_owned()
                        } else {
                            "direct".to_owned()
                        };
                    }),
                )
                .child(
                    ui_button(
                        "api-mock",
                        if s.api_mock {
                            "离线 Mock：开"
                        } else {
                            "离线 Mock：关"
                        },
                        None,
                        s.api_mock,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State| s.api_mock = !s.api_mock),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text("设置仅在点击保存后生效；Mock 开启时不调用外部 API。")
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0),
                )
                .child(
                    ui_button(
                        "api-clear-key",
                        "清除 Key",
                        None,
                        false,
                        s.busy || !has_key,
                        o,
                    )
                    .on_press(|s: &mut State| s.clear_api_key()),
                )
                .child(
                    ui_button(
                        "api-save",
                        "保存 API 设置",
                        Some(&ic::CHECK),
                        true,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State| s.save_api_settings()),
                ),
        );
    api_card = api_card.child(
        text("OpenAI 兼容示例：DeepSeek https://api.deepseek.com/v1；本地服务 http://127.0.0.1:11434/v1。")
            .font(f_small())
            .color(o.faint)
            .wrap(),
    );
    root = root.child(api_card);

    // 审计菜单并入设置
    root = root.child(
        text("审计日志").font(TextStyle::new(16.0, 600.0).lh(22.0)).color(o.text),
    );
    root = root.child(audit_card(s, o));
    root
}

// ---------------------------------------------------------------------------
// In-app file picker (works without XDG desktop portal)
// ---------------------------------------------------------------------------

fn picker_modal(s: &State, o: Pal) -> Option<El> {
    let picker = s.picker.as_ref()?;
    let purpose = picker.purpose;
    let cwd = picker.cwd.clone();
    let entries = picker.entries.clone();
    let error = picker.error.clone();

    let path_row = row()
        .w_full()
        .gap(6.0)
        .center_y()
        .child(
            ui_icon_button("picker-up", &ic::CHEVRON_LEFT, "上一级目录", false, o.muted, o)
                .on_press(|s: &mut State| s.picker_up()),
        )
        .child(
            text_input(&picker.path_edit, f_mono())
                .key("picker-path")
                .label("目录路径")
                .placeholder("输入目录路径后回车", o.faint)
                .color(o.text)
                .grow(1.0)
                .h(34.0)
                .px(10.0)
                .radius(8.0)
                .fill(o.input)
                .border(1.0, o.border_weak)
                .focus_border(o.accent)
                .on_edit(|s: &mut State| &mut s.picker.as_mut().unwrap().path_edit)
                .on_submit(|s: &mut State, tx: &mut Tx| {
                    let raw = s
                        .picker
                        .as_ref()
                        .map(|p| p.path_edit.text.clone())
                        .unwrap_or_default();
                    s.set_picker_dir(PathBuf::from(raw.trim()));
                    tx.instant();
                }),
        )
        .child(
            ui_button("picker-go", "转到", None, false, false, o).on_press(|s: &mut State| {
                let raw = s
                    .picker
                    .as_ref()
                    .map(|p| p.path_edit.text.clone())
                    .unwrap_or_default();
                s.set_picker_dir(PathBuf::from(raw.trim()));
            }),
        );

    let workspace_uploads = cwd.parent().map(Path::to_path_buf).and_then(|parent| {
        let candidate = parent.join("uploads");
        candidate.is_dir().then_some(candidate)
    });
    let workspace_root = s.settings["workspace"]["root"]
        .as_str()
        .map(PathBuf::from)
        .unwrap_or_else(|| home_dir().join("mgiaudit-workspace"));
    let mut shortcuts = row().w_full().gap(6.0).flex_wrap();
    let mut shortcut_items: Vec<(String, PathBuf)> = Vec::new();
    // Windows 目录优先
    for (label, path) in windows_special_dirs() {
        if !shortcut_items.iter().any(|(_, p)| p == &path) {
            let shown = if label.starts_with("Windows") {
                label.to_owned()
            } else {
                format!("Win {label}")
            };
            shortcut_items.push((shown, path));
        }
    }
    if purpose != PickerPurpose::Folder {
        shortcut_items.push(("工作区".to_owned(), workspace_root));
    }
    shortcut_items.push(("Linux 主目录".to_owned(), home_dir()));
    shortcut_items.push(("根目录".to_owned(), PathBuf::from("/")));
    for (idx, (label, path)) in shortcut_items.into_iter().enumerate() {
        if !path.is_dir() {
            continue;
        }
        shortcuts = shortcuts.child(
            ui_button(
                format!("picker-shortcut-{idx}"),
                label,
                None,
                false,
                false,
                o,
            )
            .h(26.0)
            .on_press(move |s: &mut State| s.set_picker_dir(path.clone())),
        );
    }
    if purpose != PickerPurpose::Folder
        && let Some(uploads) = workspace_uploads
    {
        shortcuts = shortcuts.child(
            ui_button("picker-shortcut-uploads", "上传缓存", None, false, false, o)
                .h(26.0)
                .on_press(move |s: &mut State| s.set_picker_dir(uploads.clone())),
        );
    }

    let mut list = col().w_full().grow(1.0).min_h(0.0).gap(2.0);
    if entries.is_empty() {
        list = list.child(
            col()
                .w_full()
                .padding(24.0)
                .center()
                .child(
                    text(if purpose == PickerPurpose::Folder {
                        "此目录没有子文件夹"
                    } else {
                        "此目录没有匹配的文件"
                    })
                    .font(f_label())
                    .color(o.muted),
                ),
        );
    } else {
        for (idx, entry) in entries.into_iter().enumerate() {
            let path = entry.path.clone();
            let is_dir = entry.is_dir;
            let name = entry.name.clone();
            let glyph = if entry.is_dir {
                &ic::FOLDER
            } else {
                &ic::FILE_DOCUMENT
            };
            let detail = if entry.is_dir {
                "目录".to_owned()
            } else if entry.size < 1024 {
                format!("{} B", entry.size)
            } else if entry.size < 1024 * 1024 {
                format!("{:.1} KB", entry.size as f64 / 1024.0)
            } else {
                format!("{:.1} MB", entry.size as f64 / (1024.0 * 1024.0))
            };
            list = list.child(
                row()
                    .key(format!("picker-entry-{idx}"))
                    .role("button")
                    .label(name.clone())
                    .focusable(true)
                    .press_on_return()
                    .cursor(Cursor::Pointer)
                    .w_full()
                    .h(32.0)
                    .px(8.0)
                    .gap(8.0)
                    .center_y()
                    .radius(6.0)
                    .fill(Color::TRANSPARENT)
                    .hover_fill(o.hover)
                    .press_fill(o.layer2)
                    .on_press(move |s: &mut State| {
                        if is_dir {
                            s.set_picker_dir(path.clone());
                        } else {
                            s.picker_choose(path.clone());
                        }
                    })
                    .child(icon(glyph, 15.0).color(if is_dir { o.accent } else { o.muted }))
                    .child(text(name).font(f_body()).color(o.text).grow(1.0).truncate())
                    .child(text(detail).font(f_small()).color(o.faint)),
            );
        }
    }
    let scroll = col()
        .key("picker-list-scroll")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec { stick_bottom: false })
        .child(list);

    let footer = row()
        .w_full()
        .gap(8.0)
        .center_y()
        .child(
            text(format!("当前目录：{}", cwd.display()))
                .font(f_small())
                .color(o.faint)
                .grow(1.0)
                .truncate(),
        )
        .child(if purpose == PickerPurpose::Folder {
            ui_button(
                "picker-choose-folder",
                "选择此文件夹",
                Some(&ic::CHECK),
                true,
                false,
                o,
            )
            .on_press(|s: &mut State, tx: &mut Tx| s.picker_choose_folder(tx))
        } else {
            el().size(0.0, 0.0)
        })
        .child(
            ui_button("picker-cancel", "取消", None, false, false, o)
                .on_press(|s: &mut State, tx: &mut Tx| {
                    s.picker = None;
                    tx.instant();
                }),
        );

    let mut dialog = col()
        .key("picker-dialog")
        .role("dialog")
        .label(purpose.title())
        .w(640.0)
        .h(480.0)
        .gap(10.0)
        .padding(14.0)
        .radius(12.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(16.0, 36.0, Color::BLACK.alpha(0.45))
        .modal_tx(true, State::close_picker_modal)
        .on_escape(State::close_picker_modal)
        .child(
            row()
                .w_full()
                .h(30.0)
                .gap(8.0)
                .center_y()
                .child(
                    icon(
                        if purpose == PickerPurpose::Folder {
                            &ic::FOLDER
                        } else {
                            page_icon(Page::Mask)
                        },
                        16.0,
                    )
                    .color(o.accent),
                )
                .child(text(purpose.title()).font(f_title()).color(o.text).grow(1.0))
                .child(
                    ui_icon_button("picker-close", &ic::CLOSE, "关闭文件选择", false, o.muted, o)
                        .on_press(|s: &mut State, tx: &mut Tx| {
                            s.picker = None;
                            tx.instant();
                        }),
                ),
        )
        .child(path_row)
        .child(shortcuts)
        .child(hairline("picker-rule", o.border_weak))
        .child(scroll);
    if let Some(err) = error {
        dialog = dialog.child(
            row()
                .w_full()
                .px(8.0)
                .py(6.0)
                .radius(6.0)
                .fill(o.danger.alpha(0.12))
                .border(1.0, o.danger.alpha(0.35))
                .child(text(err).font(f_small()).color(o.text)),
        );
    }
    dialog = dialog.child(footer);

    Some(
        el().key("picker-backdrop")
            .absolute(0.0, 0.0)
            .w_full()
            .h_full()
            .center()
            .fill(Color::BLACK.alpha(0.55))
            .child(dialog),
    )
}

// ---------------------------------------------------------------------------
// Pipeline / help modals
// ---------------------------------------------------------------------------

fn modal_backdrop(dialog: El) -> El {
    el().absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .center()
        .fill(Color::BLACK.alpha(0.55))
        .child(dialog)
}

fn pipeline_step(num: &'static str, title: &'static str, desc: &'static str, o: Pal) -> El {
    row()
        .w_full()
        .gap(11.0)
        .child(
            row()
                .size(26.0, 26.0)
                .center()
                .radius(13.0)
                .fill(o.accent.alpha(0.16))
                .child(text(num).font(f_small()).color(o.accent)),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(text(title).font(f_title()).color(o.text))
                .child(text(desc).font(f_small()).color(o.muted).wrap()),
        )
}

fn pipeline_modal(o: Pal) -> El {
    let dialog = col()
        .key("pipeline-dialog")
        .role("dialog")
        .label("处理流程：先脱敏，再分析")
        .w(570.0)
        .gap(14.0)
        .padding(20.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(20.0, 42.0, Color::BLACK.alpha(0.32))
        .modal_tx(true, State::close_pipeline_modal)
        .on_escape(State::close_pipeline_modal)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::SHIELD, 18.0).color(o.accent))
                .child(
                    text("处理流程 · 先脱敏 · 再分析")
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    ui_icon_button("pipeline-close", &ic::CLOSE, "关闭", false, o.faint, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_pipeline_modal(tx)),
                ),
        )
        .child(
            text("原始文件只在本机处理；模型只会看到脱敏后的数据，结果返回后在本机还原。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        )
        .child(pipeline_step(
            "1",
            "选择或引用文件",
            "点击 + 选择文件，或在输入框输入 @ 引用当前目录 / 工作区文件（支持 .xlsx / .xls / .csv）。",
            o,
        ))
        .child(pipeline_step(
            "2",
            "本机脱敏并写入 vault",
            "按当前策略逐列脱敏，生成脱敏副本与本机加密 vault。",
            o,
        ))
        .child(pipeline_step(
            "3",
            "仅发送脱敏数据分析",
            "模型只接收脱敏数据与你的分析需求，用于规划或直接分析。",
            o,
        ))
        .child(pipeline_step(
            "4",
            "本地还原结果并保存报告",
            "分析结果按 vault 在本机还原，脱敏副本与报告保存在工作区“下载”中。",
            o,
        ))
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(
                    ui_button("pipeline-mask", "去脱敏页", None, false, false, o)
                        .on_press(|s: &mut State, tx: &mut Tx| {
                            s.pipeline_modal = false;
                            s.page = Page::Mask;
                            tx.color_motion(Spring::new(0.18, 0.0));
                            tx.motion(Spring::new(0.25, 0.0));
                        }),
                )
                .child(spacer())
                .child(
                    ui_button("pipeline-ok", "知道了", None, true, false, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_pipeline_modal(tx)),
                ),
        );
    modal_backdrop(dialog)
}

fn help_modal(o: Pal) -> El {
    let mut commands = col().w_full().gap(2.0);
    for (cmd, desc) in TASK_COMMANDS {
        commands = commands.child(
            row()
                .w_full()
                .h(28.0)
                .px(6.0)
                .gap(10.0)
                .center_y()
                .child(text((*cmd).to_owned()).font(f_mono()).color(o.accent).w(86.0))
                .child(
                    text((*desc).to_owned())
                        .font(f_small())
                        .color(o.muted)
                        .grow(1.0)
                        .truncate(),
                ),
        );
    }
    let dialog = col()
        .key("help-dialog")
        .role("dialog")
        .label("帮助：@ 文件引用与 / 命令")
        .w(580.0)
        .gap(12.0)
        .padding(20.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(20.0, 42.0, Color::BLACK.alpha(0.32))
        .modal_tx(true, State::close_help_modal)
        .on_escape(State::close_help_modal)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::CODE, 18.0).color(o.accent))
                .child(text("帮助 · @ 文件与 / 命令").font(f_title()).color(o.text).grow(1.0))
                .child(
                    ui_icon_button("help-close", &ic::CLOSE, "关闭帮助", false, o.faint, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_help_modal(tx)),
                ),
        )
        .child(
            text("在输入框输入 @ 列出当前目录文件（Windows 下载 / 桌面 / 文档优先，其次工作区），输入 / 调用命令；↑↓ 选择，Enter 或 Tab 确认，Esc 关闭列表。")
                .font(f_body())
                .color(o.muted)
                .wrap(),
        )
        .child(commands)
        .child(
            row()
                .w_full()
                .center_y()
                .child(spacer())
                .child(
                    ui_button("help-ok", "知道了", None, true, false, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_help_modal(tx)),
                ),
        );
    modal_backdrop(dialog)
}

fn job_progress_card(s: &State, o: Pal) -> Option<El> {
    let job = s.active_job.as_ref()?;
    let paused = job.paused;
    let title = job.label.clone();
    let ring = el()
        .key("job-progress-ring")
        .size(46.0, 46.0)
        .radius(23.0)
        .border(3.0, if paused { o.faint.alpha(0.45) } else { o.accent.alpha(0.22) })
        .child(
            el()
                .absolute(19.0, 0.0)
                .size(8.0, 8.0)
                .radius(4.0)
                .fill(if paused { o.faint } else { o.accent }),
        )
        .origin(0.5, 0.5)
        .live_rotation(&s.spin_angle);
    let status_line = format!(
        "{} · 已用时 {}",
        if paused { "已暂停" } else { "处理中" },
        s.job_elapsed
    );
    Some(
        ui_card(o)
            .key("job-progress-card")
            .padding(14.0)
            .fill(o.surface)
            .border(1.0, if paused { o.border_weak } else { o.accent.alpha(0.35) })
            .child(
                row()
                    .w_full()
                    .gap(14.0)
                    .center_y()
                    .child(ring)
                    .child(
                        col()
                            .grow(1.0)
                            .min_w(0.0)
                            .gap(2.0)
                            .child(text(title).font(f_title()).color(o.text).truncate())
                            .child(
                                text(status_line)
                                    .font(f_small())
                                    .color(if paused { o.faint } else { o.muted }),
                            ),
                    )
                    .child(
                        ui_button(
                            "job-pause",
                            if paused { "继续" } else { "暂停" },
                            None,
                            false,
                            false,
                            o,
                        )
                        .h(32.0)
                        .px(13.0)
                        .on_press(|s: &mut State, tx: &mut Tx| s.toggle_pause_job(tx)),
                    )
                    .child(
                        ui_button("job-cancel", "取消", None, false, false, o)
                            .h(32.0)
                            .px(13.0)
                            .on_press(|s: &mut State, tx: &mut Tx| s.cancel_active_job(tx)),
                    ),
            ),
    )
}

// ---------------------------------------------------------------------------
// Root view
// ---------------------------------------------------------------------------

fn view(s: &State, cx: &mut Cx<State>) -> El {
    let o = pal();
    let [top, right, bottom, left] = cx.safe_area();
    let maximized = cx.is_maximized();
    let (page_title, _page_tag) = s.page.labels();

    let header = row()
        .key("main-header")
        .w_full()
        .h(48.0)
        .px(18.0)
        .gap(9.0)
        .center_y()
        .child(icon(&TARGET_ICON, 17.0).color(o.faint))
        .child(text("本地工作区").font(f_nav()).color(o.muted))
        .child(text("/").font(f_body()).color(o.faint.alpha(0.75)))
        .child(icon(page_icon(s.page), 15.0).color(o.muted))
        .child(
            text(page_title.to_owned())
                .font(TextStyle::new(14.0, 500.0).lh(20.0))
                .color(o.muted)
                .grow(1.0)
                .truncate(),
        )
        .child(
            text(if s.busy { s.busy_msg.clone() } else { String::new() })
                .font(f_small())
                .color(o.accent),
        )
        .child(
            ui_icon_button(
                "header-refresh",
                &ic::REFRESH,
                "刷新",
                s.busy,
                o.faint,
                o,
            )
            .on_press(|s: &mut State| s.refresh_all()),
        );

    let mut banners = col().w_full().max_w(760.0).gap(8.0);
    let mut has_banner = false;
    if let Some(err) = &s.error {
        has_banner = true;
        banners = banners.child(
            row()
                .w_full()
                .padding(10.0)
                .radius(8.0)
                .fill(o.danger.alpha(0.10))
                .border(1.0, o.danger.alpha(0.35))
                .gap(8.0)
                .center_y()
                .child(icon(&ic::WARNING, 15.0).color(o.danger))
                .child(text(err.clone()).font(f_body()).color(o.text).wrap()),
        );
    }
    if let Some(notice) = &s.notice {
        has_banner = true;
        banners = banners.child(
            row()
                .w_full()
                .padding(10.0)
                .radius(8.0)
                .fill(o.input)
                .border(1.0, o.border_weak)
                .gap(8.0)
                .center_y()
                .child(icon(&ic::CHECK, 15.0).color(o.accent))
                .child(text(notice.clone()).font(f_body()).color(o.muted).wrap()),
        );
    }

    let page = match s.page {
        Page::Task => page_task(s, o),
        Page::Mask => page_mask(s, o),
        Page::Restore => page_restore(s, o),
        Page::Files => page_files(s, o),
        Page::Settings => page_settings(s, o),
    };

    let page_wrapped = col()
        .key(format!("page-{:?}", s.page))
        .w_full()
        .items_center()
        .transition(Transition::asymmetric(
            Transition::offset(0.0, 8.0).combined(Transition::opacity()),
            Transition::opacity(),
        ))
        .transition_motion(
            Curve::tween(0.20, Easing::EASE_OUT),
            Curve::tween(0.08, Easing::EASE_IN),
        )
        .child(page);

    let landing = s.page == Page::Task && s.task_result.is_none();
    let content = if landing {
        col()
            .key("content-landing")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .items_center()
            .justify_center()
            .pb(28.0)
            .child(page_wrapped)
    } else {
        col()
            .key("content-scroll")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .scroll(ScrollSpec { stick_bottom: false })
            .items_center()
            .padding(22.0)
            .gap(12.0)
            .child(page_wrapped)
    };

    let mut main_panel = col()
        .key("main-panel")
        .grow(1.0)
        .min_w(0.0)
        .h_full()
        .min_h(0.0)
        .mt(12.0)
        .corners([14.0, 0.0, 0.0, 0.0])
        .clip_corners([14.0, 0.0, 0.0, 0.0])
        .fill(o.panel)
        .child(header);
    if has_banner {
        main_panel = main_panel.child(
            col()
                .w_full()
                .px(22.0)
                .pb(6.0)
                .items_center()
                .child(banners),
        );
    }
    if let Some(card) = job_progress_card(s, o) {
        main_panel = main_panel.child(
            col()
                .w_full()
                .px(22.0)
                .pt(if has_banner { 6.0 } else { 10.0 })
                .items_center()
                .child(col().w_full().max_w(760.0).child(card)),
        );
    }
    main_panel = main_panel.child(content);

    let body = row()
        .key("body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .child(sidebar(s, o))
        .child(main_panel);

    let mut root = col()
        .key("root")
        .w_full()
        .h_full()
        .pt(top)
        .pr(right)
        .pb(bottom)
        .pl(left)
        .fill(o.root)
        .child(titlebar(o, maximized))
        .child(body);
    if s.pipeline_modal {
        root = root.child(pipeline_modal(o));
    }
    if s.help_modal {
        root = root.child(help_modal(o));
    }
    if let Some(modal) = picker_modal(s, o) {
        root = root.child(modal);
    }
    root
}

fn poll_spinner(s: &mut State, t: f64, tx: &mut Tx) -> bool {
    let mut dirty = false;
    let mut keep_going = false;

    if let Some(job) = s.active_job.as_ref()
        && !job.paused
    {
        let tick = (t * 30.0).round() as u64;
        if tick != s.spin_tick {
            s.spin_tick = tick;
            let angle =
                ((t * std::f64::consts::TAU * 0.55) as f32) % std::f32::consts::TAU;
            s.spin_angle.set(angle);
            s.job_elapsed = format!("{:.1} 秒", job.started.elapsed().as_secs_f32());
            dirty = true;
        }
        keep_going = true;
    }

    if s.wordmark_anim_active {
        if s.wordmark_anim_start.is_none() {
            s.wordmark_anim_start = Some(t);
            s.wordmark_anim_tick = -1;
        }
        let start = s.wordmark_anim_start.unwrap_or(t);
        let elapsed = (t - start).max(0.0) as f32;
        if elapsed >= WORDMARK_ANIM_DUR {
            s.wordmark_anim_active = false;
            s.wordmark_anim_start = None;
            s.wordmark_anim_t = 0.0;
            s.wordmark_anim_tick = -1;
            dirty = true;
        } else {
            let tick = (t * 60.0).round() as i64;
            if tick != s.wordmark_anim_tick {
                s.wordmark_anim_tick = tick;
                s.wordmark_anim_t = elapsed;
                dirty = true;
            }
            keep_going = true;
        }
    }

    if keep_going {
        tx.wake_after(Duration::from_millis(16));
    }
    if dirty {
        tx.instant();
    }
    dirty
}

fn on_key(_s: &mut State, event: &KeyEvent, tx: &mut Tx) -> bool {
    match event.key {
        Key::Function(11) => {
            tx.toggle_full_screen();
            true
        }
        _ => false,
    }
}

fn main() {
    let base_url = match ensure_backend() {
        Ok(url) => url,
        Err(err) => {
            eprintln!("[mgiaudit-rune] {err}");
            String::new()
        }
    };
    let init_base = base_url.clone();
    let spec = AppSpec::<State> {
        min_size: Some((920.0, 600.0)),
        fonts: OC_FONTS,
        families: OC_FAMILIES,
        poll: Some(poll_spinner),
        on_key: Some(on_key),
        ..AppSpec::new(
            "mgiaudit",
            (1180.0, 780.0),
            State::placeholder,
            view,
        )
    };
    let app = App::new(spec).titlebar(
        rune::Titlebar::new(36.0)
            .controls(false)
            .own_frame(true),
    );
    let handle = app.handle();
    let init_handle = handle.clone();
    app.init(move || {
        let mut state = State::new(init_handle.clone(), init_base.clone());
        if state.base_url.is_empty() {
            state.error = Some(
                "无法连接本地 Python 后端。请先在项目目录运行 ./mgiaudit-desktop --no-window。"
                    .into(),
            );
        }
        state
    })
    .run();
}
