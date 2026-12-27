//! mgiaudit native desktop — Rune UI shell.
//!
//! The Python desktop daemon keeps owning the masking/vault/OCR logic; this
//! native Rune app ensures that daemon is running and drives every workflow
//! over the local `/api/*` endpoints with a real native GPU-rendered window.

#![forbid(unsafe_code)]
#![cfg_attr(all(target_os = "windows", not(debug_assertions)), windows_subsystem = "windows")]

use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::{Component, Path, PathBuf};
use std::process::Command;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicU32, AtomicUsize, Ordering};
use std::time::{Duration, Instant, SystemTime};

use opencode_kit::model::{Transcript, parse_messages};
use rune::{
    Align, App, AppHandle, AppSpec, Color, Curve, Cursor, Cx, Easing, El, Icon, Key, KeyEvent,
    Live, LiveRev, Phase, ScrollSpec, Side, Spring, TextEdit, TextStyle, Transition, Tx,
    Waker, auto_grow, canvas_with, canvas_with_live, col, el, icon, row, spacer, text, text_input,
};
use rune_kit::ScrollBar as _;
use rune_theme_opencode::{FAMILIES as OC_FAMILIES, FONTS as OC_FONTS, icons as ic};
use serde_json::{Value, json};

mod session_runtime;
mod wordmark;

use session_runtime::{
    COMPOSER_MAX_LINES, COMPOSER_MIN_LINES, PromptHistory, QueuedPrompt, RunPhase, TaskDraft,
    arrow_up, is_stop_shortcut, push_unique_file,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Page {
    Task,
    Mask,
    Restore,
    Files,
    Settings,
}

impl Page {
    fn labels(self) -> (&'static str, &'static str) {
        if ui_language_en() {
            match self {
                Page::Task => ("New chat", "New"),
                Page::Mask => ("Mask data", "Mask"),
                Page::Restore => ("Restore data", "Restore"),
                Page::Files => ("Files & downloads", "Files"),
                Page::Settings => ("Settings", "Settings"),
            }
        } else {
            match self {
                Page::Task => ("新建对话", "New"),
                Page::Mask => ("数据脱敏", "Mask"),
                Page::Restore => ("数据还原", "Restore"),
                Page::Files => ("文件", "Files"),
                Page::Settings => ("设置", "Settings"),
            }
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum SettingsSection {
    Appearance,
    Composer,
    Harness,
    Api,
    Workspace,
    Audit,
    About,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PaletteAction {
    NewSession,
    Goto(Page),
    GotoSettings(SettingsSection),
    ToggleSidebar,
    CycleTheme,
    Refresh,
    Help,
    OpenPalette,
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
    Processed,
}

impl PickerPurpose {
    fn title(self) -> &'static str {
        match self {
            Self::Task => tr("选择分析数据文件", "Choose a data file"),
            Self::Excel => tr("选择 Excel 工作簿", "Choose an Excel workbook"),
            Self::Doc => tr("选择 Word / PDF 文档", "Choose a Word / PDF document"),
            Self::Folder => tr("选择本地工作区文件夹", "Choose a workspace folder"),
            Self::Processed => tr(
                "选择要还原的表格文件（.xlsx）",
                "Choose a processed workbook (.xlsx) to restore",
            ),
        }
    }

    fn accepts(self, path: &Path) -> bool {
        let ext = path
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        match self {
            Self::Task => matches!(ext.as_str(), "xlsx" | "xls" | "csv" | "txt"),
            Self::Excel => matches!(ext.as_str(), "xlsx" | "xls"),
            Self::Doc => matches!(ext.as_str(), "docx" | "pdf"),
            Self::Folder => false,
            Self::Processed => ext == "xlsx",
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
    filter: TextEdit,
    entries: Vec<PickerEntry>,
    error: Option<String>,
}

#[derive(Clone)]
struct FileMenuTarget {
    idx: usize,
    path: String,
    name: String,
}

#[derive(Clone)]
struct SessionDeleteTarget {
    id: String,
    title: String,
}

#[derive(Clone)]
struct ActiveJob {
    id: String,
    label: String,
    started: Instant,
    paused: bool,
    stage: String,
    stop: Arc<AtomicBool>,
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
    #[allow(dead_code)]
    notice: Option<String>,
    app_version: String,
    app_menu_open: bool,
    palette_open: bool,
    palette_query: TextEdit,
    palette_popup_text: String,
    palette_index: usize,
    settings_search: TextEdit,
    runs: Vec<Value>,
    files: Vec<Value>,
    audits: Vec<Value>,
    settings: Value,
    task_question: TextEdit,
    task_files: Vec<(String, String)>,
    task_history: PromptHistory,
    task_drafts: HashMap<String, TaskDraft>,
    task_queue: VecDeque<QueuedPrompt>,
    task_phase: RunPhase,
    task_pending: Option<QueuedPrompt>,
    sessions: Vec<Value>,
    current_session_id: Option<String>,
    archived_sessions_open: bool,
    session_messages: Vec<Value>,
    model_menu_open: bool,
    model_query: TextEdit,
    model_options: Vec<String>,
    model_options_loading: bool,
    approval_menu_open: bool,
    pending_approval: Option<Value>,
    settings_section: SettingsSection,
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
    doc_redact_seals: bool,
    doc_manual_seals: TextEdit,
    mask_result: Option<Value>,
    restore_result: Option<Value>,
    processed: Option<Value>,
    processed_output: TextEdit,
    processed_run: Option<String>,
    workspace: TextEdit,
    sidebar_open: bool,
    sidebar_w: Live<f32>,
    picker: Option<PickerState>,
    picker_direct_workspace: bool,
    recent_dir: PathBuf,
    help_modal: bool,
    harness_preview_open: bool,
    harness_preview_text: String,
    task_popup_index: usize,
    task_popup_text: String,
    task_popup_dismissed: String,
    api_base_url: TextEdit,
    api_model: TextEdit,
    api_key: TextEdit,
    api_temperature: TextEdit,
    api_timeout: TextEdit,
    api_mode: String,
    api_mock: bool,
    api_loaded: bool,
    api_reasoning_effort: String,
    ui_font_size: TextEdit,
    ui_font_family: String,
    ui_loaded: bool,
    pref_language: String,
    pref_theme: String,
    pref_zoom: f64,
    pref_send_shortcut: String,
    pref_max_lines: usize,
    pref_history_enabled: bool,
    pref_queue_enabled: bool,
    pref_restore_draft: bool,
    pref_preview_rows: usize,
    harness_preset: String,
    harness_language: String,
    harness_style: String,
    harness_file_policy: String,
    harness_history: usize,
    harness_history_budget: usize,
    harness_general: String,
    harness_citation: String,
    harness_custom: TextEdit,
    session_harness_override: Option<Value>,
    last_harness_context: Option<Value>,
    sv_knobs: rune_knobs::Knobs,
    sv_view: session_view::ViewState,
    sv_clock: f64,
    sv_base_ms: i64,
    sv_session_id: String,
    sv_transcript_key: String,
    sv_transcript: Option<Transcript>,
    api_test_ok: Option<bool>,
    api_test_sig: Option<String>,
    api_test_msg: String,
    file_menu: Option<FileMenuTarget>,
    rename_target: Option<FileMenuTarget>,
    rename_edit: TextEdit,
    delete_target: Option<FileMenuTarget>,
    delete_session_target: Option<SessionDeleteTarget>,
    wm_board: Rc<RefCell<wordmark::WmBoard>>,
    wm_rev: LiveRev,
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
            app_version: "0.4.0".to_owned(),
            app_menu_open: false,
            palette_open: false,
            palette_query: TextEdit::default(),
            palette_popup_text: String::new(),
            palette_index: 0,
            settings_search: TextEdit::default(),
            runs: Vec::new(),
            files: Vec::new(),
            audits: Vec::new(),
            settings: json!({}),
            task_question: TextEdit::default(),
            task_files: Vec::new(),
            task_history: PromptHistory::default(),
            task_drafts: HashMap::new(),
            task_queue: VecDeque::new(),
            task_phase: RunPhase::Idle,
            task_pending: None,
            sessions: Vec::new(),
            current_session_id: None,
            archived_sessions_open: false,
            session_messages: Vec::new(),
            model_menu_open: false,
            model_query: TextEdit::default(),
            model_options: Vec::new(),
            model_options_loading: false,
            approval_menu_open: false,
            pending_approval: None,
            settings_section: SettingsSection::Appearance,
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
            doc_redact_seals: true,
            doc_manual_seals: TextEdit::default(),
            mask_result: None,
            restore_result: None,
            processed: None,
            processed_output: TextEdit::default(),
            processed_run: None,
            workspace: TextEdit::default(),
            sidebar_open: true,
            sidebar_w: Live::new(SIDEBAR_W),
            picker: None,
            picker_direct_workspace: false,
            recent_dir: default_picker_dir(),
            help_modal: false,
            harness_preview_open: false,
            harness_preview_text: String::new(),
            task_popup_index: 0,
            task_popup_text: String::new(),
            task_popup_dismissed: String::new(),
            api_base_url: TextEdit::default(),
            api_model: TextEdit::default(),
            api_key: TextEdit::default().secure(),
            api_temperature: TextEdit::default(),
            api_timeout: TextEdit::default(),
            api_mode: "code".to_owned(),
            api_mock: false,
            api_loaded: false,
            api_reasoning_effort: String::new(),
            ui_font_size: TextEdit::default(),
            ui_font_family: "sans".to_owned(),
            ui_loaded: false,
            pref_language: "zh".to_owned(),
            pref_theme: "opencode".to_owned(),
            pref_zoom: 1.0,
            pref_send_shortcut: "enter".to_owned(),
            pref_max_lines: 8,
            pref_history_enabled: true,
            pref_queue_enabled: true,
            pref_restore_draft: true,
            pref_preview_rows: 6,
            harness_preset: "balanced".to_owned(),
            harness_language: "auto".to_owned(),
            harness_style: "standard".to_owned(),
            harness_file_policy: "optional".to_owned(),
            harness_history: 20,
            harness_history_budget: 16000,
            harness_general: "hybrid".to_owned(),
            harness_citation: "off".to_owned(),
            harness_custom: TextEdit::default(),
            session_harness_override: None,
            last_harness_context: None,
            sv_knobs: rune_knobs::Knobs::default(),
            sv_view: session_view::ViewState::default(),
            sv_clock: 0.0,
            sv_base_ms: SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_millis() as i64)
                .unwrap_or(1_700_000_000_000),
            sv_session_id: String::new(),
            sv_transcript_key: String::new(),
            sv_transcript: None,
            api_test_ok: None,
            api_test_sig: None,
            api_test_msg: String::new(),
            file_menu: None,
            rename_target: None,
            rename_edit: TextEdit::default(),
            delete_target: None,
            delete_session_target: None,
            wm_board: Rc::new(RefCell::new(wordmark::WmBoard::new())),
            wm_rev: LiveRev::new(),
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
        if let Some(version) = value["boot"]["app"]["version"].as_str() {
            self.app_version = version.to_owned();
        }
        self.settings = value["boot"]["settings"].clone();
        apply_ui_preferences(&self.settings);
        if let Some(ws) = self.settings["workspace_dir"].as_str() {
            self.workspace
                .replace_text(&windows_display_path(Path::new(ws)));
        }
        if !self.ui_loaded {
            self.sync_preference_fields();
            self.ui_loaded = true;
        }
        if !self.api_loaded {
            let llm = &self.settings["llm"];
            self.api_base_url.replace_text(
                llm["base_url"]
                    .as_str()
                    .unwrap_or("https://opencode.ai/inference/go/openai/v1"),
            );
            self.api_model
                .replace_text(llm["model"].as_str().unwrap_or("deepseek-v4.1-flash"));
            self.api_temperature.replace_text(
                &format!("{:.2}", llm["temperature"].as_f64().unwrap_or(0.2)),
            );
            self.api_timeout
                .replace_text(&format!("{:.0}", llm["timeout"].as_f64().unwrap_or(120.0)));
            self.api_mode = llm["mode"].as_str().unwrap_or("code").to_owned();
            self.api_mock = llm["mock"].as_bool().unwrap_or(false);
            self.api_reasoning_effort = llm["reasoning_effort"]
                .as_str()
                .unwrap_or("")
                .to_owned();
            self.api_loaded = true;
        }
        self.files = value["files"]["files"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        self.sessions = value["boot"]["sessions"]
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
        self.spawn_job_full(msg, show_progress, job, move |s, result| {
            if let Ok(value) = result {
                done(s, value);
            }
        });
    }

    fn spawn_job_full<J, D>(&mut self, msg: &str, show_progress: bool, job: J, done: D)
    where
        J: FnOnce(String) -> Result<Value, String> + Send + 'static,
        D: FnOnce(&mut State, Result<Value, String>) + Send + 'static,
    {
        self.job_seq = self.job_seq.wrapping_add(1);
        let seq = self.job_seq;
        let job_id = format!("{}-{}", std::process::id(), seq);
        let stop = Arc::new(AtomicBool::new(false));
        self.busy = true;
        self.busy_msg = msg.to_owned();
        self.error = None;
        if show_progress {
            self.active_job = Some(ActiveJob {
                id: job_id.clone(),
                label: msg.to_owned(),
                started: Instant::now(),
                paused: false,
                stage: String::new(),
                stop: stop.clone(),
            });
            self.job_elapsed = "0.0 秒".to_owned();
        } else {
            self.active_job = None;
        }
        let base = self.base_url.clone();
        let handle = self.handle.clone();
        if show_progress {
            let probe_base = base.clone();
            let probe_job = job_id.clone();
            let probe_handle = handle.clone();
            let probe_stop = stop.clone();
            std::thread::spawn(move || {
                while !probe_stop.load(Ordering::Relaxed) {
                    let path = format!(
                        "/api/job/status?job_id={}",
                        encode_component(&probe_job)
                    );
                    match get_json(&probe_base, &path) {
                        Ok(value) => {
                            if !value.get("ok").and_then(Value::as_bool).unwrap_or(false) {
                                break;
                            }
                            let stage = value
                                .pointer("/job/stage")
                                .and_then(Value::as_str)
                                .unwrap_or("")
                                .to_owned();
                            let job_key = probe_job.clone();
                            probe_handle.update(move |s: &mut State, tx: &mut Tx| {
                                if s.job_seq != seq {
                                    return;
                                }
                                if let Some(job) = s.active_job.as_mut()
                                    && job.id == job_key
                                    && job.stage != stage
                                {
                                    job.stage = stage;
                                    tx.instant();
                                }
                            });
                        }
                        Err(_) => {}
                    }
                    let approval = get_json(&probe_base, "/api/approvals/pending")
                        .ok()
                        .and_then(|value| {
                            value
                                .get("pending")
                                .and_then(Value::as_array)
                                .and_then(|items| items.first().cloned())
                        });
                    let approval_handle = probe_handle.clone();
                    approval_handle.update(move |s: &mut State, tx: &mut Tx| {
                        if s.job_seq != seq {
                            return;
                        }
                        if s.pending_approval != approval {
                            s.pending_approval = approval;
                            tx.instant();
                        }
                    });
                    for _ in 0..7 {
                        if probe_stop.load(Ordering::Relaxed) {
                            break;
                        }
                        std::thread::sleep(Duration::from_millis(50));
                    }
                }
            });
        }
        let job_thread_id = job_id.clone();
        let stop_done = stop.clone();
        std::thread::spawn(move || {
            let res = with_job_id(job_thread_id, move || job(base));
            handle.update(move |s: &mut State, tx: &mut Tx| {
                stop_done.store(true, Ordering::Relaxed);
                if s.job_seq != seq {
                    return;
                }
                s.busy = false;
                s.busy_msg.clear();
                s.pending_approval = None;
                if show_progress {
                    s.active_job = None;
                    s.job_elapsed.clear();
                }
                match res {
                    Ok(value) => {
                        s.error = None;
                        done(s, Ok(value));
                    }
                    Err(err) => {
                        s.error = Some(err.clone());
                        done(s, Err(err));
                    }
                }
                tx.instant();
            });
        });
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
        if self.task_phase.active() {
            self.stop_agent(tx);
            return;
        }
        let Some(job) = self.active_job.take() else {
            return;
        };
        job.stop.store(true, Ordering::Relaxed);
        self.job_seq = self.job_seq.wrapping_add(1);
        self.busy = false;
        self.busy_msg.clear();
        self.job_elapsed.clear();
        self.pending_approval = None;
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

    fn draft_key(&self) -> String {
        self.current_session_id
            .clone()
            .unwrap_or_else(|| "__new__".to_owned())
    }

    fn save_current_draft(&mut self) {
        let key = self.draft_key();
        let draft = TaskDraft {
            question: self.task_question.text.clone(),
            files: self.task_files.clone(),
        };
        if draft.is_empty() {
            self.task_drafts.remove(&key);
        } else {
            self.task_drafts.insert(key, draft);
        }
    }

    fn apply_draft(&mut self, draft: Option<TaskDraft>) {
        let draft = draft.unwrap_or_default();
        self.task_question.replace_text(&draft.question);
        self.task_files = draft.files;
        self.task_popup_index = 0;
        self.task_popup_dismissed.clear();
        self.task_history.reset();
        self.session_harness_override = None;
        self.last_harness_context = None;
        self.sync_session_transcript();
    }

    fn restore_composer_for_session(
        &mut self,
        session_id: &str,
        fallback_files: Vec<(String, String)>,
    ) {
        if let Some(draft) = self.task_drafts.get(session_id).cloned() {
            self.apply_draft(Some(draft));
        } else if fallback_files.is_empty() {
            self.apply_draft(None);
        } else {
            self.apply_draft(Some(TaskDraft {
                question: String::new(),
                files: fallback_files,
            }));
        }
    }

    fn begin_upload_task(&mut self, path: PathBuf) {
        if self.task_phase.active() {
            self.error = Some("请先停止当前生成，再上传新文件。".into());
            return;
        }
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
                let added = push_unique_file(&mut s.task_files, rel, name.clone());
                s.notice = Some(if added {
                    if ui_language_en() {
                        format!("Attached {name}; type your question and press Send.")
                    } else {
                        format!("已添加附件 {name}，输入问题后点击“发送”。")
                    }
                } else if ui_language_en() {
                    format!("{name} is already attached.")
                } else {
                    format!("{name} 已在附件列表中。")
                });
            },
        );
    }

    fn reset_task_draft(&mut self) {
        self.current_session_id = None;
        self.session_messages.clear();
        self.task_pending = None;
        self.task_phase = RunPhase::Idle;
        self.task_queue.clear();
        self.task_question.replace_text("");
        self.task_files.clear();
        self.error = None;
        self.task_popup_index = 0;
        self.task_popup_dismissed.clear();
        self.task_history.reset();
    }

    fn start_new_session(&mut self, tx: &mut Tx) {
        if self.task_phase.active() {
            self.error = Some("请先停止当前生成，再新建会话。".into());
            return;
        }
        if self.busy {
            return;
        }
        self.save_current_draft();
        let same_new = self.current_session_id.is_none();
        self.current_session_id = None;
        self.session_messages.clear();
        self.task_pending = None;
        self.task_phase = RunPhase::Idle;
        self.error = None;
        self.notice = None;
        if same_new {
            self.task_drafts.remove("__new__");
            self.apply_draft(None);
        } else {
            let draft = self.task_drafts.get("__new__").cloned();
            self.apply_draft(draft);
        }
        self.page = Page::Task;
        self.sync_session_transcript();
        tx.color_motion(Spring::new(0.18, 0.0));
        tx.motion(Spring::new(0.26, 0.0));
        tx.instant();
    }

    fn return_to_task(&mut self, tx: &mut Tx) {
        if self.page == Page::Task {
            return;
        }
        self.page = Page::Task;
        self.notice = None;
        tx.color_motion(Spring::new(0.18, 0.0));
        tx.motion(Spring::new(0.26, 0.0));
        tx.instant();
    }

    fn select_session(&mut self, session_id: String) {
        if self.busy || self.task_phase.active() {
            return;
        }
        self.save_current_draft();
        let path = format!("/api/sessions/{session_id}");
        self.spawn_job_with(
            "正在加载会话…",
            false,
            move |base| get_json(&base, &path),
            |s, value| {
                let Some(session) = value.get("session") else {
                    s.error = Some("会话数据格式错误。".into());
                    return;
                };
                let sid = as_str(session, "id");
                if sid.is_empty() {
                    s.error = Some("会话不存在或已被删除。".into());
                    return;
                }
                s.current_session_id = Some(sid.clone());
                let messages = session["messages"]
                    .as_array()
                    .cloned()
                    .unwrap_or_default();
                for msg in &messages {
                    if as_str(msg, "role") == "user" {
                        let content = as_str(msg, "content");
                        if !content.is_empty() {
                            s.task_history.add(&content);
                        }
                    }
                }
                s.session_messages = messages;
                s.session_harness_override = session["harness_override"]
                    .as_object()
                    .map(|_| session["harness_override"].clone());
                s.last_harness_context = s.session_messages.iter().rev().find_map(|msg| {
                    msg.get("harness")
                        .and_then(|harness| harness.get("context"))
                        .cloned()
                });
                s.sync_session_transcript();
                let fallback_files = session["files"]
                    .as_array()
                    .map(|files| {
                        files
                            .iter()
                            .filter_map(|item| {
                                let path = item.get("path").and_then(Value::as_str)?;
                                let name = item
                                    .get("name")
                                    .and_then(Value::as_str)
                                    .unwrap_or(path);
                                Some((path.to_owned(), name.to_owned()))
                            })
                            .collect()
                    })
                    .unwrap_or_default();
                s.restore_composer_for_session(&sid, fallback_files);
                s.task_pending = None;
                s.task_phase = RunPhase::Idle;
                s.error = None;
                s.notice = None;
                s.page = Page::Task;
            },
        );
    }

    fn archive_session(&mut self, session_id: String, archived: bool) {
        if self.busy || self.task_phase.active() {
            return;
        }
        let payload = json!({"id": session_id, "archived": archived});
        let msg = if archived {
            tr("正在归档会话…", "Archiving session…")
        } else {
            tr("正在恢复会话…", "Restoring session…")
        };
        self.spawn_job_with(
            msg,
            false,
            move |base| post_json(&base, "/api/sessions/archive", &payload),
            move |s, value| {
                s.sessions = value["sessions"]
                    .as_array()
                    .cloned()
                    .unwrap_or_default();
                if !archived && !s.sessions.iter().any(session_is_archived) {
                    s.archived_sessions_open = false;
                }
                s.notice = Some(if archived {
                    tr(
                        "会话已归档；可在“已归档”中恢复或永久删除。",
                        "Session archived; restore or delete it under Archived.",
                    )
                    .into()
                } else {
                    tr(
                        "会话已恢复到会话列表。",
                        "Session restored to the session list.",
                    )
                    .into()
                });
            },
        );
    }

    fn request_session_delete(&mut self, id: String, title: String, tx: &mut Tx) {
        if self.busy || self.task_phase.active() {
            return;
        }
        self.delete_session_target = Some(SessionDeleteTarget { id, title });
        tx.instant();
    }

    fn close_session_delete_modal(&mut self, tx: &mut Tx) {
        self.delete_session_target = None;
        tx.instant();
    }

    fn confirm_session_delete(&mut self, tx: &mut Tx) {
        let Some(target) = self.delete_session_target.take() else {
            return;
        };
        self.delete_session(target.id);
        tx.instant();
    }

    fn delete_session(&mut self, session_id: String) {
        if self.busy || self.task_phase.active() {
            return;
        }
        let payload = json!({"id": session_id});
        let removed_current = self.current_session_id.as_deref() == Some(session_id.as_str());
        let removed_key = session_id.clone();
        self.spawn_job_with(
            tr("正在删除会话…", "Deleting session…"),
            false,
            move |base| post_json(&base, "/api/sessions/delete", &payload),
            move |s, value| {
                s.sessions = value["sessions"]
                    .as_array()
                    .cloned()
                    .unwrap_or_default();
                if removed_current {
                    s.task_drafts.remove(&removed_key);
                    s.reset_task_draft();
                    let draft = s.task_drafts.get("__new__").cloned();
                    s.apply_draft(draft);
                    s.page = Page::Task;
                }
                s.notice = Some(
                    tr("会话已永久删除。", "Session permanently deleted.").into(),
                );
            },
        );
    }

    fn apply_workspace_selection(&mut self, path: PathBuf, tx: &mut Tx) {
        let workspace = path.to_string_lossy().to_string();
        let shown = windows_display_path(&path);
        let payload = json!({"workspace_dir": workspace});
        self.spawn_job(
            "正在切换工作区…",
            move |base| put_json(&base, "/api/settings", &payload),
            move |s, value| {
                s.settings = value["settings"].clone();
                apply_ui_preferences(&s.settings);
                if let Some(ws) = s.settings["workspace_dir"].as_str() {
                    s.workspace
                        .replace_text(&windows_display_path(Path::new(ws)));
                }
                s.task_drafts.clear();
                s.task_history = PromptHistory::default();
                s.reset_task_draft();
                s.sessions.clear();
                s.page = Page::Task;
                s.notice = Some(format!("已切换工作目录：{shown}"));
                s.refresh_all();
            },
        );
        tx.instant();
    }

    fn task_ready(&self) -> bool {
        !self.task_question.text.trim().is_empty()
    }

    fn task_stopping(&self) -> bool {
        self.task_phase.active() && !self.task_ready()
    }

    fn task_input_key(&mut self, ev: &KeyEvent, tx: &mut Tx) -> bool {
        if is_stop_shortcut(ev) && self.task_phase.active() {
            self.stop_agent(tx);
            return true;
        }
        if ui_history_enabled()
            && let Some(up) = arrow_up(ev)
            && self.task_history.step(&mut self.task_question, up)
        {
            self.task_popup_index = 0;
            self.task_popup_dismissed.clear();
            tx.instant();
            return true;
        }
        false
    }

    fn begin_agent(&mut self) {
        self.submit_task_prompt();
    }

    fn submit_task_prompt(&mut self) {
        let question = self.task_question.text.trim().to_owned();
        if question.is_empty() {
            self.error = Some("请输入问题或分析需求。".into());
            return;
        }
        let prompt = QueuedPrompt {
            question,
            files: self.task_files.clone(),
            session_id: self.current_session_id.clone(),
        };
        if self.task_phase == RunPhase::Stopping {
            return;
        }
        if self.task_phase.active() {
            if !ui_queue_enabled() {
                self.error = Some(
                    tr(
                        "当前正在生成回答，排队功能已关闭；请等待完成或先停止。",
                        "A response is running and queueing is disabled; wait or stop it first.",
                    )
                    .to_owned(),
                );
                return;
            }
            self.task_queue.push_back(prompt);
            self.task_question.replace_text("");
            self.task_files.clear();
            self.task_popup_index = 0;
            self.task_popup_dismissed.clear();
            self.task_history.reset();
            self.save_current_draft();
            self.notice = Some(if ui_language_en() {
                format!(
                    "Queued ({}); sends automatically after the current answer.",
                    self.task_queue.len()
                )
            } else {
                format!(
                    "已加入排队（{} 条），当前回答完成后自动发送。",
                    self.task_queue.len()
                )
            });
            return;
        }
        if self.busy {
            self.error = Some("当前有其他任务进行中，请稍候。".into());
            return;
        }
        self.dispatch_agent_prompt(prompt);
    }

    fn dispatch_agent_prompt(&mut self, mut prompt: QueuedPrompt) {
        if prompt.session_id.is_none() {
            prompt.session_id = self.current_session_id.clone();
        }
        let session_id = prompt.session_id.clone();
        let paths: Vec<String> = prompt.files.iter().map(|(path, _)| path.clone()).collect();
        let has_files = !paths.is_empty();
        let payload = json!({
            "paths": paths,
            "question": prompt.question,
            "session_id": session_id,
        });
        self.task_history.add(&prompt.question);
        self.task_question.replace_text("");
        self.task_files.clear();
        self.task_popup_index = 0;
        self.task_popup_dismissed.clear();
        self.task_history.reset();
        self.task_phase = RunPhase::Running;
        // Ensure the cleared composer is not saved as the session draft.
        let draft_key = self.draft_key();
        self.task_drafts.remove(&draft_key);
        let optimistic_id = format!("pending-{}", self.job_seq.wrapping_add(1));
        let files_json: Vec<Value> = prompt
            .files
            .iter()
            .map(|(path, name)| json!({"path": path, "name": name}))
            .collect();
        self.session_messages.push(json!({
            "id": optimistic_id,
            "role": "user",
            "content": prompt.question,
            "files": files_json,
            "pending": true,
        }));
        self.sync_session_transcript();
        self.task_pending = Some(prompt);
        let busy_msg = if !has_files {
            tr("正在生成回答…", "Generating answer…")
        } else {
            tr(
                "正在基于当前文件回答…",
                "Answering from the current file…",
            )
        };
        self.spawn_job_full(
            busy_msg,
            true,
            move |base| post_json(&base, "/api/agent/run", &payload),
            |s, result| match result {
                Ok(value) => s.finish_agent_success(value),
                Err(err) => s.finish_agent_failure(err),
            },
        );
    }

    fn finish_agent_success(&mut self, value: Value) {
        let is_qa = value["kind"].as_str() == Some("qa");
        let saved_masked = value["masked"].is_object();
        if let Some(session) = value.get("session") {
            let sid = as_str(session, "id");
            if !sid.is_empty() {
                self.current_session_id = Some(sid);
            }
            self.session_messages = session["messages"]
                .as_array()
                .cloned()
                .unwrap_or_default();
        } else if self
            .session_messages
            .last()
            .is_some_and(|msg| as_str(msg, "id").starts_with("pending-"))
        {
            self.session_messages.pop();
        }
        if let Some(ctx) = value.get("harness").and_then(|h| h.get("context")) {
            self.last_harness_context = Some(ctx.clone());
        }
        if let Some(override_value) = value
            .get("session")
            .and_then(|session| session.get("harness_override"))
        {
            self.session_harness_override = override_value
                .as_object()
                .map(|_| override_value.clone());
        }
        self.sync_session_transcript();
        self.task_pending = None;
        self.task_phase = RunPhase::Idle;
        self.error = None;
        self.notice = Some(if is_qa {
            tr("回答完成。", "Answer complete.").into()
        } else if saved_masked {
            tr(
                "回答完成；脱敏副本已保存到本地工作区。",
                "Answer complete; masked copy saved to the workspace.",
            )
            .into()
        } else {
            tr("回答完成。", "Answer complete.").into()
        });
        if let Some(next) = self.task_queue.pop_front() {
            self.dispatch_agent_prompt(next);
        } else {
            self.refresh_all();
        }
    }

    fn finish_agent_failure(&mut self, err: String) {
        let failed_prompt = self.task_pending.take();
        self.task_phase = RunPhase::Idle;
        if self
            .session_messages
            .last()
            .is_some_and(|msg| as_str(msg, "id").starts_with("pending-"))
        {
            self.session_messages.pop();
        }
        self.sync_session_transcript();
        if let Some(prompt) = failed_prompt {
            self.task_history.remove(&prompt.question);
            if ui_restore_failed_draft()
                && self.task_question.text.trim().is_empty()
                && self.task_files.is_empty()
            {
                self.task_question.replace_text(&prompt.question);
                self.task_files = prompt.files;
            }
        }
        self.error = Some(err);
        self.notice = Some(
            tr(
                "发送失败，问题已放回输入框。",
                "Send failed; the prompt was put back in the composer.",
            )
            .to_owned(),
        );
    }

    fn stop_agent(&mut self, tx: &mut Tx) {
        if !self.task_phase.active() {
            return;
        }
        self.task_phase = RunPhase::Stopping;
        if let Some(job) = self.active_job.take() {
            job.stop.store(true, Ordering::Relaxed);
            send_job_control_async(self.base_url.clone(), job.id, "cancel", 20);
        }
        self.job_seq = self.job_seq.wrapping_add(1);
        self.busy = false;
        self.busy_msg.clear();
        self.job_elapsed.clear();
        self.pending_approval = None;
        self.task_phase = RunPhase::Idle;
        if self
            .session_messages
            .last()
            .is_some_and(|msg| as_str(msg, "id").starts_with("pending-"))
        {
            self.session_messages.pop();
        }
        self.sync_session_transcript();
        let pending = self.task_pending.take();
        let queued = self.task_queue.len();
        self.task_queue.clear();
        if let Some(prompt) = pending {
            self.task_history.remove(&prompt.question);
            if ui_restore_failed_draft()
                && self.task_question.text.trim().is_empty()
                && self.task_files.is_empty()
            {
                self.task_question.replace_text(&prompt.question);
                self.task_files = prompt.files;
            }
        }
        let restored = ui_restore_failed_draft();
        self.notice = Some(if ui_language_en() {
            if queued > 0 {
                if restored {
                    format!("Stopped generation and cleared {queued} queued prompts; prompt restored.")
                } else {
                    format!("Stopped generation and cleared {queued} queued prompts.")
                }
            } else if restored {
                "Stopped generation; prompt restored to the composer.".into()
            } else {
                "Stopped generation.".into()
            }
        } else if queued > 0 {
            if restored {
                format!("已停止生成，并清空 {queued} 条排队消息；问题已放回输入框。")
            } else {
                format!("已停止生成，并清空 {queued} 条排队消息。")
            }
        } else if restored {
            "已停止生成，问题已放回输入框。".into()
        } else {
            "已停止生成。".into()
        });
        tx.instant();
    }

    fn remove_queued_prompt(&mut self, idx: usize) {
        if idx < self.task_queue.len() {
            self.task_queue.remove(idx);
            self.notice = Some(if ui_language_en() {
                format!("Removed from queue; {} left.", self.task_queue.len())
            } else {
                format!("已从队列移除，剩余 {} 条。", self.task_queue.len())
            });
        }
    }

    fn clear_queued_prompts(&mut self) {
        if !self.task_queue.is_empty() {
            self.task_queue.clear();
            self.notice = Some(tr("已清空排队消息。", "Queued prompts cleared.").into());
        }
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
        let recent_ok = self.recent_dir.is_dir() && picker_dir_allowed(&self.recent_dir);
        let dir = if purpose == PickerPurpose::Folder {
            let typed = normalize_picker_path(Path::new(self.workspace.text.trim()));
            if typed.is_dir() && picker_dir_allowed(&typed) {
                typed
            } else if recent_ok {
                self.recent_dir.clone()
            } else {
                default_picker_dir()
            }
        } else if recent_ok {
            self.recent_dir.clone()
        } else {
            default_picker_dir()
        };
        let mut picker = PickerState {
            purpose,
            cwd: dir.clone(),
            path_edit: TextEdit::new(&windows_display_path(&dir)),
            filter: TextEdit::new(""),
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
        if !picker_dir_allowed(&dir) {
            picker.error = Some(
                tr(
                    "仅支持浏览 Windows 目录（例如 C:\\Users\\...）",
                    "Only Windows folders are available (e.g. C:\\Users\\...)",
                )
                .into(),
            );
            return;
        }
        if !dir.is_dir() {
            picker.error = Some(format!("目录不存在：{}", windows_display_path(&dir)));
            return;
        }
        match read_picker_entries(&dir, picker.purpose) {
            Ok(entries) => {
                picker.cwd = dir.clone();
                picker.path_edit.replace_text(&windows_display_path(&dir));
                picker.filter.replace_text("");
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
        if let Some(parent) = parent
            && picker_dir_allowed(&parent)
        {
            self.set_picker_dir(parent);
        }
    }

    fn picker_choose(&mut self, path: PathBuf) {
        if matches!(
            self.picker.as_ref().map(|p| p.purpose),
            Some(PickerPurpose::Folder)
        ) {
            return;
        }
        let Some(picker) = self.picker.take() else {
            return;
        };
        if let Some(parent) = path.parent()
            && picker_dir_allowed(parent)
        {
            self.recent_dir = parent.to_path_buf();
        }
        match picker.purpose {
            PickerPurpose::Task => self.begin_upload_task(path),
            PickerPurpose::Excel => self.begin_inspect_excel(path),
            PickerPurpose::Doc => self.begin_inspect_doc(path),
            PickerPurpose::Processed => self.begin_inspect_processed(path),
            PickerPurpose::Folder => {}
        }
    }

    fn picker_choose_folder(&mut self, tx: &mut Tx) {
        let Some(picker) = self.picker.take() else {
            return;
        };
        let direct = std::mem::take(&mut self.picker_direct_workspace);
        self.recent_dir = picker.cwd.clone();
        if direct {
            self.apply_workspace_selection(picker.cwd, tx);
            return;
        }
        self.workspace
            .replace_text(&windows_display_path(&picker.cwd));
        self.notice = Some(format!(
            "已选择工作区目录：{}，点击“保存并切换”生效。",
            windows_display_path(&picker.cwd)
        ));
        tx.instant();
    }

    fn open_workspace_picker(&mut self) {
        self.picker_direct_workspace = false;
        self.open_picker(PickerPurpose::Folder);
    }

    fn open_workspace_picker_direct(&mut self, tx: &mut Tx) {
        self.picker_direct_workspace = true;
        self.open_picker(PickerPurpose::Folder);
        tx.instant();
    }

    fn apply_api_preset(&mut self, label: &str, base_url: &str, model: &str) {
        self.api_base_url.replace_text(base_url);
        self.api_model.replace_text(model);
        self.api_test_ok = None;
        self.api_test_sig = None;
        self.api_test_msg.clear();
        self.notice = Some(format!("已填入 {label} 预设，填写 API Key 后先点击“测试连接”。"));
    }

    fn invalidate_api_test(&mut self) {
        self.api_test_ok = None;
        self.api_test_sig = None;
        self.api_test_msg.clear();
    }

    fn api_test_signature(&self) -> String {
        format!(
            "{}\u{1f}{}\u{1f}{}\u{1f}{}\u{1f}{}",
            self.api_base_url.text.trim(),
            self.api_model.text.trim(),
            self.api_key.text.trim(),
            self.api_mock,
            self.api_mode
        )
    }

    fn test_api_connection(&mut self) {
        let base_url = self.api_base_url.text.trim().to_owned();
        let model = self.api_model.text.trim().to_owned();
        if base_url.is_empty() {
            self.error = Some("请填写 API Base URL。".into());
            return;
        }
        if model.is_empty() {
            self.error = Some("请填写模型名称。".into());
            return;
        }
        let payload = json!({
            "base_url": base_url,
            "model": model,
            "api_key": self.api_key.text.trim(),
            "timeout": self.api_timeout.text.trim().parse::<f64>().unwrap_or(20.0),
            "mock": self.api_mock,
        });
        let sig = self.api_test_signature();
        self.api_test_ok = None;
        self.api_test_sig = None;
        self.api_test_msg.clear();
        self.spawn_job(
            "正在测试 API 连接…",
            move |base| post_json(&base, "/api/llm/test", &payload),
            move |s, value| {
                let ok = value.get("ok").and_then(Value::as_bool).unwrap_or(false);
                let msg = as_str(&value, "message");
                s.api_test_ok = Some(ok);
                s.api_test_sig = Some(sig);
                s.api_test_msg = if msg.is_empty() {
                    if ok { "连接测试通过。".into() } else { "连接测试失败。".into() }
                } else {
                    msg
                };
            },
        );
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
            "reasoning_effort": self.api_reasoning_effort,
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
        self.invalidate_api_test();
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

    fn sync_preference_fields(&mut self) {
        let ui = self.settings["ui"].clone();
        let prefs = self.settings["preferences"].clone();
        self.ui_font_size.replace_text(&format!(
            "{:.1}",
            ui["font_size"].as_f64().unwrap_or(13.5)
        ));
        self.ui_font_family = ui["font_family"]
            .as_str()
            .unwrap_or("sans")
            .to_owned();
        self.pref_language = prefs["language"].as_str().unwrap_or("zh").to_owned();
        self.pref_theme = prefs["theme"]
            .as_str()
            .unwrap_or("opencode")
            .to_owned();
        self.pref_zoom = prefs["zoom"].as_f64().unwrap_or(1.0).clamp(0.8, 1.5);
        self.pref_send_shortcut = prefs["send_shortcut"]
            .as_str()
            .unwrap_or("enter")
            .to_owned();
        self.pref_max_lines = prefs["composer_max_lines"]
            .as_u64()
            .unwrap_or(8)
            .clamp(2, 16) as usize;
        self.pref_history_enabled = prefs["history_enabled"].as_bool().unwrap_or(true);
        self.pref_queue_enabled = prefs["queue_enabled"].as_bool().unwrap_or(true);
        self.pref_restore_draft = prefs["restore_failed_draft"]
            .as_bool()
            .unwrap_or(true);
        self.pref_preview_rows = prefs["preview_rows"]
            .as_u64()
            .unwrap_or(6)
            .clamp(2, 20) as usize;
        let harness = self.settings["harness"].clone();
        self.harness_preset = harness["preset"]
            .as_str()
            .unwrap_or("balanced")
            .to_owned();
        self.harness_language = harness["language"]
            .as_str()
            .unwrap_or("auto")
            .to_owned();
        self.harness_style = harness["style"]
            .as_str()
            .unwrap_or("standard")
            .to_owned();
        self.harness_file_policy = harness["file_policy"]
            .as_str()
            .unwrap_or("optional")
            .to_owned();
        self.harness_history = harness["history_messages"]
            .as_u64()
            .unwrap_or(20)
            .clamp(0, 40) as usize;
        self.harness_history_budget = harness["history_char_budget"]
            .as_u64()
            .unwrap_or(16000)
            .clamp(2000, 80000) as usize;
        self.harness_general = harness["general_knowledge"]
            .as_str()
            .unwrap_or("hybrid")
            .to_owned();
        self.harness_citation = harness["citation_mode"]
            .as_str()
            .unwrap_or("off")
            .to_owned();
        self.harness_custom.replace_text(
            harness["custom_instructions"]
                .as_str()
                .unwrap_or(""),
        );
    }

    fn sync_session_transcript(&mut self) {
        let sid = self
            .current_session_id
            .clone()
            .unwrap_or_else(|| "ses_pending".to_owned());
        let len = self.session_messages.len();
        let last_id = self
            .session_messages
            .last()
            .map(|msg| as_str(msg, "id"))
            .unwrap_or_default();
        let last_len = self
            .session_messages
            .last()
            .map(|msg| as_str(msg, "content").len())
            .unwrap_or(0);
        let active = self.task_phase.active();
        let key = format!("{sid}|{len}|{last_id}|{last_len}|{active}");
        if key == self.sv_transcript_key {
            return;
        }
        self.sv_transcript_key = key;
        self.sv_session_id = sid.clone();
        self.sv_transcript = Some(build_session_transcript(
            &self.session_messages,
            &sid,
            self.sv_base_ms,
        ));
    }

    fn save_preferences(&mut self) {
        let size = self
            .ui_font_size
            .text
            .trim()
            .parse::<f64>()
            .unwrap_or(13.5)
            .clamp(11.0, 20.0);
        let family = if self.ui_font_family == "mono" {
            "mono"
        } else {
            "sans"
        };
        let payload = json!({
            "ui": {"font_size": size, "font_family": family},
            "preferences": {
                "language": self.pref_language,
                "theme": self.pref_theme,
                "zoom": self.pref_zoom,
                "send_shortcut": self.pref_send_shortcut,
                "composer_max_lines": self.pref_max_lines,
                "history_enabled": self.pref_history_enabled,
                "queue_enabled": self.pref_queue_enabled,
                "restore_failed_draft": self.pref_restore_draft,
                "preview_rows": self.pref_preview_rows,
            },
            "harness": {
                "preset": self.harness_preset,
                "language": self.harness_language,
                "style": self.harness_style,
                "file_policy": self.harness_file_policy,
                "history_messages": self.harness_history,
                "history_char_budget": self.harness_history_budget,
                "general_knowledge": self.harness_general,
                "citation_mode": self.harness_citation,
                "custom_instructions": self.harness_custom.text.clone(),
            }
        });
        self.spawn_job(
            tr("正在保存偏好设置…", "Saving preferences…"),
            move |base| put_json(&base, "/api/settings", &payload),
            |s, value| {
                s.settings = value["settings"].clone();
                apply_ui_preferences(&s.settings);
                s.sync_preference_fields();
                s.notice = Some(tr("偏好设置已保存。", "Preferences saved.").to_owned());
            },
        );
    }

    fn reset_preference_defaults(&mut self) {
        self.ui_font_size.replace_text("13.5");
        self.ui_font_family = "sans".to_owned();
        self.pref_language = "zh".to_owned();
        self.pref_theme = "opencode".to_owned();
        self.pref_zoom = 1.0;
        self.pref_send_shortcut = "enter".to_owned();
        self.pref_max_lines = 8;
        self.pref_history_enabled = true;
        self.pref_queue_enabled = true;
        self.pref_restore_draft = true;
        self.pref_preview_rows = 6;
        self.harness_preset = "balanced".to_owned();
        self.harness_language = "auto".to_owned();
        self.harness_style = "standard".to_owned();
        self.harness_file_policy = "optional".to_owned();
        self.harness_history = 20;
        self.harness_history_budget = 16000;
        self.harness_general = "hybrid".to_owned();
        self.harness_citation = "off".to_owned();
        self.harness_custom.replace_text("");
        self.session_harness_override = None;
        self.last_harness_context = None;
    }

    fn apply_harness_preset(&mut self, preset: &str) {
        self.harness_preset = preset.to_owned();
        if preset != "custom" {
            let (style, policy, general, citation) = harness_preset_defaults(preset);
            self.harness_style = style.to_owned();
            self.harness_file_policy = policy.to_owned();
            self.harness_general = general.to_owned();
            self.harness_citation = citation.to_owned();
        }
    }

    fn cycle_session_harness(&mut self) {
        let Some(sid) = self.current_session_id.clone() else {
            return;
        };
        if self.busy || self.task_phase.active() {
            return;
        }
        const OPTIONS: [&str; 5] = ["", "balanced", "data_analyst", "audit_review", "concise"];
        let current = self
            .session_harness_override
            .as_ref()
            .and_then(|value| value["preset"].as_str())
            .unwrap_or("");
        let pos = OPTIONS.iter().position(|item| *item == current).unwrap_or(0);
        let next = OPTIONS[(pos + 1) % OPTIONS.len()];
        let payload = if next.is_empty() {
            json!({"harness_override": Value::Null})
        } else {
            json!({"harness_override": {"preset": next}})
        };
        let path = format!("/api/sessions/{sid}/harness");
        self.spawn_job_with(
            tr("正在更新会话 Harness…", "Updating session harness…"),
            false,
            move |base| put_json(&base, &path, &payload),
            |s, value| {
                s.session_harness_override = value["session"]["harness_override"]
                    .as_object()
                    .map(|_| value["session"]["harness_override"].clone());
                if let Some(effective) = value.get("effective") {
                    s.settings["harness_effective"] = effective.clone();
                }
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
        self.picker_direct_workspace = false;
        tx.instant();
    }

    fn toggle_model_menu(&mut self, tx: &mut Tx) {
        let opening = !self.model_menu_open;
        self.approval_menu_open = false;
        self.app_menu_open = false;
        self.palette_open = false;
        self.model_menu_open = opening;
        if opening {
            self.model_query.replace_text("");
            let current = self.settings["llm"]["model"]
                .as_str()
                .unwrap_or("")
                .trim()
                .to_owned();
            let mut options: Vec<String> = Vec::new();
            if !current.is_empty() {
                options.push(current);
            }
            self.model_options = options;
            self.model_options_loading = true;
            let base = self.base_url.clone();
            let handle = self.handle.clone();
            std::thread::spawn(move || {
                let result = get_json(&base, "/api/llm/models");
                handle.update(move |s: &mut State, tx: &mut Tx| {
                    s.model_options_loading = false;
                    if let Ok(value) = result
                        && value.get("ok").and_then(Value::as_bool).unwrap_or(false)
                    {
                        if let Some(items) = value.get("models").and_then(Value::as_array) {
                            let mut models: Vec<String> = items
                                .iter()
                                .filter_map(|item| item.as_str().map(str::to_owned))
                                .collect();
                            let current = s.settings["llm"]["model"]
                                .as_str()
                                .unwrap_or("")
                                .trim()
                                .to_owned();
                            if !current.is_empty()
                                && !models.iter().any(|model| model == &current)
                            {
                                models.insert(0, current);
                            }
                            if !models.is_empty() {
                                s.model_options = models;
                            }
                        }
                    }
                    tx.instant();
                });
            });
        }
        tx.instant();
    }

    fn toggle_approval_menu(&mut self, tx: &mut Tx) {
        let opening = !self.approval_menu_open;
        self.model_menu_open = false;
        self.app_menu_open = false;
        self.palette_open = false;
        self.approval_menu_open = opening;
        tx.instant();
    }

    fn select_llm_model(&mut self, model: String) {
        let model = model.trim().to_owned();
        if model.is_empty() {
            return;
        }
        self.model_menu_open = false;
        let payload = json!({"llm": {"model": model.clone()}});
        self.spawn_job_with(
            "正在切换模型…",
            false,
            move |base| put_json(&base, "/api/settings", &payload),
            move |s, value| {
                s.settings = value["settings"].clone();
                s.api_model.replace_text(&model);
            },
        );
    }

    fn select_reasoning_effort(&mut self, effort: String) {
        let normalized = match effort.as_str() {
            "minimal" | "low" | "medium" | "high" => effort.clone(),
            _ => String::new(),
        };
        let payload = json!({"llm": {"reasoning_effort": normalized.clone()}});
        self.spawn_job_with(
            "正在更新思考强度…",
            false,
            move |base| put_json(&base, "/api/settings", &payload),
            move |s, value| {
                s.settings = value["settings"].clone();
                s.api_reasoning_effort = normalized.clone();
            },
        );
    }

    fn select_approval_mode(&mut self, mode: &str) {
        let normalized = match mode {
            "ask" => "ask",
            "full" => "full",
            _ => "auto",
        };
        self.approval_menu_open = false;
        let payload = json!({"approval_mode": normalized});
        self.spawn_job_with(
            "正在更新审批模式…",
            false,
            move |base| put_json(&base, "/api/settings", &payload),
            |s, value| {
                s.settings = value["settings"].clone();
            },
        );
    }

    fn resolve_approval(&mut self, approve: bool, tx: &mut Tx) {
        let Some(pending) = self.pending_approval.take() else {
            return;
        };
        let id = pending
            .get("id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        if !id.is_empty() {
            let base = self.base_url.clone();
            let decision = if approve { "approve" } else { "deny" };
            std::thread::spawn(move || {
                let payload = json!({"id": id, "decision": decision});
                let _ = post_json(&base, "/api/approvals/resolve", &payload);
            });
        }
        tx.instant();
    }

    fn open_harness_preview(&mut self) {
        if self.busy {
            return;
        }
        self.spawn_job_with(
            tr("正在生成系统提示词预览…", "Building system prompt preview…"),
            false,
            |base| get_json(&base, "/api/harness/preview"),
            |s, value| {
                let mut text = String::new();
                for (label, key) in [
                    ("QA", "qa"),
                    ("Plan", "plan"),
                    ("Direct", "direct"),
                    ("Interpret", "interpret"),
                ] {
                    if let Some(prompt) = value["prompts"][key].as_str() {
                        text.push_str(&format!("===== {label} =====\n{prompt}\n\n"));
                    }
                }
                if let Some(effective) = value.get("effective") {
                    let mut header = String::new();
                    if let Some(layers) = effective["layers"].as_array() {
                        let names: Vec<&str> = layers
                            .iter()
                            .filter_map(|layer| layer["name"].as_str())
                            .collect();
                        header.push_str(&format!("layers: {}\n", names.join(" -> ")));
                    }
                    if let Some(overridden) = effective["overridden_fields"].as_array() {
                        let fields: Vec<&str> = overridden
                            .iter()
                            .filter_map(Value::as_str)
                            .collect();
                        if !fields.is_empty() {
                            header.push_str(&format!(
                                "overridden: {}\n",
                                fields.join(", ")
                            ));
                        }
                    }
                    if !header.is_empty() {
                        text.insert_str(0, &header);
                    }
                }
                s.harness_preview_text = if text.trim().is_empty() {
                    tr("暂无提示词预览。", "No prompt preview available.").to_owned()
                } else {
                    text
                };
                s.harness_preview_open = true;
            },
        );
    }

    fn close_harness_preview(&mut self, tx: &mut Tx) {
        self.harness_preview_open = false;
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
        self.doc_redact_seals = true;
        self.doc_manual_seals.replace_text("");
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
        let is_pdf = info["file_kind"].as_str() == Some("pdf");
        let redact_seals = is_pdf && self.doc_redact_seals;
        let manual_seals = if is_pdf {
            match parse_manual_seal_boxes(self.doc_manual_seals.text.trim()) {
                Ok(items) => items,
                Err(message) => {
                    self.error = Some(message);
                    return;
                }
            }
        } else {
            Vec::new()
        };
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
        if fields.is_empty() && !redact_seals && manual_seals.is_empty() {
            self.error = Some("请至少添加一个脱敏字段，或开启/补充 PDF 印章区域。".into());
            return;
        }
        let output_name = self.doc_output.text.trim().to_owned();
        let payload = json!({
            "file_id": file_id,
            "fields": fields,
            "redact_seals": redact_seals,
            "seal_boxes": manual_seals,
            "output_name": output_name,
        });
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

    fn close_file_menu(&mut self, tx: &mut Tx) {
        self.file_menu = None;
        tx.instant();
    }

    fn reveal_workspace_file(&mut self, path: String) {
        let payload = json!({"path": path});
        self.spawn_job_with(
            "正在打开文件位置…",
            false,
            move |base| post_json(&base, "/api/workspace/reveal", &payload),
            |s, value| {
                if value.get("ok").and_then(Value::as_bool).unwrap_or(false) {
                    let msg = value
                        .get("message")
                        .and_then(Value::as_str)
                        .unwrap_or("已打开文件位置。");
                    s.notice = Some(msg.to_owned());
                } else {
                    s.error = Some(
                        value
                            .get("error")
                            .and_then(Value::as_str)
                            .unwrap_or("打开文件位置失败。")
                            .to_owned(),
                    );
                }
            },
        );
    }

    fn open_rename_file(&mut self, target: FileMenuTarget, tx: &mut Tx) {
        self.rename_edit.replace_text(&target.name);
        self.rename_target = Some(target);
        self.file_menu = None;
        tx.instant();
    }

    fn close_rename_modal(&mut self, tx: &mut Tx) {
        self.rename_target = None;
        tx.instant();
    }

    fn confirm_rename_file(&mut self, tx: &mut Tx) {
        let new_name = self.rename_edit.text.trim().to_owned();
        if new_name.is_empty() {
            self.error = Some("请输入新的文件名。".into());
            tx.instant();
            return;
        }
        let Some(target) = self.rename_target.take() else {
            return;
        };
        let payload = json!({"path": target.path, "new_name": new_name});
        self.spawn_job_with(
            "正在重命名文件…",
            false,
            move |base| post_json(&base, "/api/workspace/rename", &payload),
            |s, value| {
                let name = as_str(&value, "name");
                s.notice = Some(format!("已重命名为：{name}"));
                s.refresh_all();
            },
        );
        tx.instant();
    }

    fn open_delete_file(&mut self, target: FileMenuTarget, tx: &mut Tx) {
        self.delete_target = Some(target);
        self.file_menu = None;
        tx.instant();
    }

    fn close_delete_modal(&mut self, tx: &mut Tx) {
        self.delete_target = None;
        tx.instant();
    }

    fn confirm_delete_file(&mut self, tx: &mut Tx) {
        let Some(target) = self.delete_target.take() else {
            return;
        };
        let payload = json!({"path": target.path});
        self.spawn_job_with(
            "正在删除文件…",
            false,
            move |base| post_json(&base, "/api/workspace/delete", &payload),
            |s, value| {
                let name = as_str(&value, "name");
                s.notice = Some(format!("已删除文件：{name}"));
                s.refresh_all();
            },
        );
        tx.instant();
    }

    fn pick_processed_file(&mut self) {
        self.open_picker(PickerPurpose::Processed);
    }

    fn begin_inspect_processed(&mut self, path: PathBuf) {
        let Some(filename) = path
            .file_name()
            .and_then(|name| name.to_str())
            .map(str::to_owned)
        else {
            self.error = Some("无法读取文件名。".into());
            return;
        };
        self.processed = None;
        self.processed_run = None;
        let msg = format!("正在匹配脱敏记录 {filename}…");
        self.spawn_job(
            &msg,
            move |base| {
                let data =
                    std::fs::read(&path).map_err(|err| format!("读取文件失败：{err}"))?;
                post_bytes(&base, "/api/restore/processed/inspect", &filename, &data)
            },
            |s, value| {
                if let Some(out) = value.get("output_name").and_then(Value::as_str) {
                    s.processed_output.replace_text(out);
                }
                let first = value
                    .get("runs")
                    .and_then(Value::as_array)
                    .and_then(|runs| runs.first())
                    .map(|run| as_str(run, "id"))
                    .filter(|id| !id.is_empty());
                let count = value
                    .get("runs")
                    .and_then(Value::as_array)
                    .map(Vec::len)
                    .unwrap_or(0);
                s.processed_run = first;
                s.notice = Some(if count > 0 {
                    format!("已匹配到 {count} 条历史脱敏记录，请选择对应记录后开始还原。")
                } else {
                    "未匹配到历史脱敏记录，请确认文件来自本机脱敏副本或包含可还原标记。".into()
                });
                s.processed = Some(value);
            },
        );
    }

    fn begin_restore_processed(&mut self) {
        let Some(info) = self.processed.as_ref() else {
            self.error = Some("请先选择要还原的表格文件。".into());
            return;
        };
        let file_id = as_str(info, "file_id");
        let run_id = self
            .processed_run
            .clone()
            .or_else(|| {
                info.get("runs")
                    .and_then(Value::as_array)
                    .and_then(|runs| runs.first())
                    .map(|run| as_str(run, "id"))
            })
            .unwrap_or_default();
        if file_id.is_empty() || run_id.is_empty() {
            self.error = Some("请选择要匹配的脱敏原文件。".into());
            return;
        }
        let output_name = self.processed_output.text.trim().to_owned();
        let payload = json!({
            "file_id": file_id,
            "run_id": run_id,
            "output_name": output_name,
        });
        self.spawn_job(
            "正在按所选脱敏记录还原表格…",
            move |base| post_json(&base, "/api/restore/processed/apply", &payload),
            |s, value| {
                let path = as_str(&value, "saved_path");
                s.restore_result = Some(value);
                s.notice = Some(format!("还原完成：{path}"));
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
                    s.workspace
                        .replace_text(&windows_display_path(Path::new(ws)));
                }
                s.notice = Some("工作区已保存。".into());
                s.refresh_all();
            },
        );
    }
}

fn home_dir() -> PathBuf {
    #[cfg(target_os = "windows")]
    {
        if let Some(profile) = std::env::var_os("USERPROFILE") {
            return PathBuf::from(profile);
        }
        if let (Some(drive), Some(path)) = (
            std::env::var_os("HOMEDRIVE"),
            std::env::var_os("HOMEPATH"),
        ) {
            let mut joined = PathBuf::from(drive);
            joined.push(path);
            return joined;
        }
    }
    if let Some(home) = std::env::var_os("HOME") {
        return PathBuf::from(home);
    }
    PathBuf::from(if cfg!(target_os = "windows") { "C:\\" } else { "/" })
}

fn desktop_home_dir() -> PathBuf {
    if let Ok(raw) = std::env::var("MGIAUDIT_DESKTOP_HOME") {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    #[cfg(target_os = "windows")]
    {
        if let Some(appdata) = std::env::var_os("APPDATA") {
            return PathBuf::from(appdata).join("mgiaudit-desktop");
        }
        return home_dir()
            .join("AppData")
            .join("Roaming")
            .join("mgiaudit-desktop");
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Some(user) = windows_user_dir() {
            return user
                .join("AppData")
                .join("Roaming")
                .join("mgiaudit-desktop");
        }
        home_dir().join(".config").join("mgiaudit-desktop")
    }
}

#[cfg(not(target_os = "windows"))]
fn windows_path_from_mount(path: &Path) -> Option<String> {
    let mut comps = path.components();
    if !matches!(comps.next(), Some(Component::RootDir)) {
        return None;
    }
    match comps.next() {
        Some(Component::Normal(v)) if v == "mnt" => {}
        _ => return None,
    }
    let drive_os = match comps.next() {
        Some(Component::Normal(v)) => v,
        _ => return None,
    };
    let drive_str = drive_os.to_str()?;
    let mut chars = drive_str.chars();
    let letter = chars.next()?;
    if !letter.is_ascii_alphabetic() || chars.next().is_some() {
        return None;
    }
    let mut parts: Vec<String> = Vec::new();
    for comp in comps {
        match comp {
            Component::Normal(v) => parts.push(v.to_string_lossy().to_string()),
            _ => return None,
        }
    }
    let drive = letter.to_ascii_uppercase();
    if parts.is_empty() {
        Some(format!("{drive}:\\"))
    } else {
        Some(format!("{drive}:\\{}", parts.join("\\")))
    }
}

#[cfg(not(target_os = "windows"))]
fn windows_drive_root_of(path: &Path) -> Option<PathBuf> {
    let mut comps = path.components();
    if !matches!(comps.next(), Some(Component::RootDir)) {
        return None;
    }
    match comps.next() {
        Some(Component::Normal(v)) if v == "mnt" => {}
        _ => return None,
    }
    let drive_os = match comps.next() {
        Some(Component::Normal(v)) => v,
        _ => return None,
    };
    let drive_str = drive_os.to_str()?;
    let mut chars = drive_str.chars();
    let letter = chars.next()?;
    if !letter.is_ascii_alphabetic() || chars.next().is_some() {
        return None;
    }
    Some(PathBuf::from(format!(
        "/mnt/{}",
        letter.to_ascii_lowercase()
    )))
}

#[cfg(not(target_os = "windows"))]
fn parse_windows_drive_mounts(text: &str) -> Vec<(char, PathBuf)> {
    let mut out: Vec<(char, PathBuf)> = Vec::new();
    for line in text.lines() {
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.len() < 3 {
            continue;
        }
        let source = fields[0];
        let mountpoint = fields[1];
        let fstype = fields[2];
        let Some(rest) = mountpoint.strip_prefix("/mnt/") else {
            continue;
        };
        if rest.len() != 1 {
            continue;
        }
        let Some(letter) = rest.chars().next() else {
            continue;
        };
        if !letter.is_ascii_alphabetic() {
            continue;
        }
        let upper = letter.to_ascii_uppercase();
        // drvfs/9p sources look like `C:\134` (escaped `C:\`) or `C:`.
        let src = source.as_bytes();
        let source_is_drive = src.len() >= 2
            && src[0].eq_ignore_ascii_case(&(upper as u8))
            && src[1] == b':';
        if !source_is_drive || !matches!(fstype, "9p" | "drvfs" | "virtiofs") {
            continue;
        }
        out.push((upper, PathBuf::from(mountpoint)));
    }
    out.sort_by_key(|(letter, _)| *letter);
    out.dedup_by_key(|(letter, _)| *letter);
    out
}

#[cfg(not(target_os = "windows"))]
fn windows_drive_roots() -> Vec<(char, PathBuf)> {
    let mounts = std::fs::read_to_string("/proc/mounts").unwrap_or_default();
    parse_windows_drive_mounts(&mounts)
        .into_iter()
        .filter(|(_, path)| path.is_dir())
        .collect()
}

fn picker_dir_allowed(path: &Path) -> bool {
    #[cfg(target_os = "windows")]
    {
        let _ = path;
        true
    }
    #[cfg(not(target_os = "windows"))]
    {
        let drives = windows_drive_roots();
        if !drives.is_empty() {
            windows_drive_root_of(path)
                .is_some_and(|root| drives.iter().any(|(_, mounted)| mounted == &root))
        } else {
            true
        }
    }
}

fn windows_display_path(path: &Path) -> String {
    #[cfg(not(target_os = "windows"))]
    {
        if let Some(win) = windows_path_from_mount(path) {
            return win;
        }
    }
    path.to_string_lossy().to_string()
}

#[cfg(not(target_os = "windows"))]
fn windows_users_root() -> Option<PathBuf> {
    windows_drive_roots()
        .into_iter()
        .map(|(_, root)| root.join("Users"))
        .find(|users| users.is_dir())
}

#[cfg(target_os = "windows")]
fn windows_user_dir() -> Option<PathBuf> {
    let profile = std::env::var_os("USERPROFILE").map(PathBuf::from)?;
    profile.is_dir().then_some(profile)
}

#[cfg(not(target_os = "windows"))]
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

fn default_workspace_dir() -> PathBuf {
    #[cfg(target_os = "windows")]
    {
        return home_dir().join("Documents").join("mgiaudit");
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Some(user) = windows_user_dir() {
            let docs = user.join("Documents");
            let onedrive_docs = user.join("OneDrive").join("Documents");
            let base = if docs.is_dir() {
                docs
            } else if onedrive_docs.is_dir() {
                onedrive_docs
            } else {
                docs
            };
            return base.join("mgiaudit");
        }
        home_dir().join("mgiaudit-workspace")
    }
}

fn drive_shortcut_label(letter: char) -> String {
    if ui_language_en() {
        format!("{letter} drive")
    } else {
        format!("{letter} 盘")
    }
}

fn windows_drive_shortcuts() -> Vec<(String, PathBuf)> {
    let mut out = Vec::new();
    #[cfg(target_os = "windows")]
    {
        for code in b'A'..=b'Z' {
            let letter = code as char;
            let path = PathBuf::from(format!("{letter}:\\"));
            if path.is_dir() {
                out.push((drive_shortcut_label(letter), path));
            }
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        // Only drives actually mounted from Windows (drvfs/9p) are listed.
        for (letter, path) in windows_drive_roots() {
            out.push((drive_shortcut_label(letter), path));
        }
    }
    out
}

fn default_picker_dir() -> PathBuf {
    if let Ok(raw) = std::env::var("MGIAUDIT_PICKER_DIR") {
        let path = normalize_picker_path(Path::new(raw.trim()));
        if path.is_dir() && picker_dir_allowed(&path) {
            return path;
        }
    }
    if let Some(user) = windows_user_dir() {
        if user.is_dir() {
            return user;
        }
    }
    if let Some((_, drive)) = windows_drive_shortcuts().into_iter().next() {
        return drive;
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
    #[cfg(target_os = "windows")]
    {
        let bytes = text.as_bytes();
        if bytes.len() == 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
            text = format!("{}:\\", (bytes[0] as char).to_ascii_uppercase());
        } else if text == "~" {
            text = home_dir().to_string_lossy().to_string();
        } else if let Some(rest) = text
            .strip_prefix("~/")
            .or_else(|| text.strip_prefix("~\\"))
        {
            text = home_dir().join(rest).to_string_lossy().to_string();
        }
        let path = PathBuf::from(text.replace('/', "\\"));
        return if path.is_absolute() {
            path
        } else {
            home_dir().join(path)
        };
    }
    #[cfg(not(target_os = "windows"))]
    {
        // WSL: 支持直接粘贴 Windows 路径 C:\Users\... -> /mnt/c/Users/...
        let bytes = text.as_bytes();
        if bytes.len() >= 2
            && bytes[0].is_ascii_alphabetic()
            && bytes[1] == b':'
            && (bytes.len() == 2 || bytes[2] == b'\\' || bytes[2] == b'/')
        {
            let drive = (bytes[0] as char).to_ascii_lowercase();
            let rest = if bytes.len() > 3 {
                text[3..].replace('\\', "/")
            } else {
                String::new()
            };
            let rest = rest.trim_matches('/');
            text = if rest.is_empty() {
                format!("/mnt/{drive}")
            } else {
                format!("/mnt/{drive}/{rest}")
            };
        } else if text == "~" {
            text = windows_user_dir()
                .unwrap_or_else(home_dir)
                .to_string_lossy()
                .to_string();
        } else if let Some(rest) = text.strip_prefix("~/") {
            text = windows_user_dir()
                .unwrap_or_else(home_dir)
                .join(rest)
                .to_string_lossy()
                .to_string();
        }
        let path = PathBuf::from(text);
        if path.is_absolute() {
            path
        } else {
            windows_user_dir().unwrap_or_else(home_dir).join(path)
        }
    }
}

fn is_suggestion_file(path: &Path) -> bool {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    matches!(ext.as_str(), "xlsx" | "xls" | "csv" | "txt" | "docx" | "pdf")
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

fn picker_name_matches(name: &str, query: &str) -> bool {
    let query = query.trim().to_lowercase();
    if query.is_empty() {
        return true;
    }
    let name = name.to_lowercase();
    query.split_whitespace().all(|token| name.contains(token))
}

fn read_picker_entries(dir: &Path, purpose: PickerPurpose) -> Result<Vec<PickerEntry>, String> {
    let read = std::fs::read_dir(dir).map_err(|err| format!("无法读取目录：{err}"))?;
    let mut entries = Vec::new();
    for item in read.flatten() {
        let path = item.path();
        let name = item.file_name().to_string_lossy().to_string();
        if name.starts_with('.') {
            continue;
        }
        // Follow symlinks so linked folders/files are browsable just like local entries.
        let Ok(meta) = std::fs::metadata(&path) else {
            continue;
        };
        let is_dir = meta.is_dir();
        // Folder selection still lists files for context (non-selectable);
        // file pickers filter non-directories by their purpose.
        if purpose != PickerPurpose::Folder && !is_dir && !purpose.accepts(&path) {
            continue;
        }
        let size = if is_dir { 0 } else { meta.len() };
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
    Ok(entries)
}

// ---------------------------------------------------------------------------
// Task composer suggestions (@ file references and / commands)
// ---------------------------------------------------------------------------

const TASK_COMMANDS: &[(&str, &str)] = &[
    ("/mask", "打开脱敏页，选择 Excel / Word / PDF"),
    ("/restore", "打开还原页，从本机 vault 还原"),
    ("/analyze", "用当前模型基于文件回答问题"),
    ("/files", "打开下载页，查看生成文件"),
    ("/policy", "打开脱敏页调整逐列策略"),
    ("/audit", "打开设置中的脱敏与还原日志"),
    ("/model", "打开设置配置模型 API 连接"),
    ("/workspace", "打开设置中的本地工作区"),
    ("/prefs", "打开偏好设置：语言、主题、缩放与会话输入"),
    ("/skill", "使用技能：/skill <id> <问题>（reconcile/anomaly/audit-review/summary-report/field-check）"),
    ("/compact", "压缩当前会话上下文（本地摘要，仅保留用户主题）"),
    ("/context", "查看上一轮上下文用量（历史条数/字符预算/压缩）"),
    ("/clear", "清空当前输入与已添加文件"),
    ("/help", "查看 @ 与 / 使用帮助"),
];

fn task_command_desc(cmd: &'static str) -> &'static str {
    match cmd {
        "/mask" => tr("打开脱敏页，选择 Excel / Word / PDF", "Open Mask to choose Excel / Word / PDF"),
        "/restore" => tr("打开还原页，从本机 vault 还原", "Open Restore to restore from the local vault"),
        "/analyze" => tr(
            "用当前模型基于文件回答问题",
            "Answer from the current file",
        ),
        "/files" => tr("打开下载页，查看生成文件", "Open Downloads to view generated files"),
        "/policy" => tr("打开脱敏页调整逐列策略", "Open Mask to adjust per-column policy"),
        "/audit" => tr("打开设置中的脱敏与还原日志", "Open the mask & restore log in Settings"),
        "/model" => tr("打开设置配置模型 API 连接", "Open LLM API settings"),
        "/workspace" => tr("打开设置中的本地工作区", "Open Workspace settings"),
        "/prefs" => tr(
            "打开偏好设置：语言、主题、缩放与会话输入",
            "Open Preferences: language, theme, zoom and composer options",
        ),
        "/skill" => tr(
            "使用技能：/skill <id> <问题>（reconcile/anomaly/audit-review/summary-report/field-check）",
            "Use a skill: /skill <id> <question> (reconcile/anomaly/audit-review/summary-report/field-check)",
        ),
        "/compact" => tr(
            "压缩当前会话上下文（本地摘要，仅保留用户主题）",
            "Compact the current session context (local user-topic summary)",
        ),
        "/context" => tr(
            "查看上一轮上下文用量（历史条数/字符预算/压缩）",
            "Show the last turn's context usage (history, budget, compaction)",
        ),
        "/clear" => tr("清空当前输入与已添加文件", "Start a new session"),
        "/help" => tr("查看 @ 与 / 使用帮助", "Show @ file and / command help"),
        _ => "",
    }
}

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
                let _ = desc;
                out.push(SuggestionItem {
                    key: format!("suggest-cmd-{}", name),
                    title: (*cmd).to_owned(),
                    detail: task_command_desc(cmd).to_owned(),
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
            // 仅列出当前工作目录（本地工作区根目录）中的文件，不扫描 Windows
            // 下载 / 桌面 / 文档等其它目录。
            let workspace_root = s.settings["workspace"]["root"]
                .as_str()
                .map(PathBuf::from)
                .or_else(|| {
                    s.settings["workspace_dir"]
                        .as_str()
                        .map(PathBuf::from)
                })
                .unwrap_or_else(default_workspace_dir);
            for (name, path, size) in list_local_suggestions(&workspace_root, query, 8) {
                let rel = name.clone();
                out.push(SuggestionItem {
                    key: format!("suggest-file-{}", out.len()),
                    title: name.clone(),
                    detail: format!(
                        "{} · {}",
                        tr("当前工作目录", "Working directory"),
                        format_file_size(size)
                    ),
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
        // The input accessor also runs for caret/selection syncs (e.g. arrow keys used to
        // navigate the suggestion popup), so only reset the active row when the text itself
        // changed.
        if self.task_popup_text != self.task_question.text {
            self.task_popup_text = self.task_question.text.clone();
            self.task_popup_index = 0;
            self.task_popup_dismissed.clear();
        }
        &mut self.task_question
    }

    fn open_top_page(&mut self, page: Page, tx: &mut Tx) {
        if page == Page::Settings && self.page != Page::Settings {
            self.settings_section = SettingsSection::Appearance;
        }
        self.page = page;
        self.app_menu_open = false;
        self.palette_open = false;
        tx.color_motion(Spring::new(0.18, 0.0));
        tx.motion(Spring::new(0.24, 0.0));
    }

    fn open_palette(&mut self, tx: &mut Tx) {
        self.app_menu_open = false;
        self.palette_open = true;
        self.palette_index = 0;
        self.palette_popup_text.clear();
        self.palette_query.replace_text("");
        tx.focus("palette-input", false);
        tx.instant();
    }

    fn close_palette(&mut self) {
        self.palette_open = false;
        self.palette_index = 0;
        self.palette_popup_text.clear();
        self.palette_query.replace_text("");
    }

    fn palette_edit_changed(&mut self) -> &mut TextEdit {
        // Like the task suggestions popup, arrow-key selection syncs the
        // caret and triggers this accessor; only reset when text changed.
        if self.palette_popup_text != self.palette_query.text {
            self.palette_popup_text = self.palette_query.text.clone();
            self.palette_index = 0;
        }
        &mut self.palette_query
    }

    fn close_app_menu(&mut self) {
        self.app_menu_open = false;
    }

    fn run_palette_action(&mut self, action: PaletteAction, tx: &mut Tx) {
        if matches!(action, PaletteAction::OpenPalette) {
            self.app_menu_open = false;
            self.palette_open = true;
            self.palette_query.replace_text("");
            tx.instant();
            return;
        }
        self.palette_open = false;
        self.app_menu_open = false;
        match action {
            PaletteAction::OpenPalette => {}
            PaletteAction::NewSession => self.start_new_session(tx),
            PaletteAction::Goto(page) => self.open_top_page(page, tx),
            PaletteAction::GotoSettings(section) => {
                self.page = Page::Settings;
                self.settings_section = section;
                tx.color_motion(Spring::new(0.18, 0.0));
                tx.motion(Spring::new(0.24, 0.0));
            }
            PaletteAction::ToggleSidebar => {
                self.toggle_sidebar();
                tx.color_motion(Spring::new(0.2, 0.0));
            }
            PaletteAction::CycleTheme => {
                self.pref_theme = match self.pref_theme.as_str() {
                    "opencode" => "light".to_owned(),
                    "light" => "everforest".to_owned(),
                    _ => "opencode".to_owned(),
                };
                self.save_preferences();
            }
            PaletteAction::Refresh => self.refresh_all(),
            PaletteAction::Help => {
                self.page = Page::Task;
                self.help_modal = true;
                tx.instant();
            }
        }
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
                self.settings_section = SettingsSection::Audit;
                self.notice = None;
            }
            "/model" => {
                self.page = Page::Settings;
                self.settings_section = SettingsSection::Api;
                self.notice = None;
            }
            "/workspace" => {
                self.page = Page::Settings;
                self.settings_section = SettingsSection::Workspace;
                self.notice = None;
            }
            "/prefs" => {
                self.page = Page::Settings;
                self.settings_section = SettingsSection::Appearance;
                self.notice = None;
            }
            "/analyze" => {
                if self.task_question.text.trim().is_empty() {
                    self.notice = Some(
                        tr(
                            "请输入问题，然后点击“发送”。",
                            "Type a question, then press Send.",
                        )
                        .into(),
                    );
                } else {
                    self.begin_agent();
                }
            }
            "/skill" => {
                self.task_question.replace_text("/skill ");
                self.task_question.focus = "/skill ".len();
                self.task_question.anchor = "/skill ".len();
                self.notice = Some(
                    tr(
                        "输入技能 ID 与问题，例如 /skill reconcile 核对两张表；可用技能：reconcile / anomaly / audit-review / summary-report / field-check。",
                        "Type a skill id and question, e.g. /skill reconcile compare two tables. Skills: reconcile / anomaly / audit-review / summary-report / field-check.",
                    )
                    .into(),
                );
            }
            "/compact" => {
                if let Some(sid) = self.current_session_id.clone() {
                    let payload = json!({"id": sid});
                    self.spawn_job(
                        tr("正在压缩当前会话上下文…", "Compacting session context…"),
                        move |base| post_json(&base, "/api/sessions/compact", &payload),
                        |s, value| {
                            let topics = value["compacted"]["topics"].as_u64().unwrap_or(0);
                            s.notice = Some(if ui_language_en() {
                                format!(
                                    "Context compacted locally ({topics} user topics retained in summary)."
                                )
                            } else {
                                format!(
                                    "已压缩当前上下文（本地摘要，保留 {topics} 个用户主题）。"
                                )
                            });
                        },
                    );
                } else {
                    self.notice = Some(
                        tr(
                            "当前没有可压缩的会话。",
                            "There is no session context to compact yet.",
                        )
                        .into(),
                    );
                }
            }
            "/context" => {
                self.notice = Some(harness_context_notice(self.last_harness_context.as_ref()));
            }
            "/clear" => {
                self.start_new_session(tx);
                self.notice = Some(tr("已开始新会话。", "Started a new session.").into());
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
                        self.notice = Some(if ui_language_en() {
                            format!("Referenced workspace file {name}.")
                        } else {
                            format!("已引用工作区文件 {name}。")
                        });
                    } else if path.is_file() {
                        self.begin_upload_task(path);
                    } else {
                        self.error = Some(if ui_language_en() {
                        format!("File not found: {}", windows_display_path(&path))
                    } else {
                        format!("文件不存在：{}", windows_display_path(&path))
                    });
                    }
                } else if matches!(ext.as_str(), "docx" | "pdf") {
                    self.page = Page::Mask;
                    if path.is_file() {
                        self.begin_inspect_doc(path);
                    } else if let Some(rel) = workspace_rel {
                        let root = self.settings["workspace"]["root"]
                            .as_str()
                            .map(PathBuf::from)
                            .unwrap_or_else(default_workspace_dir);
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

fn is_mgiaudit_root(dir: &Path) -> bool {
    let has_repo_layout =
        dir.join("pyproject.toml").is_file() && dir.join("src").join("mgiaudit").is_dir();
    let has_launcher = dir.join("mgiaudit-desktop").is_file() && dir.join(".venv").is_dir();
    has_repo_layout || has_launcher
}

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
        if is_mgiaudit_root(&dir) {
            return dir;
        }
        if !dir.pop() {
            break;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for ancestor in exe.ancestors() {
            if is_mgiaudit_root(ancestor) {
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
    #[cfg(target_os = "windows")]
    let venv_python = root.join(".venv").join("Scripts").join("python.exe");
    #[cfg(not(target_os = "windows"))]
    let venv_python = root.join(".venv").join("bin").join("python");
    let python = if venv_python.is_file() {
        venv_python.to_string_lossy().to_string()
    } else {
        std::env::var("MGIAUDIT_PYTHON").unwrap_or_else(|_| {
            if cfg!(target_os = "windows") {
                "python".into()
            } else {
                "python3".into()
            }
        })
    };
    let mut command = Command::new(&python);
    command
        .current_dir(&root)
        .args(["-m", "mgiaudit.desktop", "--no-window"]);
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
    }
    let output = command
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
    let home = desktop_home_dir();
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

fn parse_manual_seal_boxes(raw: &str) -> Result<Vec<Value>, String> {
    let mut out = Vec::new();
    for (index, part) in raw
        .split(';')
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .enumerate()
    {
        let parts: Vec<&str> = part
            .split(|ch| ch == ',' || ch == '，')
            .map(str::trim)
            .filter(|item| !item.is_empty())
            .collect();
        if parts.len() != 5 {
            return Err(format!(
                "手动印章框第 {} 条格式不正确，应为：页码,x0,y0,x1,y1（用 ; 分隔多条）。",
                index + 1
            ));
        }
        let nums: Vec<f64> = parts
            .iter()
            .map(|item| item.parse::<f64>())
            .collect::<Result<_, _>>()
            .map_err(|_| format!("手动印章框第 {} 条包含无效数字。", index + 1))?;
        if nums.iter().any(|value| !value.is_finite()) {
            return Err(format!("手动印章框第 {} 条包含非有限数字。", index + 1));
        }
        let page = nums[0];
        if page < 1.0 || page.fract() != 0.0 {
            return Err(format!("手动印章框第 {} 条页码必须是 >=1 的整数。", index + 1));
        }
        if nums[1] >= nums[3] || nums[2] >= nums[4] {
            return Err(format!(
                "手动印章框第 {} 条需满足 x1>x0 且 y1>y0。",
                index + 1
            ));
        }
        out.push(json!({
            "page": page as u64,
            "bbox": [nums[1], nums[2], nums[3], nums[4]],
        }));
    }
    Ok(out)
}

fn kind_label(kind: &str) -> &'static str {
    match kind {
        "token" => tr("一致性 Token", "Consistent token"),
        "text_redact" => tr("文本内嵌替换", "Inline text redact"),
        "affine" => tr("数值仿射", "Affine numeric"),
        "scale" => tr("比例缩放", "Scaled numeric"),
        "date_shift" => tr("日期平移", "Date shift"),
        "keep" => tr("保留原值", "Keep original"),
        _ => tr("未知策略", "Unknown policy"),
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

const SIDEBAR_W: f32 = 278.0;
const SIDEBAR_COLLAPSED_W: f32 = 58.0;
const TITLEBAR_H: f32 = 44.0;

fn wordmark_pin_el(s: &State, _o: Pal) -> El {
    let colors = wordmark::WmColors::everforest();
    let board = s.wm_board.clone();
    el().key("landing-wordmark")
        .role("button")
        .label("MGIAUDIT 标志：点击或拖动摇动点阵，悬停时眼睛会探出")
        .focusable(true)
        .hit()
        .cursor(Cursor::Pointer)
        .w_full()
        .max_w(660.0)
        .h(120.0)
        .mb(30.0)
        .on_hover_change(|s: &mut State, inside, tx: &mut Tx| {
            let now = tx.clock();
            {
                let mut b = s.wm_board.borrow_mut();
                if inside {
                    b.pointer_enter(now);
                } else {
                    b.pointer_leave(now);
                }
            }
            s.wm_rev.bump();
            tx.wake_after(Duration::ZERO);
        })
        .on_pointer_move_local(|s: &mut State, e, tx: &mut Tx| {
            let now = tx.clock();
            s.wm_board
                .borrow_mut()
                .pointer_move(f64::from(e.x), f64::from(e.y), now);
            s.wm_rev.bump();
            tx.wake_after(Duration::ZERO);
        })
        .on_drag(|s: &mut State, d, tx: &mut Tx| {
            let now = tx.clock();
            {
                let mut b = s.wm_board.borrow_mut();
                match d.phase {
                    Phase::Down => b.pointer_down(f64::from(d.x), f64::from(d.y), now),
                    Phase::Move => b.pointer_drag(f64::from(d.x), f64::from(d.y), now),
                    Phase::Up => b.pointer_up(now),
                }
            }
            s.wm_rev.bump();
            tx.wake_after(Duration::ZERO);
        })
        .on_key(|s: &mut State, ev: &KeyEvent, tx: &mut Tx| {
            let press =
                matches!(ev.key, Key::Enter) || matches!(&ev.key, Key::Text(t) if t == " ");
            if press {
                let now = tx.clock();
                s.wm_board.borrow_mut().knock_center(now);
                s.wm_rev.bump();
                tx.wake_after(Duration::ZERO);
            }
            press
        })
        .child(
            canvas_with_live(&s.wm_rev, move |[w, h], _scale, shape| {
                board.borrow_mut().draw_sized(w, h, shape, &colors)
            })
            .key("landing-wordmark-canvas")
            .w_full()
            .h_full()
            .a11y_hidden(),
        )
}

fn wordmark_static_el(o: Pal) -> El {
    let face = o.muted;
    let counter = o.faint.alpha(0.35);
    canvas_with(move |[w, h], _scale| wordmark::flat_shape(w, h, face, counter))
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
    match ui_theme() {
        // Everforest Dark (mgiaudit origin theme, kept as an option).
        0 => {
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
        // Neutral light theme (OpenCode Rune light-like).
        2 => {
            let ink = Color::srgb(0x1f1f1f);
            Pal {
                root: Color::srgb(0xf1f1f1),
                panel: Color::srgb(0xffffff),
                surface: Color::srgb(0xf8f8f8),
                layer2: Color::srgb(0xeeeeee),
                input: Color::srgb(0xf6f6f6),
                border: ink.alpha(0.13),
                border_weak: ink.alpha(0.075),
                text: ink,
                fg_soft: Color::srgb(0x3d3d3d),
                muted: Color::srgb(0x676767),
                faint: Color::srgb(0x8f8f8f),
                accent: Color::srgb(0x3f7d5a),
                accent_hover: Color::srgb(0x4b9069),
                accent_ink: Color::srgb(0xffffff),
                hover: Color::srgb(0xf0f0f0),
                pick_hover: Color::srgb(0xe6e6e6),
                success: Color::srgb(0x3f7d5a),
                danger: Color::srgb(0xc14b45),
            }
        }
        // Default: neutral OpenCode Rune-style dark shell with mgiaudit green accent.
        _ => {
            let ink = Color::srgb(0xededed);
            Pal {
                root: Color::srgb(0x151515),
                panel: Color::srgb(0x1c1c1c),
                surface: Color::srgb(0x242424),
                layer2: Color::srgb(0x2f2f2f),
                input: Color::srgb(0x202020),
                border: ink.alpha(0.12),
                border_weak: ink.alpha(0.07),
                text: ink,
                fg_soft: Color::srgb(0xd2d2d2),
                muted: Color::srgb(0x9c9c9c),
                faint: Color::srgb(0x707070),
                accent: Color::srgb(0xa7c080),
                accent_hover: Color::srgb(0xb9cf98),
                accent_ink: Color::srgb(0x141814),
                hover: Color::srgb(0x292929),
                pick_hover: Color::srgb(0x333333),
                success: Color::srgb(0xa7c080),
                danger: Color::srgb(0xe06c75),
            }
        }
    }
}

static UI_FONT_SCALE_BITS: AtomicU32 = AtomicU32::new(0x3f800000);
static UI_FONT_MONO: AtomicBool = AtomicBool::new(false);
static UI_THEME: AtomicU8 = AtomicU8::new(1);
static UI_LANGUAGE_EN: AtomicBool = AtomicBool::new(false);
static UI_ZOOM_BITS: AtomicU32 = AtomicU32::new(0x3f800000);
static UI_SEND_ENTER_NEWLINE: AtomicBool = AtomicBool::new(false);
static UI_COMPOSER_MAX_LINES: AtomicUsize = AtomicUsize::new(COMPOSER_MAX_LINES);
static UI_HISTORY_ENABLED: AtomicBool = AtomicBool::new(true);
static UI_QUEUE_ENABLED: AtomicBool = AtomicBool::new(true);
static UI_RESTORE_FAILED_DRAFT: AtomicBool = AtomicBool::new(true);
static UI_PREVIEW_ROWS: AtomicUsize = AtomicUsize::new(6);

fn ui_theme() -> u8 {
    UI_THEME.load(Ordering::Relaxed)
}

fn ui_dark() -> bool {
    ui_theme() != 2
}

fn ui_language_en() -> bool {
    UI_LANGUAGE_EN.load(Ordering::Relaxed)
}

fn tr(zh: &'static str, en: &'static str) -> &'static str {
    if ui_language_en() { en } else { zh }
}

fn harness_preset_label(value: &str) -> &'static str {
    match value {
        "data_analyst" => tr("数据分析", "Data analyst"),
        "concise" => tr("简洁", "Concise"),
        "audit_review" => tr("审计复核", "Audit review"),
        "custom" => tr("自定义", "Custom"),
        _ => tr("标准", "Balanced"),
    }
}

fn harness_preset_defaults(value: &str) -> (&'static str, &'static str, &'static str, &'static str) {
    match value {
        "data_analyst" => ("standard", "preferred", "hybrid", "recommended"),
        "concise" => ("concise", "optional", "hybrid", "off"),
        "audit_review" => ("detailed", "preferred", "strict", "required"),
        "custom" => ("standard", "optional", "hybrid", "off"),
        _ => ("standard", "optional", "hybrid", "off"),
    }
}

fn harness_effort_hint(value: &str) -> &'static str {
    match value {
        "data_analyst" | "audit_review" => tr("高", "High"),
        "concise" => tr("低", "Low"),
        _ => tr("中", "Medium"),
    }
}

fn harness_style_label(value: &str) -> &'static str {
    match value {
        "concise" => tr("简洁", "Concise"),
        "detailed" => tr("详细", "Detailed"),
        _ => tr("标准", "Standard"),
    }
}

fn harness_policy_label(value: &str) -> &'static str {
    match value {
        "required" => tr("必须添加文件", "File required"),
        "preferred" => tr("优先使用文件", "Prefer file"),
        _ => tr("可选", "Optional"),
    }
}

fn harness_general_label(value: &str) -> &'static str {
    match value {
        "strict" => tr("通用知识·严谨", "General·Strict"),
        "open" => tr("通用知识·开放", "General·Open"),
        _ => tr("通用知识·混合", "General·Hybrid"),
    }
}

fn harness_citation_label(value: &str) -> &'static str {
    match value {
        "required" => tr("引用·必须", "Citations·Required"),
        "recommended" => tr("引用·建议", "Citations·Recommended"),
        _ => tr("引用·关闭", "Citations·Off"),
    }
}

fn harness_tool_effect_label(value: &str) -> &'static str {
    match value {
        "allow" => tr("允许", "Allow"),
        "ask" => tr("需确认", "Ask"),
        _ => tr("禁止", "Deny"),
    }
}

fn harness_summary_value(value: &Value) -> String {
    let preset = value["preset"].as_str().unwrap_or("balanced");
    let style = value["style"].as_str().unwrap_or("standard");
    let policy = value["file_policy"].as_str().unwrap_or("optional");
    let general = value["general_knowledge"].as_str().unwrap_or("hybrid");
    let citation = value["citation_mode"].as_str().unwrap_or("off");
    let mut out = format!(
        "{} · {} · {}",
        harness_preset_label(preset),
        harness_style_label(style),
        harness_policy_label(policy)
    );
    if citation != "off" {
        out.push_str(" · ");
        out.push_str(harness_citation_label(citation));
    }
    if general != "hybrid" {
        out.push_str(" · ");
        out.push_str(harness_general_label(general));
    }
    out
}

fn harness_policy_key(value: &Value) -> String {
    let source = value["sources"]
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(",")
        })
        .unwrap_or_default();
    let skills = value["skills"]
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(",")
        })
        .unwrap_or_default();
    let ws = value["workspace_instructions_sources"]
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(",")
        })
        .unwrap_or_default();
    let config_hash = value["config_hash"].as_str().unwrap_or("");
    format!(
        "{}|{}|{}|{}|{}|{}|{}|{}",
        config_hash,
        value["preset"].as_str().unwrap_or(""),
        value["style"].as_str().unwrap_or(""),
        value["file_policy"].as_str().unwrap_or(""),
        value["general_knowledge"].as_str().unwrap_or(""),
        value["citation_mode"].as_str().unwrap_or(""),
        skills,
        format!("{source}|{ws}")
    )
}

fn harness_context_notice(ctx: Option<&Value>) -> String {
    let Some(ctx) = ctx else {
        return tr(
            "暂无上下文用量；发送一条消息后可查看上一轮统计。",
            "No context usage yet; send a message to inspect the last turn.",
        )
        .to_owned();
    };
    let used_msgs = ctx["used_messages"].as_u64().unwrap_or(0);
    let limit = ctx["limit"].as_u64().unwrap_or(0);
    let used_chars = ctx["used_chars"].as_u64().unwrap_or(0);
    let budget = ctx["budget_chars"].as_u64().unwrap_or(0);
    let truncated = ctx["truncated"].as_bool().unwrap_or(false);
    let compacted = ctx["compacted"].as_bool().unwrap_or(false);
    let summarized = ctx["summary_included"].as_bool().unwrap_or(false);
    let skills = ctx["skills"]
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(", ")
        })
        .unwrap_or_default();
    let mut out = if ui_language_en() {
        format!(
            "Last context: history {used_msgs}/{limit} messages · {used_chars}/{budget} chars · {} · {} · {}",
            if truncated { "truncated" } else { "complete" },
            if compacted { "compacted" } else { "not compacted" },
            if summarized { "local summary included" } else { "no summary" }
        )
    } else {
        format!(
            "上一轮上下文：历史 {used_msgs}/{limit} 条 · {used_chars}/{budget} 字 · {} · {} · {}",
            if truncated { "已截断" } else { "完整" },
            if compacted { "已压缩" } else { "未压缩" },
            if summarized { "含本地摘要" } else { "无摘要" }
        )
    };
    if !skills.is_empty() {
        let suffix = if ui_language_en() {
            format!(" · skills: {skills}")
        } else {
            format!(" · 技能：{skills}")
        };
        out.push_str(&suffix);
    }
    out
}

fn ui_zoom() -> f32 {
    f32::from_bits(UI_ZOOM_BITS.load(Ordering::Relaxed)).clamp(0.8, 1.5)
}

fn ui_return_inserts_newline() -> bool {
    UI_SEND_ENTER_NEWLINE.load(Ordering::Relaxed)
}

fn ui_composer_max_lines() -> usize {
    UI_COMPOSER_MAX_LINES
        .load(Ordering::Relaxed)
        .clamp(COMPOSER_MIN_LINES, 16)
}

fn ui_history_enabled() -> bool {
    UI_HISTORY_ENABLED.load(Ordering::Relaxed)
}

fn ui_queue_enabled() -> bool {
    UI_QUEUE_ENABLED.load(Ordering::Relaxed)
}

fn ui_restore_failed_draft() -> bool {
    UI_RESTORE_FAILED_DRAFT.load(Ordering::Relaxed)
}

fn ui_preview_rows() -> usize {
    UI_PREVIEW_ROWS.load(Ordering::Relaxed).clamp(2, 20)
}

fn ui_font_scale() -> f32 {
    f32::from_bits(UI_FONT_SCALE_BITS.load(Ordering::Relaxed)).clamp(0.85, 1.55)
}

fn ui_style(size: f32, weight: f32, line_height: f32, force_mono: bool) -> TextStyle {
    let scale = ui_font_scale();
    let style = TextStyle::new(size * scale, weight).lh(line_height * scale);
    if force_mono || UI_FONT_MONO.load(Ordering::Relaxed) {
        style.mono()
    } else {
        style
    }
}

fn apply_ui_preferences(settings: &Value) {
    let ui = &settings["ui"];
    let size = ui["font_size"].as_f64().unwrap_or(13.5).clamp(11.0, 20.0) as f32;
    let scale = (size / 13.5).clamp(0.85, 1.55);
    UI_FONT_SCALE_BITS.store(scale.to_bits(), Ordering::Relaxed);
    let mono = ui["font_family"].as_str() == Some("mono");
    UI_FONT_MONO.store(mono, Ordering::Relaxed);

    let prefs = &settings["preferences"];
    let language = prefs["language"].as_str().unwrap_or("zh");
    UI_LANGUAGE_EN.store(language == "en", Ordering::Relaxed);
    let theme = prefs["theme"].as_str().unwrap_or("opencode");
    UI_THEME.store(
        match theme {
            "everforest" => 0,
            "light" => 2,
            _ => 1,
        },
        Ordering::Relaxed,
    );
    let zoom = prefs["zoom"].as_f64().unwrap_or(1.0).clamp(0.8, 1.5) as f32;
    UI_ZOOM_BITS.store(zoom.to_bits(), Ordering::Relaxed);
    let send_newline = prefs["send_shortcut"].as_str() == Some("ctrl_enter");
    UI_SEND_ENTER_NEWLINE.store(send_newline, Ordering::Relaxed);
    let max_lines = prefs["composer_max_lines"]
        .as_u64()
        .unwrap_or(COMPOSER_MAX_LINES as u64)
        .clamp(COMPOSER_MIN_LINES as u64, 16) as usize;
    UI_COMPOSER_MAX_LINES.store(max_lines, Ordering::Relaxed);
    UI_HISTORY_ENABLED.store(
        prefs["history_enabled"].as_bool().unwrap_or(true),
        Ordering::Relaxed,
    );
    UI_QUEUE_ENABLED.store(
        prefs["queue_enabled"].as_bool().unwrap_or(true),
        Ordering::Relaxed,
    );
    UI_RESTORE_FAILED_DRAFT.store(
        prefs["restore_failed_draft"].as_bool().unwrap_or(true),
        Ordering::Relaxed,
    );
    let rows = prefs["preview_rows"]
        .as_u64()
        .unwrap_or(6)
        .clamp(2, 20) as usize;
    UI_PREVIEW_ROWS.store(rows, Ordering::Relaxed);
}

fn f_body() -> TextStyle {
    ui_style(13.5, 400.0, 20.0, false)
}

fn f_label() -> TextStyle {
    ui_style(13.0, 500.0, 18.0, false)
}

fn f_small() -> TextStyle {
    ui_style(12.0, 400.0, 16.0, false)
}

fn f_title() -> TextStyle {
    ui_style(14.5, 600.0, 21.0, false)
}

fn f_heading() -> TextStyle {
    ui_style(21.0, 600.0, 29.0, false)
}

fn f_mono() -> TextStyle {
    ui_style(12.0, 400.0, 19.0, true)
}

fn f_input() -> TextStyle {
    ui_style(15.0, 400.0, 22.0, false)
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
                        ui_style(13.5, 600.0, 18.0, false)
                    } else {
                        f_label()
                    })
                    .color(ink),
            )
    } else {
        row().child(
            text(label.clone())
                .font(if primary {
                    ui_style(13.5, 600.0, 18.0, false)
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

fn ui_danger_button(
    key: impl Into<String>,
    label: impl Into<String>,
    glyph: Option<&'static Icon>,
    disabled: bool,
    o: Pal,
) -> El {
    let key = key.into();
    let label = label.into();
    let ink = Color::WHITE;
    let content = if let Some(glyph) = glyph {
        row()
            .gap(7.0)
            .center_y()
            .child(icon(glyph, 15.0).color(ink))
            .child(text(label.clone()).font(f_label()).color(ink))
    } else {
        row().child(text(label.clone()).font(f_label()).color(ink))
    };
    el().key(key)
        .role("button")
        .label(label)
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .disabled(disabled)
        .h(34.0)
        .px(14.0)
        .center()
        .radius(9.0)
        .fill(o.danger)
        .opacity(if disabled { 0.55 } else { 1.0 })
        .hover_fill(o.danger.brightness(1.12))
        .press_fill(o.danger.brightness(0.88))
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
    let dark = ui_dark();
    let hover = if dark {
        Color::WHITE.alpha(0.09)
    } else {
        Color::BLACK.alpha(0.08)
    };
    let press = if dark {
        Color::WHITE.alpha(0.15)
    } else {
        Color::BLACK.alpha(0.14)
    };
    let ink = if dark {
        Color::srgb(0xe4e4e4)
    } else {
        Color::srgb(0x30343b)
    };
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
            hover
        })
        .press_fill(if close {
            Color::srgb(0xb32a1c)
        } else {
            press
        })
        .no_window_drag()
        .child(icon(glyph, 15.0).color(if close {
            Color::srgb(0xf0f0f0)
        } else {
            ink
        }))
}

fn top_action(
    key: &'static str,
    glyph: &'static Icon,
    label: &'static str,
    active: bool,
    o: Pal,
) -> El {
    ui_icon_button(key, glyph, label, false, if active { o.text } else { o.muted }, o)
        .size(30.0, 30.0)
        .fill(if active { o.hover } else { Color::TRANSPARENT })
        .no_window_drag()
}

fn topbar(s: &State, o: Pal, maximized: bool) -> El {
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
                .px(8.0)
                .gap(2.0)
                .center_y()
                .child(
                    top_action(
                        "top-sidebar",
                        &ic::SIDEBAR,
                        tr("切换侧栏", "Toggle sidebar"),
                        s.sidebar_open,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| {
                        s.toggle_sidebar();
                        tx.color_motion(Spring::new(0.2, 0.0));
                    }),
                )
                .child(
                    top_action(
                        "top-menu",
                        &ic::GRID_PLUS,
                        tr("应用菜单", "App menu"),
                        s.app_menu_open,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| {
                        s.app_menu_open = !s.app_menu_open;
                        s.palette_open = false;
                        tx.instant();
                    }),
                )
                .child(
                    top_action(
                        "top-palette",
                        &ic::MAGNIFYING_GLASS,
                        tr("命令面板 (Ctrl+K)", "Command palette (Ctrl+K)"),
                        s.palette_open,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| s.open_palette(tx)),
                )
                .child(
                    row()
                        .key("top-brand")
                        .role("button")
                        .label("MGIAdit")
                        .focusable(true)
                        .press_on_return()
                        .cursor(Cursor::Pointer)
                        .no_window_drag()
                        .h(28.0)
                        .px(7.0)
                        .center()
                        .radius(7.0)
                        .hover_fill(o.hover)
                        .press_fill(o.layer2)
                        .on_press(|s: &mut State, tx: &mut Tx| s.open_top_page(Page::Task, tx))
                        .child(wordmark_static_el(o).size(82.0, 14.2)),
                ),
        )
        .child(spacer())
        .child(
            caption_button("win-min", &WIN_MIN, tr("最小化", "Minimize"), false)
                .on_press(|_: &mut State, tx: &mut Tx| tx.minimize()),
        )
        .child(
            caption_button(
                "win-max",
                max_icon,
                if maximized {
                    tr("还原窗口", "Restore window")
                } else {
                    tr("最大化", "Maximize")
                },
                false,
            )
            .on_press(|_: &mut State, tx: &mut Tx| tx.toggle_maximized()),
        )
        .child(
            caption_button("win-close", &WIN_CLOSE, tr("关闭窗口", "Close window"), true)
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
    let ink = if active { o.text } else { o.muted };
    let hover_ink = o.text;
    let mut item = row()
        .key(format!("nav-{page:?}"))
        .role("button")
        .label(label.to_owned())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .h(36.0)
        .center_y()
        .radius(8.0)
        .fill(if active { o.hover } else { Color::TRANSPARENT })
        .hover_fill(o.hover)
        .press_fill(o.layer2)
        .hover_group()
        .on_press(move |s: &mut State, tx: &mut Tx| {
            if page == Page::Task {
                s.start_new_session(tx);
            } else if s.page != page {
                if page == Page::Settings {
                    s.settings_section = SettingsSection::Appearance;
                }
                s.page = page;
                tx.color_motion(Spring::new(0.18, 0.0));
                tx.motion(Spring::new(0.26, 0.0));
            }
        });
    if expanded {
        item = item
            .w_full()
            .px(10.0)
            .gap(10.0)
            .child(icon(glyph, 17.0).color(ink).group_color(hover_ink))
            .child(
                text(label.to_owned())
                    .font(f_label())
                    .color(ink)
                    .group_color(hover_ink)
                    .grow(1.0)
                    .truncate(),
            );
    } else {
        item = item
            .w(44.0)
            .center()
            .child(icon(glyph, 17.0).color(ink).group_color(hover_ink));
    }
    item
}

fn session_is_archived(session: &Value) -> bool {
    session["archived"].as_bool().unwrap_or(false)
        || !as_str(session, "archived_at").is_empty()
}

fn session_list_row(
    s: &State,
    session: &Value,
    idx: usize,
    archived: bool,
    o: Pal,
) -> El {
    let id = as_str(session, "id");
    let title = as_str(session, "title");
    let updated_raw = parsed_date(&as_str(session, "updated_at"));
    let updated: String = updated_raw.chars().skip(5).take(11).collect();
    let count = as_u64(session, "message_count");
    let active = s.current_session_id.as_deref() == Some(id.as_str());
    let id_click = id.clone();
    let title_label = title.clone();
    let locked = s.busy || s.task_phase.active();
    let mut out = row()
        .key(format!(
            "{}-row-{idx}",
            if archived {
                "session-archived"
            } else {
                "session"
            }
        ))
        .w_full()
        .h(34.0)
        .gap(2.0)
        .center_y()
        .radius(8.0)
        .fill(if active { o.hover } else { Color::TRANSPARENT })
        .hover_fill(o.hover)
        .child(
            row()
                .key(format!("session-{id}"))
                .role("button")
                .label(format!("{}：{title_label}", tr("会话", "Session")))
                .focusable(true)
                .press_on_return()
                .cursor(Cursor::Pointer)
                .grow(1.0)
                .min_w(0.0)
                .h(31.0)
                .px(8.0)
                .gap(8.0)
                .center_y()
                .radius(7.0)
                .hover_fill(o.hover)
                .press_fill(o.layer2)
                .hover_group()
                .on_press(move |s: &mut State| s.select_session(id_click.clone()))
                .child(
                    icon(
                        if archived {
                            &ic::ARCHIVE
                        } else {
                            &ic::COMMENT
                        },
                        14.0,
                    )
                    .color(if active { o.accent } else { o.faint })
                    .group_color(o.muted),
                )
                .child(
                    text(title)
                        .font(f_label())
                        .color(if active { o.text } else { o.muted })
                        .group_color(o.text)
                        .grow(1.0)
                        .truncate(),
                )
                .child(
                    text(if updated.is_empty() {
                        format!("{count}")
                    } else {
                        updated
                    })
                    .font(f_small())
                    .color(o.faint)
                    .truncate(),
                ),
        );
    if archived {
        let restore_id = id.clone();
        let delete_id = id.clone();
        let delete_title = as_str(session, "title");
        out = out
            .child(
                ui_icon_button(
                    format!("session-restore-{id}"),
                    &ic::ARROW_UNDO_DOWN,
                    tr("恢复会话", "Restore session"),
                    locked,
                    o.faint,
                    o,
                )
                .size(24.0, 24.0)
                .help(tr("恢复会话", "Restore session"))
                .on_press(move |s: &mut State| s.archive_session(restore_id.clone(), false)),
            )
            .child(
                ui_icon_button(
                    format!("session-del-{id}"),
                    &ic::TRASH,
                    tr("永久删除会话", "Delete session permanently"),
                    locked,
                    o.faint,
                    o,
                )
                .size(24.0, 24.0)
                .help(tr("永久删除会话", "Delete session permanently"))
                .on_press(move |s: &mut State, tx: &mut Tx| {
                    s.request_session_delete(delete_id.clone(), delete_title.clone(), tx)
                }),
            );
    } else {
        let archive_id = id.clone();
        out = out.child(
            ui_icon_button(
                format!("session-archive-{id}"),
                &ic::ARCHIVE,
                tr("归档会话", "Archive session"),
                locked,
                o.faint,
                o,
            )
            .size(24.0, 24.0)
            .help(tr("归档会话", "Archive session"))
            .on_press(move |s: &mut State| s.archive_session(archive_id.clone(), true)),
        );
    }
    out
}

fn sidebar_section_label(label: &'static str, o: Pal) -> El {
    row()
        .w_full()
        .h(26.0)
        .px(12.0)
        .pt(6.0)
        .pb(2.0)
        .center_y()
        .child(
            text(label)
                .font(ui_style(10.5, 600.0, 14.0, false))
                .color(o.faint),
        )
}

fn sidebar(s: &State, o: Pal) -> El {
    let expanded = s.sidebar_open;
    let inner = col()
        .key("sidebar-inner")
        .w(SIDEBAR_W)
        .h_full()
        .min_h(0.0)
        .fill(o.panel);

    let mut inner = inner;
    if expanded {
        inner = inner.child(
            row()
                .w_full()
                .h(52.0)
                .px(14.0)
                .gap(8.0)
                .center_y()
                .child(
                    text("MGIADIT AGENT")
                        .font(ui_style(11.5, 650.0, 15.0, false))
                        .color(o.muted)
                        .grow(1.0)
                        .truncate(),
                )
                .child(
                    row()
                        .h(20.0)
                        .px(6.0)
                        .center()
                        .radius(5.0)
                        .fill(o.accent.alpha(0.14))
                        .child(
                            text("LOCAL")
                                .font(ui_style(9.5, 650.0, 11.0, false))
                                .color(o.accent),
                        ),
                ),
        );
    } else {
        inner = inner.child(
            row()
                .w(SIDEBAR_COLLAPSED_W)
                .h(52.0)
                .center()
                .child(
                    row()
                        .size(32.0, 32.0)
                        .center()
                        .radius(8.0)
                        .fill(o.accent.alpha(0.14))
                        .child(
                            text("M")
                                .font(ui_style(13.0, 650.0, 17.0, false))
                                .color(o.accent),
                        ),
                ),
        );
    }

    inner = inner.child(sidebar_section_label(tr("核心功能", "CORE FEATURES"), o));
    let mut nav = col()
        .w_full()
        .gap(2.0)
        .px(if expanded { 10.0 } else { 7.0 })
        .pb(6.0);
    for (page, label, glyph) in [
        (
            Page::Task,
            tr("新建对话", "New chat"),
            &ic::NEW_SESSION,
        ),
        (Page::Mask, tr("数据脱敏", "Mask data"), &ic::SHIELD),
        (
            Page::Restore,
            tr("数据还原", "Restore data"),
            &ic::ARROW_UNDO_DOWN,
        ),
        (Page::Files, tr("文件", "Files"), &ic::DOWNLOAD),
    ] {
        nav = nav.child(nav_button(page, label, glyph, o, s.page == page, expanded));
    }
    inner = inner.child(nav);
    inner = inner.child(hairline("sidebar-nav-rule", o.border_weak).mx(10.0));

    if expanded {
        let active_count = s
            .sessions
            .iter()
            .filter(|item| !session_is_archived(item))
            .count();
        let archived_count = s
            .sessions
            .iter()
            .filter(|item| session_is_archived(item))
            .count();
        inner = inner.child(
            row()
                .w_full()
                .h(30.0)
                .px(12.0)
                .pt(10.0)
                .gap(6.0)
                .center_y()
                .child(
                    text(tr("会话", "SESSIONS"))
                        .font(ui_style(10.5, 600.0, 14.0, false))
                        .color(o.faint)
                        .grow(1.0),
                )
                .child(
                    text(format!("{active_count}"))
                        .font(f_small())
                        .color(o.faint.alpha(0.85)),
                )
                .child(
                    ui_icon_button(
                        "sidebar-new-session",
                        &ic::PLUS,
                        tr("新建会话", "New session"),
                        s.busy,
                        o.faint,
                        o,
                    )
                    .size(24.0, 24.0)
                    .on_press(|s: &mut State, tx: &mut Tx| s.start_new_session(tx)),
                ),
        );

        let mut sessions_col = col().w_full().gap(1.0).px(8.0).pt(2.0);
        if active_count == 0 && archived_count == 0 {
            sessions_col = sessions_col.child(
                col()
                    .w_full()
                    .padding(12.0)
                    .gap(3.0)
                    .child(
                        text(tr("还没有会话", "No sessions yet"))
                            .font(f_small())
                            .color(o.muted),
                    )
                    .child(
                        text(tr(
                            "在对话页提问或引用文件后会自动创建会话。",
                            "Ask a question or attach files on the chat page to start a session.",
                        ))
                            .font(f_small())
                            .color(o.faint)
                            .wrap(),
                    ),
            );
        } else {
            if active_count == 0 {
                sessions_col = sessions_col.child(
                    text(tr("暂无进行中的会话", "No active sessions"))
                        .font(f_small())
                        .color(o.faint)
                        .padding(10.0),
                );
            }
            for (idx, session) in s
                .sessions
                .iter()
                .filter(|item| !session_is_archived(item))
                .take(60)
                .enumerate()
            {
                if as_str(session, "id").is_empty() {
                    continue;
                }
                sessions_col = sessions_col.child(session_list_row(s, session, idx, false, o));
            }
            if archived_count > 0 {
                sessions_col = sessions_col.child(
                    row()
                        .key("sidebar-archived-toggle")
                        .role("button")
                        .label(tr("已归档会话", "Archived sessions"))
                        .focusable(true)
                        .press_on_return()
                        .cursor(Cursor::Pointer)
                        .w_full()
                        .h(30.0)
                        .mt(4.0)
                        .px(8.0)
                        .gap(6.0)
                        .center_y()
                        .radius(7.0)
                        .hover_fill(o.hover)
                        .press_fill(o.layer2)
                        .on_press(|s: &mut State, tx: &mut Tx| {
                            s.archived_sessions_open = !s.archived_sessions_open;
                            tx.instant();
                        })
                        .child(
                            icon(
                                if s.archived_sessions_open {
                                    &ic::CHEVRON_DOWN
                                } else {
                                    &ic::CHEVRON_RIGHT
                                },
                                12.0,
                            )
                            .color(o.faint),
                        )
                        .child(
                            text(tr("已归档", "Archived"))
                                .font(f_small())
                                .color(o.muted)
                                .grow(1.0),
                        )
                        .child(
                            text(format!("{archived_count}"))
                                .font(f_small())
                                .color(o.faint),
                        ),
                );
                if s.archived_sessions_open {
                    for (idx, session) in s
                        .sessions
                        .iter()
                        .filter(|item| session_is_archived(item))
                        .take(60)
                        .enumerate()
                    {
                        if as_str(session, "id").is_empty() {
                            continue;
                        }
                        sessions_col =
                            sessions_col.child(session_list_row(s, session, idx, true, o));
                    }
                }
            }
        }
        inner = inner.child(
            col()
                .key("sidebar-sessions")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec { stick_bottom: false })
                .child(sessions_col),
        );
    } else {
        inner = inner.child(col().w_full().grow(1.0).min_h(0.0));
    }

    inner = inner.child(
        col()
            .w_full()
            .px(if expanded { 10.0 } else { 7.0 })
            .pb(10.0)
            .pt(4.0)
            .child(hairline("sidebar-settings-rule", o.border_weak).mb(6.0))
            .child(nav_button(
                Page::Settings,
                tr("设置", "Settings"),
                &ic::SETTINGS_GEAR,
                o,
                s.page == Page::Settings,
                expanded,
            )),
    );

    el().key("sidebar")
        .h_full()
        .min_h(0.0)
        .w(0.0)
        .min_w(0.0)
        .shrink_by(0.0)
        .live_width(s.sidebar_w.smooth(Spring::new(0.28, 0.0)).rest_within(0.25))
        .fill(o.panel)
        .radius(12.0)
        .clip_rounded(12.0)
        .border(1.0, o.border_weak)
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
        .padding(14.0)
        .pb(10.0)
        .radius(14.0)
        .fill(o.surface)
        .border(1.0, o.border)
        .shadow(16.0, 36.0, Color::BLACK.alpha(0.28));

    // Queued prompts (OpenCode Rune's queue face): visible above the draft while
    // a response is running; each can be removed or the whole queue cleared.
    if !s.task_queue.is_empty() {
        let mut queue_box = col().w_full().gap(4.0).pb(8.0);
        queue_box = queue_box.child(
            row()
                .w_full()
                .h(24.0)
                .px(2.0)
                .gap(6.0)
                .center_y()
                .child(icon(&ic::COMMENT, 14.0).color(o.accent))
                .child(
                    text(if ui_language_en() {
                        format!("Queued · {}", s.task_queue.len())
                    } else {
                        format!("排队中 · {} 条", s.task_queue.len())
                    })
                        .font(f_small())
                        .color(o.muted)
                        .grow(1.0),
                )
                .child(
                    row()
                        .key("task-queue-clear")
                        .role("button")
                        .label(tr("清空排队消息", "Clear queued prompts"))
                        .focusable(true)
                        .press_on_return()
                        .cursor(Cursor::Pointer)
                        .h(22.0)
                        .px(7.0)
                        .center_y()
                        .radius(5.0)
                        .hover_fill(o.hover)
                        .press_fill(o.layer2)
                        .on_press(|s: &mut State| s.clear_queued_prompts())
                        .child(text(tr("清空", "Clear")).font(f_small()).color(o.faint)),
                ),
        );
        for (idx, queued) in s.task_queue.iter().enumerate() {
            let label = queued.question.clone();
            let file_count = queued.files.len();
            let detail = if file_count > 0 {
                if ui_language_en() {
                    format!("{file_count} attachments")
                } else {
                    format!("{file_count} 个附件")
                }
            } else {
                tr("无附件", "No attachments").to_owned()
            };
            queue_box = queue_box.child(
                row()
                    .key(format!("task-queued-{idx}"))
                    .w_full()
                    .h(28.0)
                    .px(8.0)
                    .gap(8.0)
                    .center_y()
                    .radius(7.0)
                    .fill(o.panel)
                    .border(1.0, o.border_weak)
                    .child(text(label).font(f_small()).color(o.fg_soft).grow(1.0).truncate())
                    .child(text(detail).font(f_small()).color(o.faint))
                    .child(
                        ui_icon_button(
                            format!("task-queued-rm-{idx}"),
                            &ic::CLOSE_SMALL,
                            format!("{} {idx}", tr("移除排队消息", "Remove queued prompt")),
                            false,
                            o.faint,
                            o,
                        )
                        .size(22.0, 22.0)
                        .on_press(move |s: &mut State| s.remove_queued_prompt(idx)),
                    ),
            );
        }
        composer = composer.child(queue_box);
    }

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
                        format!("{} {name_for_label}", tr("移除", "Remove")),
                        s.task_phase.active(),
                        o.faint,
                        o,
                    )
                    .size(20.0, 20.0)
                    .on_press(move |s: &mut State| {
                        s.task_files.retain(|(p, _)| p != &path_remove);
                        s.save_current_draft();
                    }),
                ),
            );
        }
        composer = composer.child(chips);
    }

    // Auto-growing prompt editor ported from OpenCode Rune's composer: grows
    // from one line up to the preference max lines, then scrolls internally.
    let placeholder_text = if ui_language_en() {
        "Ask anything — / commands, @ files…".to_owned()
    } else {
        "输入问题，/ 调用命令，@ 引用文件…".to_owned()
    };
    let input = auto_grow(
        text_input(&s.task_question, f_input())
            .key("task-question")
            .label(tr("输入问题", "Prompt"))
            .placeholder(placeholder_text, o.faint)
            .color(o.text)
            .w_full()
            .min_h(24.0)
            .px(6.0)
            .pt(6.0)
            .pb(10.0)
            .radius(0.0)
            .fill(Color::TRANSPARENT)
            .border(0.0, Color::TRANSPARENT)
            .focus_border(Color::TRANSPARENT)
            .return_inserts_newline(ui_return_inserts_newline())
            .on_edit(|s: &mut State| s.task_edit_changed())
            .on_key_preview(|s: &mut State, ev: &KeyEvent, tx: &mut Tx| {
                let Some((trigger, items)) = task_composer_suggestions(s) else {
                    return false;
                };
                match &ev.key {
                    Key::Down => {
                        s.task_popup_index = (s.task_popup_index + 1) % items.len();
                        if let Some(item) = items.get(s.task_popup_index) {
                            tx.scroll_into_view_in("task-suggestions", item.key.clone());
                        }
                        tx.instant();
                        true
                    }
                    Key::Up => {
                        s.task_popup_index = if s.task_popup_index == 0 {
                            items.len() - 1
                        } else {
                            s.task_popup_index - 1
                        };
                        if let Some(item) = items.get(s.task_popup_index) {
                            tx.scroll_into_view_in("task-suggestions", item.key.clone());
                        }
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
            .on_input_key(|s: &mut State, ev: &KeyEvent, tx: &mut Tx| s.task_input_key(ev, tx))
            .on_submit(|s: &mut State, _| s.begin_agent()),
        COMPOSER_MIN_LINES,
        ui_composer_max_lines(),
    );

    let suggestion_popup = task_composer_suggestions(s).map(|(trigger, items)| {
        let active = s.task_popup_index.min(items.len().saturating_sub(1));
        let is_files = matches!(trigger.kind, TaskTriggerKind::Files);
        let header_label = if is_files {
            format!(
                "{} · {}",
                tr("@ 当前目录文件", "@ files in"),
                windows_display_path(&s.recent_dir)
            )
        } else {
            tr("/ 可用命令", "/ commands").to_owned()
        };
        let list = col()
            .key("task-suggestions")
            .role("listbox")
            .label(if is_files {
                tr("当前目录文件", "Files in current folder")
            } else {
                tr("命令", "Commands")
            })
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
        let mut rows = col().w_full().gap(2.0).pr(10.0);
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
            rows = rows.child(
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
        let scroll = col()
            .key("task-suggestions-scroll")
            .w_full()
            .max_h(226.0)
            .min_h(0.0)
            .scroll(ScrollSpec { stick_bottom: false })
            .child(rows)
            .scroll_bar_styled(
                rune_kit::ScrollBarStyle::native(o.border, o.muted)
                    .inside()
                    .always_visible(),
            );
        list.child(scroll)
    });

    let llm = &s.settings["llm"];
    let effort_key = llm["reasoning_effort"].as_str().unwrap_or("");
    let model_label = if llm["mock"].as_bool().unwrap_or(false) {
        tr("本地 / Mock", "Local / Mock").to_owned()
    } else if llm["has_api_key"].as_bool().unwrap_or(false) {
        let model = llm["model"].as_str().unwrap_or("API").to_owned();
        if effort_key.is_empty() {
            model
        } else {
            format!("{model} · {}", effort_label(effort_key))
        }
    } else {
        tr("未配置 API", "API not configured").to_owned()
    };
    let approval_mode = s.settings["approval_mode"].as_str().unwrap_or("auto");
    let approval_label = match approval_mode {
        "ask" => tr("始终询问", "Always ask"),
        "full" => tr("完全自动", "Full auto"),
        _ => tr("自动批准", "Auto-approve"),
    };

    let agent_active = s.task_phase.active();
    let stopping = s.task_stopping();
    let submit_label = if stopping {
        tr("停止", "Stop")
    } else {
        tr("发送", "Send")
    };
    let submit_glyph = if stopping { &ic::STOP } else { &ic::ARROW_UP };
    let submit_disabled = if stopping {
        false
    } else if agent_active {
        !s.task_ready()
    } else {
        s.busy || !s.task_ready()
    };
    let submit_action: fn(&mut State, &mut Tx) = if stopping {
        |s, tx| s.stop_agent(tx)
    } else {
        |s, _tx| s.begin_agent()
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
                tr("添加附件", "Attach file"),
                s.busy || agent_active,
                o.faint,
                o,
            )
            .on_press(|s: &mut State| s.pick_task_file()),
        )
        .child(
            ui_tool_button("task-approval", &ic::SHIELD, approval_label, o).on_press(
                |s: &mut State, tx: &mut Tx| {
                    s.toggle_approval_menu(tx);
                },
            ),
        )
        .child(
            ui_tool_button("task-model", &ic::MODELS, model_label, o).on_press(
                |s: &mut State, tx: &mut Tx| {
                    s.toggle_model_menu(tx);
                },
            ),
        )
        .child(spacer())
        .child(
            ui_button(
                "task-run",
                submit_label,
                Some(submit_glyph),
                true,
                submit_disabled,
                o,
            )
            .h(34.0)
            .px(15.0)
            .on_press(submit_action),
        );

    composer = composer.child(input);
    if let Some(popup) = suggestion_popup {
        composer = composer.child(popup);
    }
    composer = composer.child(toolbar);

    let ws_text = match s.settings["workspace_dir"].as_str() {
        Some(ws) => format!(
            "{} · {}",
            tr("本地工作区", "Workspace"),
            windows_display_path(Path::new(ws))
        ),
        None => tr("本地工作区", "Workspace").to_owned(),
    };
    let ws_row = row()
        .key("task-workspace")
        .role("button")
        .label(format!("{}：{ws_text}", tr("选择本地工作目录", "Choose workspace folder")))
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .w_full()
        .h(34.0)
        .mt(12.0)
        .px(10.0)
        .gap(8.0)
        .center_y()
        .radius(8.0)
        .fill(Color::TRANSPARENT)
        .hover_fill(o.hover)
        .press_fill(o.layer2)
        .hover_group()
        .on_press(|s: &mut State, tx: &mut Tx| s.open_workspace_picker_direct(tx))
        .child(icon(&TARGET_ICON, 18.0).color(o.muted).group_color(o.text))
        .child(
            text(ws_text)
                .font(f_label())
                .color(o.muted)
                .group_color(o.text)
                .grow(1.0)
                .truncate(),
        )
        .child(icon(&ic::CHEVRON_DOWN, 14.0).color(o.faint));

    if s.session_messages.is_empty() && !s.task_phase.active() {
        let mut root = col().w_full().max_w(800.0).items_center();
        root = root.child(wordmark_pin_el(s, o));
        let composer_area = col()
            .w_full()
            .max_w(760.0)
            .items_center()
            .child(composer)
            .child(ws_row);
        root = root.child(composer_area);
        let mut quick = row()
            .key("landing-quick-actions")
            .w_full()
            .max_w(760.0)
            .gap(10.0)
            .pt(18.0);
        for (glyph, title, detail, page) in [
            (
                &ic::SHIELD,
                tr("数据脱敏", "Mask data"),
                tr(
                    "Excel 逐列策略 · Word / PDF 字段级脱敏",
                    "Excel column policies · Word / PDF field masking",
                ),
                Page::Mask,
            ),
            (
                &ic::ARROW_UNDO_DOWN,
                tr("数据还原", "Restore data"),
                tr(
                    "本机 vault 一键还原 · 处理后表格还原",
                    "Local vault restore · processed workbook restore",
                ),
                Page::Restore,
            ),
            (
                &ic::DOWNLOAD,
                tr("文件", "Files"),
                tr(
                    "浏览工作区文件、打开位置与文件管理",
                    "Browse workspace files, reveal and manage files",
                ),
                Page::Files,
            ),
        ] {
            quick = quick.child(
                col()
                    .key(format!("landing-action-{:?}", page))
                    .role("button")
                    .label(title.to_owned())
                    .focusable(true)
                    .press_on_return()
                    .cursor(Cursor::Pointer)
                    .grow(1.0)
                    .min_w(0.0)
                    .padding(12.0)
                    .gap(5.0)
                    .radius(11.0)
                    .fill(o.surface)
                    .border(1.0, o.border_weak)
                    .hover_fill(o.hover)
                    .hover_border(o.accent.alpha(0.35))
                    .press_fill(o.layer2)
                    .hover_group()
                    .on_press(move |s: &mut State, tx: &mut Tx| s.open_top_page(page, tx))
                    .child(
                        row()
                            .gap(8.0)
                            .center_y()
                            .child(icon(glyph, 16.0).color(o.accent).group_color(o.accent_hover))
                            .child(
                                text(title)
                                    .font(f_label())
                                    .color(o.text)
                                    .grow(1.0)
                                    .truncate(),
                            ),
                    )
                    .child(
                        text(detail)
                            .font(f_small())
                            .color(o.muted)
                            .truncate(),
                    ),
            );
        }
        root = root.child(quick);
        return root;
    }

    let current_title = s
        .current_session_id
        .as_deref()
        .and_then(|id| {
            s.sessions
                .iter()
                .find(|item| as_str(item, "id") == id)
                .map(|item| as_str(item, "title"))
        })
        .filter(|title| !title.is_empty())
        .unwrap_or_else(|| tr("新会话", "New session").to_owned());
    let mut root = col()
        .key("task-conversation")
        .w_full()
        .max_w(860.0)
        .h_full()
        .min_h(0.0)
        .items_center()
        .gap(0.0);
    let mut session_header = row()
        .key("session-header")
        .w_full()
        .h(46.0)
        .px(8.0)
        .gap(8.0)
        .center_y()
        .child(icon(&ic::COMMENT, 16.0).color(o.muted))
        .child(
            text(current_title)
                .font(f_title())
                .color(o.text)
                .grow(1.0)
                .truncate(),
        );
    if s.current_session_id.is_some() {
        let override_preset = s
            .session_harness_override
            .as_ref()
            .and_then(|value| value["preset"].as_str());
        let harness_label = if let Some(preset) = override_preset {
            format!(
                "Harness · {} ({})",
                harness_preset_label(preset),
                tr("会话", "session")
            )
        } else {
            let global_preset = s.settings["harness_effective"]["harness"]["preset"]
                .as_str()
                .unwrap_or(&s.harness_preset);
            format!(
                "Harness · {} ({})",
                harness_preset_label(global_preset),
                tr("全局", "global")
            )
        };
        session_header = session_header.child(
            ui_button(
                "session-harness-cycle",
                harness_label,
                None,
                false,
                s.busy || s.task_phase.active(),
                o,
            )
            .h(30.0)
            .px(10.0)
            .on_press(|s: &mut State| s.cycle_session_harness()),
        );
    }
    session_header = session_header.child(
        ui_button(
            "new-session-top",
            tr("新会话", "New session"),
            Some(&ic::PLUS),
            false,
            s.busy,
            o,
        )
            .h(30.0)
            .px(10.0)
            .on_press(|s: &mut State, tx: &mut Tx| s.start_new_session(tx)),
    );
    root = root.child(session_header);
    root = root.child(
        col()
            .key("session-messages")
            .w_full()
            .max_w(820.0)
            .grow(1.0)
            .min_h(0.0)
            .items_center()
            .child(session_timeline_el(s)),
    );
    if s.task_phase.active() {
        root = root.child(
            col()
                .key("session-working-slot")
                .w_full()
                .max_w(820.0)
                .pt(4.0)
                .items_center()
                .child(agent_working_row(s, o)),
        );
    }
    root = root.child(
        col()
            .w_full()
            .max_w(780.0)
            .items_center()
            .pt(8.0)
            .pb(4.0)
            .child(composer)
            .child(ws_row),
    );
    root
}

fn agent_working_row(s: &State, o: Pal) -> El {
    let label = if s.task_phase == RunPhase::Stopping {
        tr("正在停止…", "Stopping…").to_owned()
    } else if !s.busy_msg.is_empty() {
        s.busy_msg.clone()
    } else {
        tr("正在生成回答…", "Generating answer…").to_owned()
    };
    let detail = if s.job_elapsed.is_empty() {
        tr("处理中", "Working").to_owned()
    } else {
        format!("{} {}", tr("已用时", "Elapsed"), s.job_elapsed)
    };
    let spinner = el()
        .key("agent-working-spin")
        .size(18.0, 18.0)
        .radius(9.0)
        .border(2.0, o.accent.alpha(0.28))
        .child(
            el()
                .absolute(7.0, 0.0)
                .size(4.0, 4.0)
                .radius(2.0)
                .fill(o.accent),
        )
        .origin(0.5, 0.5)
        .live_rotation(&s.spin_angle);
    row()
        .key("agent-working")
        .w_full()
        .gap(10.0)
        .child(
            col()
                .size(30.0, 30.0)
                .center()
                .radius(8.0)
                .fill(o.panel)
                .border(1.0, o.border_weak)
                .child(icon(&ic::MODELS, 15.0).color(o.accent)),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(4.0)
                .child(
                    row()
                        .gap(8.0)
                        .center_y()
                        .child(spinner)
                        .child(text(label).font(f_label()).color(o.text))
                        .child(text(detail).font(f_small()).color(o.faint)),
                )
                .child({
                    let stage = s
                        .active_job
                        .as_ref()
                        .map(|job| job.stage.trim().to_owned())
                        .unwrap_or_default();
                    if stage.is_empty() {
                        text(tr(
                            "Esc 或 Ctrl+G 可停止本次生成；继续输入并发送会自动排队。",
                            "Press Esc or Ctrl+G to stop; keep typing and sending to queue the next prompt.",
                        ))
                        .font(f_small())
                        .color(o.faint)
                    } else {
                        text(stage)
                            .font(f_small())
                            .color(o.muted)
                            .truncate()
                    }
                }),
        )
        .child(
            ui_button(
                "agent-stop",
                tr("停止", "Stop"),
                Some(&ic::STOP),
                false,
                false,
                o,
            )
                .h(30.0)
                .px(11.0)
                .on_press(|s: &mut State, tx: &mut Tx| s.stop_agent(tx)),
        )
}

fn markdown_cell(value: &Value) -> String {
    let raw = match value {
        Value::String(text) => text.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    };
    raw.replace('|', "\\|").replace('\n', " ").replace('\r', " ")
}

fn preview_markdown(preview: &Value) -> Option<String> {
    let columns = preview.get("columns")?.as_array()?;
    let rows = preview.get("rows")?.as_array()?;
    if columns.is_empty() || rows.is_empty() {
        return None;
    }
    let mut out = String::new();
    out.push_str(&format!(
        "**{}**\n\n| ",
        tr("还原后的结果预览", "Restored result preview")
    ));
    out.push_str(
        &columns
            .iter()
            .map(markdown_cell)
            .collect::<Vec<_>>()
            .join(" | "),
    );
    out.push_str(" |\n| ");
    out.push_str(
        &columns
            .iter()
            .map(|_| "---")
            .collect::<Vec<_>>()
            .join(" | "),
    );
    out.push_str(" |\n");
    for row in rows.iter().take(ui_preview_rows()) {
        let Some(cells) = row.as_array() else {
            continue;
        };
        out.push_str("| ");
        out.push_str(
            &cells
                .iter()
                .map(markdown_cell)
                .collect::<Vec<_>>()
                .join(" | "),
        );
        out.push_str(" |\n");
    }
    Some(out)
}

fn build_session_transcript(messages: &[Value], session_id: &str, base_ms: i64) -> Transcript {
    let mut data: Vec<Value> = Vec::new();
    let mut last_harness_key = String::new();
    for (idx, msg) in messages.iter().enumerate() {
        let role = as_str(msg, "role");
        let raw_id = as_str(msg, "id");
        let id = if raw_id.is_empty() {
            format!("msg_{idx}")
        } else {
            raw_id
        };
        let created = base_ms + (idx as i64) * 1000;
        if role == "user" {
            let mut text = as_str(msg, "content");
            if msg
                .get("pending")
                .and_then(Value::as_bool)
                .unwrap_or(false)
            {
                text.push_str("\n\n_");
                text.push_str(tr("发送中…", "Sending…"));
                text.push('_');
            }
            let mut files = Vec::new();
            if let Some(items) = msg["files"].as_array() {
                for file in items {
                    let name = as_str(file, "name");
                    if name.is_empty() {
                        continue;
                    }
                    files.push(json!({
                        "name": name,
                        "mime": "application/octet-stream",
                        "uri": "data:application/octet-stream;base64,"
                    }));
                }
            }
            data.push(json!({
                "id": id,
                "type": "user",
                "time": {"created": created},
                "text": text,
                "files": files
            }));
        } else if role == "assistant" {
            let kind = as_str(msg, "kind");
            let mut text = as_str(msg, "content");
            if kind == "analysis" {
                if let Some(masked) = msg["masked"].as_object() {
                    let name = masked
                        .get("output_name")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    let path = masked
                        .get("saved_path")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    if !name.is_empty() {
                        text.push_str(&format!(
                            "\n\n> **{}** · {name}",
                            tr("脱敏副本", "Masked copy")
                        ));
                        if !path.is_empty() {
                            text.push_str(&format!(" · {path}"));
                        }
                    }
                }
                if let Some(analysis) = msg["analysis"].as_object() {
                    let errors = analysis
                        .get("errors")
                        .and_then(Value::as_array)
                        .map(|items| items.len())
                        .unwrap_or(0);
                    if errors > 0 {
                        text.push_str(&format!(
                            "\n\n> ⚠ {} {errors}",
                            tr("分析提示数：", "Notices:")
                        ));
                    }
                    if let Some(table) = preview_markdown(&msg["analysis"]["result_preview"]) {
                        text.push_str("\n\n");
                        text.push_str(&table);
                    }
                    let mode = analysis
                        .get("mode")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    let provider = analysis
                        .get("provider")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    let model = analysis
                        .get("model")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    if provider != "mock" && (!model.is_empty() || !provider.is_empty()) {
                        text.push_str(&format!(
                            "\n\n> {} · {model} · {mode}",
                            if provider.is_empty() { "mgiaudit" } else { provider }
                        ));
                    }
                }
            } else if let Some(qa) = msg["qa"].as_object() {
                let provider = qa
                    .get("provider")
                    .and_then(Value::as_str)
                    .unwrap_or("");
                let model = qa.get("model").and_then(Value::as_str).unwrap_or("");
                if provider != "mock" && !(provider.is_empty() && model.is_empty()) {
                    text.push_str(&format!(
                        "\n\n> {} · {model}",
                        if provider.is_empty() { "mgiaudit" } else { provider }
                    ));
                }
            }
            let has_trace = msg
                .get("trace")
                .and_then(Value::as_array)
                .is_some_and(|items| !items.is_empty());
            if !has_trace
                && let Some(tools) = msg.get("tools").and_then(Value::as_array)
            {
                let mut counts: Vec<(String, u32)> = Vec::new();
                for tool in tools {
                    let name = tool["name"].as_str().unwrap_or("").trim();
                    if name.is_empty() {
                        continue;
                    }
                    if let Some((_, count)) = counts.iter_mut().find(|(key, _)| key == name) {
                        *count += 1;
                    } else {
                        counts.push((name.to_owned(), 1));
                    }
                }
                if !counts.is_empty() {
                    text.push_str("\n\n> ");
                    text.push_str(tr("工具：", "Tools: "));
                    text.push_str(
                        &counts
                            .iter()
                            .map(|(name, count)| {
                                if *count > 1 {
                                    format!("{name} ×{count}")
                                } else {
                                    name.clone()
                                }
                            })
                            .collect::<Vec<_>>()
                            .join(" · "),
                    );
                }
            }
            if let Some(harness) = msg.get("harness") {
                let key = harness_policy_key(harness);
                if key != last_harness_key {
                    let label = if last_harness_key.is_empty() {
                        tr("**Harness**", "**Harness**")
                    } else {
                        tr("**Harness 已更新**", "**Harness updated**")
                    };
                    let sources = harness["sources"]
                        .as_array()
                        .map(|items| {
                            items
                                .iter()
                                .filter_map(Value::as_str)
                                .collect::<Vec<_>>()
                                .join(" → ")
                        })
                        .unwrap_or_default();
                    text.push_str("\n\n> ");
                    text.push_str(label);
                    text.push_str(" · ");
                    text.push_str(&harness_summary_value(harness));
                    if !sources.is_empty() {
                        text.push_str(" · ");
                        text.push_str(&sources);
                    }
                    last_harness_key = key;
                }
            }
            if text.trim().is_empty() {
                text = tr("（无内容）", "(empty)").to_owned();
            }
            let mut content_parts: Vec<Value> = Vec::new();
            if let Some(trace) = msg.get("trace").and_then(Value::as_array) {
                for item in trace {
                    if item.get("type").and_then(Value::as_str).is_some() {
                        content_parts.push(item.clone());
                    }
                }
            }
            content_parts.push(json!({"type": "text", "text": text}));
            data.push(json!({
                "id": id,
                "type": "assistant",
                "time": {"created": created, "completed": created + 800},
                "content": content_parts
            }));
        }
    }
    Transcript::new(
        session_id.to_owned(),
        parse_messages(&json!({"data": data})),
    )
}

fn session_view_theme() -> &'static str {
    match ui_theme() {
        1 => "",
        _ => "everforest",
    }
}

fn session_timeline_el(s: &State) -> El {
    session_view::themes::set_active(session_view_theme());
    let p = session_view::palette::pal(ui_dark());
    let id = if s.sv_session_id.is_empty() {
        "ses_pending"
    } else {
        s.sv_session_id.as_str()
    };
    session_view::read_only(s, &p, id, s.sv_transcript.as_ref())
}

impl session_view::TimelineHost for State {
    fn knobs(&self) -> &rune_knobs::Knobs {
        &self.sv_knobs
    }

    fn clock(&self) -> f64 {
        self.sv_clock
    }

    fn now_ms(&self) -> i64 {
        self.sv_base_ms + (self.sv_clock.max(0.0) * 1000.0) as i64
    }

    fn active_session_id(&self) -> Option<&str> {
        if self.sv_session_id.is_empty() {
            None
        } else {
            Some(self.sv_session_id.as_str())
        }
    }

    fn with_transcript<R>(
        &self,
        session: &str,
        f: impl FnOnce(&Transcript) -> R,
    ) -> Option<R> {
        if session != self.sv_session_id {
            return None;
        }
        self.sv_transcript.as_ref().map(f)
    }

    fn is_session_live(&self, _session: &str) -> bool {
        // The host draws its own working/stop row above the composer; keep the
        // embedded OpenCode timeline from rendering a second Working row.
        false
    }

    fn timeline_busy(&self, _transcript: &Transcript) -> bool {
        false
    }

    fn is_timeline_visible(&self) -> bool {
        self.page == Page::Task
    }

    fn fold_user_messages(&self) -> bool {
        true
    }

    session_view::delegate_view_state!(sv_view);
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
                .font(ui_style(14.5, 600.0, 21.0, false))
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
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::FILE_DOCUMENT, 14.0).color(o.muted))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child(
                            text(as_str(result, "output_name"))
                                .font(f_label())
                                .color(o.text)
                                .truncate(),
                        )
                        .child(
                            text(as_str(result, "saved_path"))
                                .font(f_small())
                                .color(o.faint)
                                .truncate(),
                        ),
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
    let seals = as_u64(result, "seals_removed");
    if seals > 0 {
        card = card.child(
            text(format!("清除红色印章/残影 {seals} 处"))
                .font(f_small())
                .color(o.muted),
        );
    }
    Some(card)
}

fn page_mask(s: &State, o: Pal) -> El {
    let mut root = col().w_full().max_w(760.0).gap(14.0).pt(2.0);
    root = root
        .child(
            text(tr("选择脱敏文件", "Choose a file to mask"))
                .font(f_heading())
                .color(o.text),
        )
        .child(
            text(tr(
                "支持 Excel（.xlsx / .xls）、Word（.docx）与 PDF（.pdf，扫描版自动 OCR）。文件只在本机处理。",
                "Supports Excel (.xlsx / .xls), Word (.docx) and PDF (.pdf, scanned pages use OCR). Files stay on this device.",
            ))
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
                        tr("Excel 工作簿", "Excel workbook"),
                        tr(".xlsx / .xls · 逐列策略脱敏", ".xlsx / .xls · per-column policy"),
                        &ic::FILE_TREE_ACTIVE,
                        o,
                    )
                    .on_press(|s: &mut State| s.pick_excel()),
                )
                .child(
                    pick_tile(
                        "pick-doc",
                        tr("Word / PDF 文档", "Word / PDF document"),
                        tr(".docx / .pdf · 字段级 Token 脱敏", ".docx / .pdf · field-level token masking"),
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
                .child(
                    text(tr("也可以把文件拖到窗口中", "You can also drop files onto the window"))
                        .font(f_small())
                        .color(o.faint),
                ),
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
                                text(format!(
                                    "{}: {}",
                                    tr("本地读取（不复制文件）", "Read locally (no copy)"),
                                    as_str(info, "filename")
                                ))
                                    .font(f_small())
                                    .color(o.faint)
                                    .truncate(),
                            ),
                    )
                    .child(
                        ui_button(
                            "excel-mask",
                            tr("开始脱敏", "Start masking"),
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
                        text(tr("输出文件名", "Output filename"))
                            .font(f_label())
                            .color(o.muted)
                            .w(if ui_language_en() { 112.0 } else { 84.0 }),
                    )
                    .child(
                        ui_input(
                            &s.excel_output,
                            "excel-output",
                            tr("输出文件名", "Output filename"),
                            tr("输出文件名", "Output filename"),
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
                                                if ui_language_en() {
                                                    format!("Example: {sample}")
                                                } else {
                                                    format!("示例：{sample}")
                                                }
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
        let doc_title = if file_kind == "word" {
            tr("Word 文档", "Word document")
        } else {
            tr("PDF 文档", "PDF document")
        };
        let info_obj = &info["info"];
        let ocr = if info_obj["ocr_applied"].as_bool().unwrap_or(false)
            || info_obj["ocr_used"].as_bool().unwrap_or(false)
        {
            tr(" · 已自动 OCR（PP-OCRv6）", " · OCR applied (PP-OCRv6)")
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
                                text(format!(
                                    "{doc_title}{ocr} · {}",
                                    tr("仅在本机处理", "processed locally")
                                ))
                                    .font(f_small())
                                    .color(o.muted),
                            ),
                    )
                    .child(
                        ui_button(
                            "doc-mask",
                            tr("生成脱敏文档", "Generate masked document"),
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
                        text(tr("输出文件名", "Output filename"))
                            .font(f_label())
                            .color(o.muted)
                            .w(if ui_language_en() { 112.0 } else { 84.0 }),
                    )
                    .child(
                        ui_input(
                            &s.doc_output,
                            "doc-output",
                            tr("输出文件名", "Output filename"),
                            tr("输出文件名", "Output filename"),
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
                    .min_w(0.0)
                    .padding(10.0)
                    .radius(8.0)
                    .fill(o.danger.alpha(0.12))
                    .border(1.0, o.danger.alpha(0.4))
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::WARNING, 14.0).color(o.danger))
                    .child(
                        col().grow(1.0).min_w(0.0).child(
                            text(err.to_owned()).font(f_label()).color(o.text).wrap(),
                        ),
                    ),
            );
        }
        if info_obj["ocr_partial"].as_bool().unwrap_or(false) {
            let preview_pages = as_u64(info_obj, "ocr_preview_pages");
            let total_pages = as_u64(info_obj, "ocr_total_pages");
            let note = if ui_language_en() {
                format!(
                    "This PDF's text layer is broken (garbled encoding); OCR previewed {preview_pages}/{total_pages} pages. All pages are OCR'd automatically when generating the masked document, which can take a few minutes for long documents."
                )
            } else {
                format!(
                    "该 PDF 文本层编码异常（无法直接提取文字）；已用 OCR 识别前 {preview_pages}/{total_pages} 页作为预览。生成脱敏文档时会自动 OCR 识别全部页面，页数较多时需等待数分钟。"
                )
            };
            doc_card = doc_card.child(
                row()
                    .w_full()
                    .min_w(0.0)
                    .padding(10.0)
                    .radius(8.0)
                    .fill(o.accent.alpha(0.08))
                    .border(1.0, o.accent.alpha(0.3))
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::INFO, 14.0).color(o.accent))
                    .child(
                        col()
                            .grow(1.0)
                            .min_w(0.0)
                            .child(text(note).font(f_small()).color(o.muted).wrap()),
                    ),
            );
        }
        if file_kind == "pdf" {
            let seal_count = as_u64(info_obj, "seal_count");
            let seal_pages = info_obj["seal_pages"]
                .as_array()
                .map(|pages: &Vec<Value>| {
                    pages
                        .iter()
                        .filter_map(Value::as_u64)
                        .map(|n| n.to_string())
                        .collect::<Vec<_>>()
                        .join("、")
                })
                .unwrap_or_default();
            let seal_summary = if seal_count > 0 {
                if ui_language_en() {
                    format!(
                        "Detected {seal_count} red seal/bleed region(s) on page(s) {seal_pages}; each detected region is cleared as a whole."
                    )
                } else {
                    format!(
                        "检测到 {seal_count} 处红色印章/残影（第 {seal_pages} 页）；生成时将整块清除。"
                    )
                }
            } else if ui_language_en() {
                "No obvious red seal detected; you can still mask fields or keep this option on."
                    .to_owned()
            } else {
                "未预检到明显红色印章；仍可保留此开关并添加字段脱敏。".to_owned()
            };
            doc_card = doc_card
                .child(hairline("doc-seal-rule", o.border_weak))
                .child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(8.0)
                        .child(icon(&ic::INFO, 14.0).color(o.accent))
                        .child(
                            col()
                                .grow(1.0)
                                .min_w(0.0)
                                .gap(2.0)
                                .child(
                                    text(tr(
                                        "自动清除红色印章 / 签章",
                                        "Auto-clear red seals",
                                    ))
                                    .font(f_label())
                                    .color(o.text),
                                )
                                .child(
                                    text(seal_summary)
                                        .font(f_small())
                                        .color(o.muted)
                                        .wrap(),
                                ),
                        )
                        .child(
                            ui_button(
                                "doc-seal-toggle",
                                if s.doc_redact_seals {
                                    tr("开", "On")
                                } else {
                                    tr("关", "Off")
                                },
                                None,
                                s.doc_redact_seals,
                                s.busy,
                                o,
                            )
                            .h(30.0)
                            .px(12.0)
                            .on_press(|s: &mut State| {
                                s.doc_redact_seals = !s.doc_redact_seals;
                            }),
                        ),
                )
                .child(
                    text(tr(
                        "命中后整枚擦除（不可逆）；蓝/黑印章等非红章可点下方手动补充：",
                        "Detected red seals are erased as a whole (irreversible); add blue/black or missed seals manually below:",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .wrap(),
                )
                .child(
                    ui_input(
                        &s.doc_manual_seals,
                        "doc-manual-seals",
                        tr("手动补充印章框", "Manual seal boxes"),
                        tr(
                            "可选：页码,x0,y0,x1,y1（PDF pt，多条用 ; 分隔）",
                            "Optional: page,x0,y0,x1,y1 (PDF points; separate with ;)",
                        ),
                        o,
                        |s: &mut State| &mut s.doc_manual_seals,
                    ),
                )
                .child(
                    text(tr(
                        "例：5,100,630,380,750 表示第 5 页左下(100,630)到右上(380,750)整块清除。",
                        "e.g. 5,100,630,380,750 clears page 5 rect (100,630)-(380,750).",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .wrap(),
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
                .child(
                    text(tr("识别到的候选字段", "Detected candidate fields"))
                        .font(f_label())
                        .color(o.muted),
                )
                .child(chips);
        }
        let mut field_rows = col().w_full().gap(6.0);
        for idx in 0..s.doc_fields.len() {
            let kind = s.doc_fields[idx].kind.clone();
            let field = ui_input(
                &s.doc_fields[idx].value,
                format!("doc-field-{idx}"),
                format!("{} {idx}", tr("脱敏字段", "Sensitive field")),
                tr("要脱敏的字段内容", "Value to mask"),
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
                            if kind == "mask" {
                                tr("打码 ▇", "Redact ▇")
                            } else {
                                "Token"
                            },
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
                            format!("{} {idx}", tr("移除字段", "Remove field")),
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
                    tr("新增字段内容", "New sensitive value"),
                    tr("例如：公司名 / 手机号", "e.g. Company name / phone"),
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
                ui_button(
                    "doc-add",
                    tr("添加字段", "Add field"),
                    Some(&ic::PLUS),
                    false,
                    s.busy,
                    o,
                )
                    .on_press(|s: &mut State| {
                        let value = s.doc_new.text.clone();
                        s.add_doc_field(value);
                        s.doc_new.replace_text("");
                    }),
            );
        doc_card = doc_card
            .child(
                text(tr("脱敏字段", "Fields to mask"))
                    .font(f_label())
                    .color(o.muted),
            )
            .child(field_rows)
            .child(add_row);
        root = root.child(doc_card);
    }

    if let Some(result) = mask_result_card(s, o) {
        root = root.child(result);
    }
    root
}

fn processed_restore_card(s: &State, o: Pal) -> El {
    let mut card = ui_card(o)
        .padding(16.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(icon(&ic::FOLDER, 16.0).color(o.accent))
                .child(
                    text(tr("还原其他文件", "Restore another workbook"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    ui_button(
                        "restore-pick-file",
                        tr("浏览文件…", "Browse…"),
                        Some(&ic::FOLDER),
                        false,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State| s.pick_processed_file()),
                ),
        )
        .child(
            text(tr(
                "选择经过筛选、汇总、透视等处理后的 .xlsx 文件；系统会自动匹配本机历史脱敏原文件与 vault，还原 Token、数值与日期。",
                "Choose a filtered, summarized or pivoted .xlsx; the local vault is matched automatically to restore tokens, numbers and dates.",
            ))
                .font(f_body())
                .color(o.muted)
                .wrap(),
        );
    if let Some(info) = &s.processed {
        let filename = as_str(info, "filename");
        let tokens = as_u64(info, "tokens_found");
        card = card
            .child(hairline("processed-rule", o.border_weak))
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
                            .child(text(filename).font(f_title()).color(o.text).truncate())
                            .child(
                                text(if ui_language_en() {
                                    format!("Detected {tokens} restorable token(s)/marker(s)")
                                } else {
                                    format!("检测到 {tokens} 个可还原标记 / Token")
                                })
                                    .font(f_small())
                                    .color(o.muted),
                            ),
                    ),
            );
        let runs = info
            .get("runs")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if runs.is_empty() {
            card = card.child(
                row()
                    .w_full()
                    .padding(10.0)
                    .radius(8.0)
                    .fill(o.input)
                    .border(1.0, o.border_weak)
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::WARNING, 15.0).color(o.danger))
                    .child(
                        text(tr(
                            "未匹配到本机历史脱敏记录；请确认文件来自本机的脱敏副本（含可还原 Token / 数值 / 日期标记），或先重新脱敏生成 vault。",
                            "No matching local mask run was found. Make sure the workbook contains restorable tokens/numbers/dates from this device, or create a new masked copy first.",
                        ))
                            .font(f_small())
                            .color(o.muted)
                            .wrap(),
                    ),
            );
        } else {
            let selected_id = s.processed_run.clone();
            card = card.child(
                text(tr(
                    "选择对应的原始未脱敏文件（匹配到本机脱敏记录）",
                    "Choose the original unmasked source (matched to a local mask record)",
                ))
                    .font(f_label())
                    .color(o.muted),
            );
            for (idx, run) in runs.iter().enumerate() {
                let id = as_str(run, "id");
                let masked = as_str(run, "masked_filename");
                let source = as_str(run, "source_filename");
                let created = parsed_date(&as_str(run, "created_at"));
                let token_hits = as_u64(run, "token_hits");
                let column_hits = as_u64(run, "column_hits");
                let restorable = as_u64(run, "restorable_count");
                let selected = selected_id.as_deref() == Some(id.as_str())
                    || (selected_id.is_none() && idx == 0);
                let id_click = id.clone();
                let radio = {
                    let outer = el()
                        .size(14.0, 14.0)
                        .radius(7.0)
                        .border(1.5, if selected { o.accent } else { o.faint })
                        .center();
                    if selected {
                        outer.child(el().size(6.0, 6.0).radius(3.0).fill(o.accent))
                    } else {
                        outer
                    }
                };
                card = card.child(
                    row()
                        .key(format!("processed-run-{id}"))
                        .role("button")
                        .label(source.clone())
                        .focusable(true)
                        .press_on_return()
                        .cursor(Cursor::Pointer)
                        .w_full()
                        .min_h(46.0)
                        .px(10.0)
                        .py(7.0)
                        .gap(10.0)
                        .center_y()
                        .radius(8.0)
                        .fill(if selected { o.layer2 } else { Color::TRANSPARENT })
                        .border(
                            1.0,
                            if selected { o.accent.alpha(0.45) } else { o.border_weak },
                        )
                        .hover_fill(o.pick_hover)
                        .press_fill(o.layer2)
                        .on_press(move |s: &mut State, tx: &mut Tx| {
                            s.processed_run = Some(id_click.clone());
                            tx.instant();
                        })
                        .child(radio)
                        .child(
                            col()
                                .grow(1.0)
                                .min_w(0.0)
                                .gap(1.0)
                                .child(text(source).font(f_label()).color(o.text).truncate())
                                .child(
                                    text(if ui_language_en() {
                                        format!("Masked copy {masked} · {created} · {token_hits} token hits · {column_hits} column hits · {restorable} restorable")
                                    } else {
                                        format!("脱敏副本 {masked} · {created} · Token 命中 {token_hits} · 列命中 {column_hits} · 可还原 {restorable} 项")
                                    })
                                    .font(f_small())
                                    .color(o.muted)
                                    .truncate(),
                                ),
                        ),
                );
            }
            let effective_id = selected_id
                .clone()
                .or_else(|| runs.first().map(|run| as_str(run, "id")));
            let selected_hits = effective_id
                .as_deref()
                .and_then(|id| {
                    runs.iter().find(|run| as_str(run, "id") == id)
                })
                .map(|run| as_u64(run, "token_hits") + as_u64(run, "column_hits"))
                .unwrap_or(0);
            let can_restore = effective_id.is_some() && selected_hits > 0;
            card = card
                .child(hairline("processed-rule-2", o.border_weak))
                .child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(10.0)
                        .child(
                            text(tr("输出文件名", "Output filename"))
                                .font(f_label())
                                .color(o.muted)
                                .w(if ui_language_en() { 112.0 } else { 84.0 }),
                        )
                        .child(
                            ui_input(
                                &s.processed_output,
                                "processed-output",
                                tr("输出文件名", "Output filename"),
                                tr("输出文件名", "Output filename"),
                                o,
                                |s: &mut State| &mut s.processed_output,
                            )
                            .grow(1.0),
                        ),
                )
                .child(
                    row()
                        .w_full()
                        .center_y()
                        .gap(8.0)
                        .child(
                            text(if effective_id.is_some() && selected_hits == 0 {
                                tr(
                                    "所选脱敏记录与文件命中为 0，无法还原；请确认文件来自本机脱敏副本并选中了对应记录。",
                                    "The selected mask record has 0 token/column hits, so nothing can be restored. Check the file and the selected record.",
                                )
                                .to_owned()
                            } else if ui_language_en() {
                                format!("Matched {} mask run(s); restores with the selected run's vault", runs.len())
                            } else {
                                format!("已匹配 {} 条历史脱敏记录；将按所选原文件的 vault 规则还原", runs.len())
                            })
                            .font(f_small())
                            .color(if effective_id.is_some() && selected_hits == 0 {
                                o.danger
                            } else {
                                o.faint
                            })
                            .grow(1.0)
                            .wrap(),
                        )
                        .child(
                            ui_button(
                                "processed-restore",
                                tr("还原此文件", "Restore this file"),
                                Some(&ic::ARROW_UNDO_DOWN),
                                true,
                                s.busy || !can_restore,
                                o,
                            )
                            .on_press(|s: &mut State| s.begin_restore_processed()),
                        ),
                );
        }
    }
    card
}

fn page_restore(s: &State, o: Pal) -> El {
    let mut root = col().w_full().max_w(760.0).gap(14.0).pt(2.0);
    root = root
        .child(
            text(tr("还原", "Restore"))
                .font(f_heading())
                .color(o.text),
        )
        .child(
            text(tr(
                "从本机加密 vault 一键还原脱敏副本，或浏览其他处理后的 .xlsx 文件并自动匹配原始未脱敏文件对应的脱敏记录进行还原。",
                "Restore a masked copy from the local encrypted vault, or choose a processed .xlsx to match its original unmasked source record and restore.",
            ))
                .font(f_body())
                .color(o.muted)
                .wrap(),
        );

    root = root.child(processed_restore_card(s, o));

    if let Some(result) = &s.restore_result {
        let mut card = ui_card(o)
            .padding(16.0)
            .child(
                row()
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::CIRCLE_CHECK_BOLD, 16.0).color(o.success))
                    .child(
                        text(tr("还原完成", "Restore complete"))
                            .font(f_title())
                            .color(o.text),
                    ),
            )
            .child(hairline("restore-result-rule", o.border_weak))
            .child(
                row()
                    .w_full()
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::FILE_DOCUMENT, 14.0).color(o.muted))
                    .child(
                        col()
                            .grow(1.0)
                            .min_w(0.0)
                            .gap(2.0)
                            .child(
                                text(as_str(result, "output_name"))
                                    .font(f_label())
                                    .color(o.text)
                                    .truncate(),
                            )
                            .child(
                                text(as_str(result, "saved_path"))
                                    .font(f_small())
                                    .color(o.faint)
                                    .truncate(),
                            ),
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
        if result.get("changed_cells").is_some() {
            card = card.child(
                text(format!(
                    "来自其他文件还原 · 修改单元格 {} 个",
                    as_u64(result, "changed_cells")
                ))
                .font(f_small())
                .color(o.faint),
            );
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
            .child(
                text(tr("本机还原记录", "Local restore history"))
                    .font(f_title())
                    .color(o.text)
                    .grow(1.0),
            )
            .child(
                ui_icon_button(
                    "restore-refresh",
                    &ic::REFRESH,
                    tr("刷新还原记录", "Refresh restore history"),
                    s.busy,
                    o.muted,
                    o,
                )
                    .on_press(|s: &mut State| s.refresh_all()),
            ),
    );
    if s.runs.is_empty() {
        list = list.child(
            col()
                .w_full()
                .padding(18.0)
                .gap(4.0)
                .child(
                    text(tr("还没有脱敏记录", "No masked runs yet"))
                        .font(f_label())
                        .color(o.text),
                )
                .child(
                    text(tr(
                        "请先在“脱敏”页完成一次生成；加密 vault 会保存在本机。",
                        "Create a masked copy on the Mask page first; its encrypted vault stays on this device.",
                    ))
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
                            .child(text(source).font(f_body()).color(o.text).truncate())
                            .child(
                                text(if ui_language_en() {
                                    format!("Masked copy {masked} · {created} · {restorable} restorable")
                                } else {
                                    format!("脱敏副本 {masked} · {created} · 可还原 {restorable} 项")
                                })
                                    .font(f_small())
                                    .color(o.muted)
                                    .truncate(),
                            ),
                    )
                    .child(
                        ui_button(
                            format!("restore-{run_id}"),
                            tr("还原", "Restore"),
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
        .child(
            text(tr("文件", "Files"))
                .font(f_heading())
                .color(o.text),
        )
        .child(
            text(tr(
                "查看工作区内的原始文件，以及生成的脱敏文件与还原文件。",
                "Browse your workspace files plus generated masked and restored files.",
            ))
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
            .child(
                text(tr("工作区文件", "Workspace files"))
                    .font(f_title())
                    .color(o.text)
                    .grow(1.0),
            )
            .child(
                ui_icon_button(
                    "files-refresh",
                    &ic::REFRESH,
                    tr("刷新文件列表", "Refresh files"),
                    s.busy,
                    o.muted,
                    o,
                )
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
                .child(
                    text(windows_display_path(Path::new(ws)))
                        .font(f_small())
                        .color(o.faint),
                ),
        );
    }
    panel = panel.child(hairline("files-rule", o.border_weak));
    if s.files.is_empty() {
        panel = panel.child(
            col()
                .w_full()
                .padding(18.0)
                .gap(4.0)
                .child(
                    text(tr("工作区暂无文件", "No files in the workspace"))
                        .font(f_label())
                        .color(o.text),
                )
                .child(
                    text(tr(
                        "脱敏文件、还原文件与工作区内的其它文件都会显示在这里。",
                        "Masked/restored copies and other workspace files appear here.",
                    ))
                        .font(f_small())
                        .color(o.muted),
                ),
        );
    } else {
        for (idx, item) in s.files.iter().take(160).enumerate() {
            let name = as_str(item, "name");
            let kind = as_str(item, "kind_label");
            let path = as_str(item, "path");
            let size = as_u64(item, "size");
            let modified = parsed_date(&as_str(item, "modified_at"));
            let menu_path = path.clone();
            let menu_name = name.clone();
            panel = panel.child(
                row()
                    .key(format!("file-row-{idx}"))
                    .w_full()
                    .h(44.0)
                    .px(8.0)
                    .gap(10.0)
                    .center_y()
                    .radius(7.0)
                    .hover_fill(o.pick_hover)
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
                    )
                    .child(
                        ui_icon_button(
                            format!("file-menu-btn-{idx}"),
                            &ic::OUTLINE_DOTS,
                            format!("{}：{menu_name}", tr("更多操作", "More actions")),
                            s.busy,
                            o.muted,
                            o,
                        )
                        .on_press(move |s: &mut State, tx: &mut Tx| {
                            s.file_menu = Some(FileMenuTarget {
                                idx,
                                path: menu_path.clone(),
                                name: menu_name.clone(),
                            });
                            tx.instant();
                        }),
                    ),
            );
        }
    }
    root = root.child(panel);
    root
}

fn audit_event_label(action: &str) -> &'static str {
    match action {
        "gui_mask" => tr("脱敏", "Mask"),
        "gui_restore" => tr("还原", "Restore"),
        "gui_restore_processed" => tr("还原结果表", "Restore workbook"),
        "sandbox_export" => tr("沙盒导出", "Sandbox export"),
        _ => tr("记录", "Entry"),
    }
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
                .child(
                    text(tr("脱敏与还原日志", "Mask & restore log"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    text(format!("{} {}", s.audits.len(), tr("条", "entries")))
                        .font(f_small())
                        .color(o.faint),
                )
                .child(
                    ui_icon_button(
                        "audit-refresh",
                        &ic::REFRESH,
                        tr("刷新脱敏与还原日志", "Refresh mask/restore log"),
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
                    text(tr(
                        "仅记录本机脱敏与还原操作的元数据（文件名、时间、统计），不包含原始单元格值或文本。",
                        "Only local mask/restore metadata is logged (filename, time, counts); original cell values and text are never stored.",
                    ))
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
                .child(
                    text(tr("暂无脱敏或还原日志", "No mask or restore log entries yet"))
                        .font(f_label())
                        .color(o.muted),
                ),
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
            let source = event
                .get("source_filename")
                .and_then(Value::as_str)
                .or_else(|| event.get("input_filename").and_then(Value::as_str))
                .unwrap_or("");
            let output = event
                .get("output_name")
                .and_then(Value::as_str)
                .or_else(|| event.get("masked_filename").and_then(Value::as_str))
                .unwrap_or("");
            let target = match (source.is_empty(), output.is_empty()) {
                (false, false) => format!("{source} → {output}"),
                (false, true) => source.to_owned(),
                (true, false) => output.to_owned(),
                (true, true) => String::new(),
            };
            let user = event.get("user").and_then(Value::as_str).unwrap_or("");
            let accent = if action.starts_with("gui_mask") {
                o.accent
            } else {
                o.success
            };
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
                    .child(icon(&ic::OUTLINE_ARROW_UP_RIGHT, 14.0).color(accent))
                    .child(
                        text(audit_event_label(action))
                            .font(f_label())
                            .color(o.text)
                            .w(64.0),
                    )
                    .child(
                        text(target)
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

fn settings_rail_item(
    key: &'static str,
    label: &'static str,
    glyph: &'static Icon,
    active: bool,
    section: SettingsSection,
    o: Pal,
) -> El {
    row()
        .key(key)
        .role("button")
        .label(label.to_owned())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .w_full()
        .h(34.0)
        .px(10.0)
        .gap(9.0)
        .center_y()
        .radius(8.0)
        .fill(if active { o.hover } else { Color::TRANSPARENT })
        .hover_fill(o.hover)
        .press_fill(o.layer2)
        .hover_group()
        .on_press(move |s: &mut State, tx: &mut Tx| {
            if s.settings_section != section {
                s.settings_section = section;
                tx.instant();
            }
        })
        .child(
            icon(glyph, 16.0)
                .color(if active { o.text } else { o.muted })
                .group_color(o.text),
        )
        .child(
            text(label)
                .font(f_label())
                .color(if active { o.text } else { o.muted })
                .group_color(o.text)
                .grow(1.0)
                .truncate(),
        )
}

fn settings_group_label(label: &'static str, o: Pal) -> El {
    row()
        .w_full()
        .h(26.0)
        .px(10.0)
        .pt(10.0)
        .pb(2.0)
        .center_y()
        .child(
            text(label)
                .font(ui_style(10.5, 600.0, 14.0, false))
                .color(o.faint),
        )
}

fn settings_rail(s: &State, o: Pal) -> El {
    let query = s.settings_search.text.trim().to_lowercase();
    let active = s.settings_section;
    let prefs: Vec<(&'static str, &'static str, &'static Icon, SettingsSection)> = vec![
        (
            "settings-nav-appearance",
            tr("外观", "Appearance"),
            &ic::APPEARANCE,
            SettingsSection::Appearance,
        ),
        (
            "settings-nav-composer",
            tr("输入与会话", "Composer & sessions"),
            &ic::SLIDERS,
            SettingsSection::Composer,
        ),
        (
            "settings-nav-harness",
            "Agent Harness",
            &ic::CODE,
            SettingsSection::Harness,
        ),
    ];
    let runtime: Vec<(&'static str, &'static str, &'static Icon, SettingsSection)> = vec![
        (
            "settings-nav-api",
            tr("LLM API 连接", "LLM API"),
            &ic::LOCK,
            SettingsSection::Api,
        ),
        (
            "settings-nav-workspace",
            tr("本地工作区", "Workspace"),
            &ic::FOLDER,
            SettingsSection::Workspace,
        ),
        (
            "settings-nav-audit",
            tr("脱敏与还原日志", "Mask & restore log"),
            &ic::CHECKLIST,
            SettingsSection::Audit,
        ),
    ];
    let about: Vec<(&'static str, &'static str, &'static Icon, SettingsSection)> = vec![(
        "settings-nav-about",
        tr("关于 MGIAdit", "About MGIAdit"),
        &ic::INFO,
        SettingsSection::About,
    )];

    let filter = |items: Vec<(&'static str, &'static str, &'static Icon, SettingsSection)>| {
        items
            .into_iter()
            .filter(|(_, label, _, _)| {
                query.is_empty() || label.to_lowercase().contains(&query)
            })
            .collect::<Vec<_>>()
    };

    let mut rail = col()
        .key("settings-sidebar")
        .w(248.0)
        .min_w(248.0)
        .gap(1.0)
        .pt(2.0)
        .pb(24.0);
    rail = rail
        .child(
            row()
                .key("settings-back")
                .role("button")
                .label(tr("返回应用", "Back to app"))
                .focusable(true)
                .press_on_return()
                .cursor(Cursor::Pointer)
                .w_full()
                .h(34.0)
                .px(10.0)
                .gap(9.0)
                .center_y()
                .radius(8.0)
                .hover_fill(o.hover)
                .press_fill(o.layer2)
                .hover_group()
                .on_press(|s: &mut State, tx: &mut Tx| s.open_top_page(Page::Task, tx))
                .child(icon(&ic::ARROW_LEFT, 15.0).color(o.muted).group_color(o.text))
                .child(
                    text(tr("返回应用", "Back to app"))
                        .font(f_label())
                        .color(o.muted)
                        .group_color(o.text),
                ),
        )
        .child(
            row()
                .w_full()
                .h(34.0)
                .mt(12.0)
                .mb(4.0)
                .px(8.0)
                .gap(7.0)
                .center_y()
                .radius(8.0)
                .fill(o.input)
                .border(1.0, o.border_weak)
                .child(icon(&ic::MAGNIFYING_GLASS, 15.0).color(o.faint))
                .child(
                    text_input(&s.settings_search, f_body())
                        .key("settings-search")
                        .label(tr("搜索设置", "Search settings"))
                        .placeholder(tr("搜索设置…", "Search settings…"), o.faint)
                        .color(o.text)
                        .grow(1.0)
                        .h(30.0)
                        .px(2.0)
                        .fill(Color::TRANSPARENT)
                        .border(0.0, Color::TRANSPARENT)
                        .focus_border(Color::TRANSPARENT)
                        .on_edit(|s: &mut State| &mut s.settings_search),
                ),
        );

    for (title, items) in [
        (tr("偏好", "PREFERENCES"), filter(prefs)),
        (tr("Agent 与服务", "AGENT & RUNTIME"), filter(runtime)),
        (tr("关于", "ABOUT"), filter(about)),
    ] {
        if items.is_empty() {
            continue;
        }
        rail = rail.child(settings_group_label(title, o));
        for (key, label, glyph, section) in items {
            rail = rail.child(settings_rail_item(
                key,
                label,
                glyph,
                active == section,
                section,
                o,
            ));
        }
    }
    rail
}

fn pref_actions(s: &State, o: Pal) -> El {
    row()
        .key("pref-save-card")
        .w_full()
        .center_y()
        .gap(8.0)
        .child(spacer())
        .child(
            ui_button(
                "pref-reset",
                tr("恢复默认", "Reset defaults"),
                None,
                false,
                s.busy,
                o,
            )
            .on_press(|s: &mut State| s.reset_preference_defaults()),
        )
        .child(
            ui_button(
                "pref-save",
                tr("保存偏好设置", "Save preferences"),
                Some(&ic::CHECK),
                true,
                s.busy,
                o,
            )
            .on_press(|s: &mut State| s.save_preferences()),
        )
}

fn about_row(label: &'static str, value: String, o: Pal) -> El {
    row()
        .w_full()
        .gap(12.0)
        .pt(9.0)
        .pb(9.0)
        .child(
            text(label)
                .font(f_small())
                .color(o.muted)
                .w(112.0),
        )
        .child(
            text(value)
                .font(f_body())
                .color(o.fg_soft)
                .grow(1.0)
                .wrap(),
        )
}

fn about_card(s: &State, o: Pal) -> El {
    let ws = s.settings["workspace_dir"]
        .as_str()
        .map(|ws| windows_display_path(Path::new(ws)))
        .unwrap_or_else(|| tr("未配置", "Not configured").to_owned());
    ui_card(o)
        .key("settings-about-card")
        .padding(18.0)
        .child(
            row()
                .w_full()
                .gap(16.0)
                .center_y()
                .child(wordmark_static_el(o).size(164.0, 28.0))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child(
                            text(format!("MGIAdit v{}", s.app_version))
                                .font(f_title())
                                .color(o.text),
                        )
                        .child(
                            text(tr(
                                "隐私优先的数据分析 Agent：本地脱敏 · 云端推理 · 本地计算与还原",
                                "Privacy-first data agent: local masking · cloud reasoning · local compute & restore",
                            ))
                            .font(f_small())
                            .color(o.muted)
                            .wrap(),
                        ),
                ),
        )
        .child(hairline("about-rule", o.border_weak))
        .child(about_row(
            tr("Agent 核心", "Agent core"),
            tr(
                "OpenCode v2 sidecar + 专用 mgiaudit agent + 本地 MCP 工具（数据集 / run_code / 沙盒读写与 bash）",
                "OpenCode v2 sidecar + dedicated mgiaudit agent + local MCP tools (datasets / run_code / sandbox read-write & bash)",
            )
            .to_owned(),
            o,
        ))
        .child(about_row(
            tr("隐私边界", "Privacy boundary"),
            tr(
                "原始 Excel / Word / PDF 始终留在本机；云端仅见脱敏结构、样例、Token 与缩放值；结果按 vault 本地还原",
                "Original Excel / Word / PDF stays local; the cloud only sees masked schemas, samples, tokens and scaled values; results are restored locally through the vault",
            )
            .to_owned(),
            o,
        ))
        .child(about_row(
            tr("核心能力", "Capabilities"),
            tr(
                "Excel 逐列脱敏、Word / PDF 字段级脱敏、扫描 PDF 自动 OCR、本机 vault 一键还原与处理后表格还原",
                "Per-column Excel masking, Word / PDF field masking, scanned-PDF OCR, one-click vault restore and processed-workbook restore",
            )
            .to_owned(),
            o,
        ))
        .child(about_row(
            tr("沙盒隔离", "Sandbox"),
            tr(
                "OpenCode 原生文件 / Shell 工具禁用；读写与 bash 仅限会话 /workspace，bwrap 缺失时 fail-closed",
                "OpenCode native file / shell tools are denied; read-write and bash stay inside the session /workspace and fail closed without bwrap",
            )
            .to_owned(),
            o,
        ))
        .child(about_row(
            tr("当前工作区", "Workspace"),
            ws,
            o,
        ))
        .child(about_row(
            tr("项目仓库", "Repository"),
            "github.com/renengade/mgiaudit".to_owned(),
            o,
        ))
}

fn error_banner(msg: &str, o: Pal) -> El {
    row()
        .w_full()
        .min_w(0.0)
        .padding(10.0)
        .radius(8.0)
        .fill(o.danger.alpha(0.10))
        .border(1.0, o.danger.alpha(0.35))
        .gap(8.0)
        .center_y()
        .child(icon(&ic::WARNING, 15.0).color(o.danger))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .child(text(msg.to_owned()).font(f_body()).color(o.text).wrap()),
        )
}

fn settings_screen(s: &State, o: Pal) -> El {
    let mut right = col()
        .key("settings-scroll")
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .gap(12.0)
        .pt(2.0)
        .pb(48.0)
        .scroll(ScrollSpec { stick_bottom: false });
    if let Some(err) = &s.error {
        right = right.child(error_banner(err, o));
    }
    right = right.child(page_settings(s, o));
    row()
        .key("settings-screen")
        .w_full()
        .h_full()
        .min_h(0.0)
        .justify_center()
        .child(
            row()
                .w_full()
                .max_w(1056.0)
                .h_full()
                .min_h(0.0)
                .gap(12.0)
                .px(24.0)
                .pt(28.0)
                .child(settings_rail(s, o))
                .child(right),
        )
}

fn page_settings(s: &State, o: Pal) -> El {
    // 本地工作区（可通过文件夹选择器修改）
    let workspace_card = ui_card(o)
        .padding(16.0)
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::FOLDER, 16.0).color(o.accent))
                .child(
                    text(tr("本地工作区", "Workspace"))
                        .font(f_title())
                        .color(o.text),
                ),
        )
        .child(
            text(tr(
                "工作区只存放你的文件与生成结果（脱敏/还原文件直接写在工作区根目录，不再复制到 uploads/downloads）。会话、vault、主密钥与审计日志保存在应用数据目录（%APPDATA%\\mgiaudit-desktop）。默认 Documents\\mgiaudit；文件选择器仅浏览 Windows 目录，并按本机实际盘符动态展示快捷入口。",
                "The workspace holds only your files and generated outputs (masked/restored files are written directly in the workspace root, no uploads/downloads copies). Sessions, vaults, the master key and the audit log live in the app data folder (%APPDATA%\\mgiaudit-desktop). Default: Documents\\mgiaudit; the picker only browses Windows folders and lists the drives actually present on this PC.",
            ))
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
                        tr("工作区目录", "Workspace folder"),
                        tr("工作区目录，支持 C:\\Users\\... 路径", "Workspace folder, supports C:\\Users\\... paths"),
                        o,
                        |s: &mut State| &mut s.workspace,
                    )
                    .grow(1.0),
                )
                .child(
                    ui_button(
                        "workspace-browse",
                        tr("浏览…", "Browse…"),
                        Some(&ic::FOLDER),
                        false,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State| s.open_workspace_picker()),
                )
                .child(
                    ui_button(
                        "workspace-save",
                        tr("保存并切换", "Save & switch"),
                        None,
                        true,
                        s.busy,
                        o,
                    )
                        .on_press(|s: &mut State| s.save_workspace()),
                ),
        );
    // LLM API 连接（可自定义 Base URL / 模型 / Key）
    let llm = &s.settings["llm"];
    let has_key = llm["has_api_key"].as_bool().unwrap_or(false);
    let current_model = llm["model"]
        .as_str()
        .unwrap_or_else(|| tr("未配置", "Not configured"));
    let current_base = llm["base_url"]
        .as_str()
        .unwrap_or_else(|| tr("未配置", "Not configured"));
    let mut api_card = ui_card(o)
        .padding(16.0)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::LOCK, 16.0).color(o.accent))
                .child(
                    text(tr("LLM API 连接", "LLM API"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    text(format!(
                        "{}: {current_model} · {}",
                        tr("当前", "Current"),
                        if has_key {
                            tr("Key 已配置", "Key set")
                        } else {
                            tr("未配置 Key", "No key")
                        }
                    ))
                    .font(f_small())
                    .color(o.faint),
                ),
        )
        .child(
            text(tr(
                "支持任意 OpenAI 兼容接口：自定义 Base URL、模型、API Key 与思考强度；API Key 仅保存在本机（0600）。",
                "Works with any OpenAI-compatible API: custom base URL, model, API key and thinking effort; the key stays local (0600).",
            ))
                .font(f_body())
                .color(o.muted)
                .wrap(),
        )
        .child(
            text(format!("{}: {current_base}", tr("当前地址", "Current URL")))
                .font(f_small())
                .color(o.faint)
                .wrap(),
        )
        .child(
            col()
                .w_full()
                .gap(6.0)
                .child(
                    text(tr("快捷预设", "Presets"))
                        .font(f_small())
                        .color(o.faint),
                )
                .child({
                    let mut presets = row().w_full().gap(6.0).flex_wrap();
                    for (label, url, model) in [
                        ("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
                        (
                            "OpenCode Go",
                            "https://opencode.ai/inference/go/openai/v1",
                            "deepseek-v4.1-flash",
                        ),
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
                .child(
                    text(tr("模型", "Model"))
                        .font(f_label())
                        .color(o.muted)
                        .w(82.0),
                )
                .child(
                    ui_input(
                        &s.api_model,
                        "api-model",
                        tr("模型名称", "Model name"),
                        tr("例如 deepseek-chat", "e.g. deepseek-chat"),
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
                            tr("已配置（留空保持不变）", "Configured (leave blank to keep)")
                        } else {
                            tr("输入 API Key", "Enter API key")
                        },
                        o,
                        |s: &mut State| &mut s.api_key,
                    )
                    .grow(1.0),
                ),
        )
        .child({
            let mut effort_row = row()
                .w_full()
                .center_y()
                .gap(6.0)
                .flex_wrap()
                .child(
                    text(tr("思考强度", "Thinking effort"))
                        .font(f_label())
                        .color(o.muted)
                        .w(82.0),
                );
            for (value, key, label) in [
                ("", "api-effort-default", tr("默认", "Default")),
                ("minimal", "api-effort-minimal", tr("最低", "Minimal")),
                ("low", "api-effort-low", tr("低", "Low")),
                ("medium", "api-effort-medium", tr("中", "Medium")),
                ("high", "api-effort-high", tr("高", "High")),
            ] {
                let selected = s.api_reasoning_effort == value;
                let value_owned = value.to_owned();
                effort_row = effort_row.child(
                    ui_button(key, label, None, selected, s.busy, o)
                        .h(30.0)
                        .px(10.0)
                        .on_press(move |s: &mut State| {
                            s.api_reasoning_effort = value_owned.clone();
                        }),
                );
            }
            effort_row
        })
        .child(
            text(tr(
                "以 reasoning_effort 参数发送给兼容接口；默认不发送，仅支持该参数的模型/网关生效。",
                "Sent as reasoning_effort to OpenAI-compatible endpoints; omitted by default and only effective where supported.",
            ))
            .font(f_small())
            .color(o.faint)
            .wrap(),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    ui_button(
                        "api-test",
                        if s.busy {
                            tr("正在测试…", "Testing…")
                        } else {
                            tr("测试连接", "Test connection")
                        },
                        Some(&ic::SERVER),
                        false,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State| s.test_api_connection()),
                )
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child({
                            let active = s.api_test_sig.as_deref()
                                == Some(s.api_test_signature().as_str());
                            let state = if active { s.api_test_ok } else { None };
                            match state {
                                Some(true) => text(tr(
                                    "连接测试通过，可以保存 API 设置。",
                                    "Connection test passed; you can save the API settings.",
                                ))
                                    .font(f_label())
                                    .color(o.accent),
                                Some(false) => text(if s.api_test_msg.is_empty() {
                                    tr("连接测试失败。", "Connection test failed.")
                                } else {
                                    s.api_test_msg.as_str()
                                })
                                .font(f_label())
                                .color(o.danger)
                                .wrap(),
                                None => text(tr(
                                    "请先点击“测试连接”，测试通过后可保存 API 设置。",
                                    "Run “Test connection” first; saving is enabled after it passes.",
                                ))
                                    .font(f_label())
                                    .color(o.faint)
                                    .wrap(),
                            }
                        })
                        .child(
                            text(tr(
                                "设置仅在点击保存后生效；连接测试通过后才能保存。",
                                "Changes apply after saving; saving is enabled after the connection test passes.",
                            ))
                                .font(f_small())
                                .color(o.faint),
                        ),
                )
                .child(
                    ui_button(
                        "api-clear-key",
                        tr("清除 Key", "Clear key"),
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
                        tr("保存 API 设置", "Save API settings"),
                        Some(&ic::CHECK),
                        true,
                        s.busy
                            || s.api_test_sig.as_deref()
                                != Some(s.api_test_signature().as_str())
                            || s.api_test_ok != Some(true),
                        o,
                    )
                    .on_press(|s: &mut State| s.save_api_settings()),
                ),
        );
    api_card = api_card.child(
        text(tr(
            "OpenAI 兼容示例：OpenCode Go https://opencode.ai/inference/go/openai/v1（默认）；DeepSeek https://api.deepseek.com/v1；本地服务 http://127.0.0.1:11434/v1。",
            "OpenAI-compatible examples: OpenCode Go https://opencode.ai/inference/go/openai/v1 (default); DeepSeek https://api.deepseek.com/v1; local server http://127.0.0.1:11434/v1.",
        ))
            .font(f_small())
            .color(o.faint)
            .wrap(),
    );
    // 偏好设置 → 外观 + 输入与会话
    let ui = &s.settings["ui"];
    let saved_size = ui["font_size"].as_f64().unwrap_or(13.5);
    let saved_family = if ui["font_family"].as_str() == Some("mono") {
        tr("等宽 · IBM Plex Mono", "Mono · IBM Plex Mono")
    } else {
        tr("无衬线 · Inter", "Sans · Inter")
    };
    let saved_language = match s.settings["preferences"]["language"].as_str().unwrap_or("zh") {
        "en" => "English",
        _ => "中文",
    };
    let saved_theme = match s.settings["preferences"]["theme"].as_str().unwrap_or("opencode") {
        "everforest" => "Everforest Dark",
        "light" => tr("浅色", "Light"),
        _ => "OpenCode Dark",
    };
    let saved_zoom = s.settings["preferences"]["zoom"]
        .as_f64()
        .unwrap_or(1.0)
        .clamp(0.8, 1.5)
        * 100.0;
    let appearance_summary = format!(
        "{saved_language} · {saved_theme} · {saved_zoom:.0}% · {saved_size:.1} pt · {saved_family}"
    );
    let appearance_card = ui_card(o)
        .key("pref-appearance-card")
        .padding(16.0)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::APPEARANCE, 16.0).color(o.accent))
                .child(
                    text(tr("外观", "Appearance"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    text(appearance_summary)
                        .font(f_small())
                        .color(o.faint)
                        .truncate(),
                ),
        )
        .child(
            text(tr(
                "语言、主题、缩放与字体；保存后立即应用到全部页面、会话与输入框。",
                "Language, theme, zoom and typography; applied to every page, session and composer after saving.",
            ))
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
                    text(tr("语言", "Language"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button(
                        "pref-lang-zh",
                        "中文",
                        None,
                        s.pref_language == "zh",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.pref_language = "zh".to_owned();
                    }),
                )
                .child(
                    ui_button(
                        "pref-lang-en",
                        "English",
                        None,
                        s.pref_language == "en",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.pref_language = "en".to_owned();
                    }),
                )
                .child(
                    text(tr("立即切换导航、会话与设置文案", "Switches navigation, sessions and settings copy"))
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0)
                        .wrap(),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .flex_wrap()
                .child(
                    text(tr("主题", "Theme"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button(
                        "pref-theme-everforest",
                        "Everforest Dark",
                        None,
                        s.pref_theme == "everforest",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.pref_theme = "everforest".to_owned();
                    }),
                )
                .child(
                    ui_button(
                        "pref-theme-opencode",
                        "OpenCode Dark",
                        None,
                        s.pref_theme == "opencode",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.pref_theme = "opencode".to_owned();
                    }),
                )
                .child(
                    ui_button(
                        "pref-theme-light",
                        tr("浅色", "Light"),
                        None,
                        s.pref_theme == "light",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.pref_theme = "light".to_owned();
                    }),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("缩放", "Zoom"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button("pref-zoom-out", "−", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            s.pref_zoom = ((s.pref_zoom - 0.05).clamp(0.8, 1.5) * 100.0).round() / 100.0;
                        }),
                )
                .child(
                    text(format!("{:.0}%", s.pref_zoom * 100.0))
                        .font(f_label())
                        .color(o.text)
                        .w(52.0),
                )
                .child(
                    ui_button("pref-zoom-in", "+", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            s.pref_zoom = ((s.pref_zoom + 0.05).clamp(0.8, 1.5) * 100.0).round() / 100.0;
                        }),
                )
                .child(
                    ui_button("pref-zoom-reset", "100%", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| s.pref_zoom = 1.0),
                )
                .child(
                    text(tr("80%–150%，5% 步进；缩放整个界面", "80%–150%, 5% steps; scales the whole UI"))
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0)
                        .wrap(),
                ),
        )
        .child(hairline("pref-appearance-rule", o.border_weak))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("字号 (pt)", "Font size (pt)"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_input(
                        &s.ui_font_size,
                        "ui-font-size",
                        tr("界面字号", "UI font size"),
                        "11 - 20",
                        o,
                        |s: &mut State| &mut s.ui_font_size,
                    )
                    .w(110.0),
                )
                .child(
                    ui_button("ui-font-dec", "A-", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            let current = s
                                .ui_font_size
                                .text
                                .trim()
                                .parse::<f64>()
                                .unwrap_or(13.5);
                            s.ui_font_size
                                .replace_text(format!("{:.1}", (current - 0.5).clamp(11.0, 20.0)));
                        }),
                )
                .child(
                    ui_button("ui-font-inc", "A+", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            let current = s
                                .ui_font_size
                                .text
                                .trim()
                                .parse::<f64>()
                                .unwrap_or(13.5);
                            s.ui_font_size
                                .replace_text(format!("{:.1}", (current + 0.5).clamp(11.0, 20.0)));
                        }),
                )
                .child(
                    text(tr(
                        "范围 11–20 pt，默认 13.5 pt",
                        "Range 11–20 pt, default 13.5 pt",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("字族", "Font family"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button(
                        "ui-font-sans",
                        tr("无衬线 · Inter", "Sans · Inter"),
                        None,
                        s.ui_font_family == "sans",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.ui_font_family = "sans".to_owned();
                    }),
                )
                .child(
                    ui_button(
                        "ui-font-mono",
                        tr("等宽 · IBM Plex Mono", "Mono · IBM Plex Mono"),
                        None,
                        s.ui_font_family == "mono",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.ui_font_family = "mono".to_owned();
                    }),
                ),
        );
    let behavior_card = ui_card(o)
        .key("pref-behavior-card")
        .padding(16.0)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::SLIDERS, 16.0).color(o.accent))
                .child(
                    text(tr("输入与会话", "Composer & sessions"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    text(tr("路线 B 会话输入与排队偏好", "Route B composer & queue preferences"))
                        .font(f_small())
                        .color(o.faint),
                ),
        )
        .child(
            text(tr(
                "以下选项对应移植自 OpenCode Rune 的输入框、历史召回、排队与停止行为；保存后立即生效。",
                "These options control the OpenCode Rune composer, history recall, queue and stop behaviour; applied immediately after saving.",
            ))
            .font(f_body())
            .color(o.muted)
            .wrap(),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .flex_wrap()
                .child(
                    text(tr("发送按键", "Send key"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button(
                        "pref-send-enter",
                        tr("Enter 发送", "Enter sends"),
                        None,
                        s.pref_send_shortcut == "enter",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.pref_send_shortcut = "enter".to_owned();
                    }),
                )
                .child(
                    ui_button(
                        "pref-send-ctrl-enter",
                        tr("Ctrl+Enter 发送", "Ctrl+Enter sends"),
                        None,
                        s.pref_send_shortcut == "ctrl_enter",
                        s.busy,
                        o,
                    )
                    .h(32.0)
                    .on_press(|s: &mut State| {
                        s.pref_send_shortcut = "ctrl_enter".to_owned();
                    }),
                )
                .child(
                    text(if s.pref_send_shortcut == "ctrl_enter" {
                        tr(
                            "Enter 换行，Ctrl/⌘+Enter 发送",
                            "Enter inserts newline; Ctrl/⌘+Enter sends",
                        )
                    } else {
                        tr(
                            "Enter 发送，Shift+Enter 换行",
                            "Enter sends; Shift+Enter inserts newline",
                        )
                    })
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0)
                    .wrap(),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("输入框最大行数", "Composer max lines"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button("pref-lines-dec", "−", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            s.pref_max_lines = s.pref_max_lines.saturating_sub(1).max(2);
                        }),
                )
                .child(
                    text(format!("{}", s.pref_max_lines))
                        .font(f_label())
                        .color(o.text)
                        .w(32.0),
                )
                .child(
                    ui_button("pref-lines-inc", "+", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            s.pref_max_lines = (s.pref_max_lines + 1).min(16);
                        }),
                )
                .child(
                    text(tr(
                        "自动增高上限（2–16 行），超出后内部滚动",
                        "Auto-grow cap (2–16 lines), then scrolls internally",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0)
                    .wrap(),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("↑/↓ 历史召回", "↑/↓ history recall"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button(
                        "pref-history-toggle",
                        if s.pref_history_enabled {
                            tr("开", "On")
                        } else {
                            tr("关", "Off")
                        },
                        None,
                        s.pref_history_enabled,
                        s.busy,
                        o,
                    )
                    .h(30.0)
                    .px(12.0)
                    .on_press(|s: &mut State| {
                        s.pref_history_enabled = !s.pref_history_enabled;
                    }),
                )
                .child(
                    text(tr(
                        "输入框为空时按 ↑ 召回上次提问，↓ 恢复未发送草稿",
                        "↑ recalls prompts when empty; ↓ restores the unsent draft",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0)
                    .wrap(),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("生成中允许排队", "Queue while running"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button(
                        "pref-queue-toggle",
                        if s.pref_queue_enabled {
                            tr("开", "On")
                        } else {
                            tr("关", "Off")
                        },
                        None,
                        s.pref_queue_enabled,
                        s.busy,
                        o,
                    )
                    .h(30.0)
                    .px(12.0)
                    .on_press(|s: &mut State| {
                        s.pref_queue_enabled = !s.pref_queue_enabled;
                    }),
                )
                .child(
                    text(tr(
                        "生成中继续发送会进入排队条，完成后自动发送下一条",
                        "Prompts sent while running join a queue and auto-send after the current turn",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0)
                    .wrap(),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("停止/失败恢复输入", "Restore draft on stop/fail"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button(
                        "pref-restore-toggle",
                        if s.pref_restore_draft {
                            tr("开", "On")
                        } else {
                            tr("关", "Off")
                        },
                        None,
                        s.pref_restore_draft,
                        s.busy,
                        o,
                    )
                    .h(30.0)
                    .px(12.0)
                    .on_press(|s: &mut State| {
                        s.pref_restore_draft = !s.pref_restore_draft;
                    }),
                )
                .child(
                    text(tr(
                        "停止生成或发送失败时把问题放回输入框",
                        "Put the prompt back in the composer when stopped or when a send fails",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0)
                    .wrap(),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    text(tr("结果预览行数", "Preview rows"))
                        .font(f_label())
                        .color(o.muted)
                        .w(170.0),
                )
                .child(
                    ui_button("pref-preview-dec", "−", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            s.pref_preview_rows = s.pref_preview_rows.saturating_sub(1).max(2);
                        }),
                )
                .child(
                    text(format!("{}", s.pref_preview_rows))
                        .font(f_label())
                        .color(o.text)
                        .w(32.0),
                )
                .child(
                    ui_button("pref-preview-inc", "+", None, false, s.busy, o)
                        .h(30.0)
                        .px(11.0)
                        .on_press(|s: &mut State| {
                            s.pref_preview_rows = (s.pref_preview_rows + 1).min(20);
                        }),
                )
                .child(
                    text(tr(
                        "回答中最多展示的结果预览行数（2–20）",
                        "Maximum result-preview rows shown in an answer (2–20)",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0)
                    .wrap(),
                ),
        );
    let harness_card = {
        let harness_summary = harness_summary_value(&json!({
            "preset": s.harness_preset.as_str(),
            "style": s.harness_style.as_str(),
            "file_policy": s.harness_file_policy.as_str(),
            "general_knowledge": s.harness_general.as_str(),
            "citation_mode": s.harness_citation.as_str(),
        }));
        let effective = &s.settings["harness_effective"];
        let field_label = |field: &str| -> String {
            match field {
                "style" => tr("回答风格", "Style").to_owned(),
                "file_policy" => tr("文件策略", "File policy").to_owned(),
                "general_knowledge" => tr("通用知识", "General knowledge").to_owned(),
                "citation_mode" => tr("引用依据", "Citations").to_owned(),
                other => other.to_owned(),
            }
        };
        let sources_text = effective["sources"]
            .as_array()
            .map(|items| {
                items
                    .iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(" → ")
            })
            .filter(|text| !text.is_empty())
            .unwrap_or_else(|| "global".to_owned());
        let mut effective_parts = vec![format!(
            "{}{}",
            tr("生效来源：", "Sources: "),
            sources_text
        )];
        let ws_rules = effective["workspace_instructions_sources"]
            .as_array()
            .map(|items| {
                items
                    .iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(", ")
            })
            .unwrap_or_default();
        if !ws_rules.is_empty() {
            effective_parts.push(format!(
                "{}{}",
                tr("工作区规则：", "Workspace rules: "),
                ws_rules
            ));
        }
        let overridden_text = effective["overridden_fields"]
            .as_array()
            .map(|items| {
                items
                    .iter()
                    .filter_map(Value::as_str)
                    .map(field_label)
                    .collect::<Vec<_>>()
                    .join("、")
            })
            .unwrap_or_default();
        if !overridden_text.is_empty() {
            effective_parts.push(format!(
                "{}{}",
                tr("已覆盖预设字段：", "Overridden preset fields: "),
                overridden_text
            ));
        }
        let warnings_text = effective["warnings"]
            .as_array()
            .map(|items| {
                items
                    .iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join("；")
            })
            .unwrap_or_default();
        if !warnings_text.is_empty() {
            effective_parts.push(format!(
                "{}{}",
                tr("配置提示：", "Config notices: "),
                warnings_text
            ));
        }
        let effective_line = effective_parts.join(" · ");
        let tool_policy = &effective["harness"]["tool_policy"];
        let tool_effect = |key: &str, fallback: &str| {
            harness_tool_effect_label(tool_policy[key].as_str().unwrap_or(fallback))
        };
        let tool_policy_text = format!(
            "{}{} · {} · {} · {} · {} {}",
            tr("工具权限（预留）：", "Tool policy (reserved): "),
            format!("{} {}", tr("读取工作区", "read workspace"), tool_effect("read_workspace", "allow")),
            format!("{} {}", tr("本地计算", "local compute"), tool_effect("local_compute", "allow")),
            format!("{} {}", tr("下载写入", "write downloads"), tool_effect("write_downloads", "ask")),
            format!("{} {}", tr("网络", "network"), tool_effect("network", "deny")),
            tr("Shell", "Shell"),
            tool_effect("shell", "deny")
        );
        let custom_input = auto_grow(
            text_input(&s.harness_custom, f_body())
                .key("pref-harness-custom")
                .label(tr("自定义 Harness 指令", "Custom harness instructions"))
                .placeholder(
                    tr(
                        "可选：较低优先级的回复约束，例如“先给结论，再列依据；引用工作表和列名”。",
                        "Optional lower-priority instructions, e.g. “Lead with the conclusion, then evidence; cite sheets and columns”.",
                    ),
                    o.faint,
                )
                .color(o.text)
                .w_full()
                .min_h(24.0)
                .px(8.0)
                .pt(6.0)
                .pb(8.0)
                .radius(8.0)
                .fill(o.input)
                .border(1.0, o.border_weak)
                .focus_border(o.accent.alpha(0.6))
                .on_edit(|s: &mut State| &mut s.harness_custom),
            2,
            5,
        );
        ui_card(o)
            .key("pref-harness-card")
            .padding(16.0)
            .child(
                row()
                    .w_full()
                    .gap(8.0)
                    .center_y()
                    .child(icon(&ic::CODE, 16.0).color(o.accent))
                    .child(
                        text("Agent Harness")
                            .font(f_title())
                            .color(o.text)
                            .grow(1.0),
                    )
                    .child(
                        text(harness_summary)
                            .font(f_small())
                            .color(o.faint)
                            .truncate(),
                    ),
            )
            .child(
                text(tr(
                    "由 Python 后端统一解析优先级（隐私安全 > 输出契约 > Harness > 技能 > 工作区规则 > 自定义指令）；预设是配置包，保存后对新请求生效。",
                    "Resolved by the Python backend with fixed precedence (privacy > output contract > harness > skills > workspace rules > custom instructions); presets are bundles applied to new requests after saving.",
                ))
                .font(f_body())
                .color(o.muted)
                .wrap(),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .flex_wrap()
                    .child(
                        text(tr("预设", "Preset"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button(
                            "pref-harness-preset-balanced",
                            tr("标准", "Balanced"),
                            None,
                            s.harness_preset == "balanced",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| s.apply_harness_preset("balanced")),
                    )
                    .child(
                        ui_button(
                            "pref-harness-preset-data-analyst",
                            tr("数据分析", "Data analyst"),
                            None,
                            s.harness_preset == "data_analyst",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| s.apply_harness_preset("data_analyst")),
                    )
                    .child(
                        ui_button(
                            "pref-harness-preset-audit-review",
                            tr("审计复核", "Audit review"),
                            None,
                            s.harness_preset == "audit_review",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| s.apply_harness_preset("audit_review")),
                    )
                    .child(
                        ui_button(
                            "pref-harness-preset-concise",
                            tr("简洁", "Concise"),
                            None,
                            s.harness_preset == "concise",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| s.apply_harness_preset("concise")),
                    )
                    .child(
                        ui_button(
                            "pref-harness-preset-custom",
                            tr("自定义", "Custom"),
                            None,
                            s.harness_preset == "custom",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| s.apply_harness_preset("custom")),
                    ),
            )
            .child(
                text(format!(
                    "{} {} · {}",
                    tr("推荐思考强度：", "Suggested thinking effort: "),
                    harness_effort_hint(&s.harness_preset),
                    tr(
                        "预设提供配置包的默认值，单独修改字段会标记为“已覆盖预设”。",
                        "Presets set bundle defaults; changing a field marks it as overridden."
                    )
                ))
                .font(f_small())
                .color(o.faint)
                .wrap(),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .flex_wrap()
                    .child(
                        text(tr("回复语言", "Reply language"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button(
                            "pref-harness-lang-auto",
                            tr("自动", "Auto"),
                            None,
                            s.harness_language == "auto",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_language = "auto".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-lang-zh",
                            "中文",
                            None,
                            s.harness_language == "zh",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_language = "zh".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-lang-en",
                            "English",
                            None,
                            s.harness_language == "en",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_language = "en".to_owned();
                        }),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .flex_wrap()
                    .child(
                        text(tr("回答风格", "Answer style"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button(
                            "pref-harness-style-concise",
                            tr("简洁", "Concise"),
                            None,
                            s.harness_style == "concise",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_style = "concise".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-style-standard",
                            tr("标准", "Standard"),
                            None,
                            s.harness_style == "standard",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_style = "standard".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-style-detailed",
                            tr("详细", "Detailed"),
                            None,
                            s.harness_style == "detailed",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_style = "detailed".to_owned();
                        }),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .flex_wrap()
                    .child(
                        text(tr("文件策略", "File policy"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button(
                            "pref-harness-policy-optional",
                            tr("可选", "Optional"),
                            None,
                            s.harness_file_policy == "optional",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_file_policy = "optional".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-policy-preferred",
                            tr("优先使用文件", "Prefer file"),
                            None,
                            s.harness_file_policy == "preferred",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_file_policy = "preferred".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-policy-required",
                            tr("必须添加文件", "File required"),
                            None,
                            s.harness_file_policy == "required",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_file_policy = "required".to_owned();
                        }),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .flex_wrap()
                    .child(
                        text(tr("引用依据", "Citations"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button(
                            "pref-harness-citation-off",
                            tr("关闭", "Off"),
                            None,
                            s.harness_citation == "off",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_citation = "off".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-citation-recommended",
                            tr("建议", "Recommended"),
                            None,
                            s.harness_citation == "recommended",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_citation = "recommended".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-citation-required",
                            tr("必须引用", "Required"),
                            None,
                            s.harness_citation == "required",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_citation = "required".to_owned();
                        }),
                    )
                    .child(
                        text(tr(
                            "引用格式：`【依据：工作表=…；列=…；筛选/范围=…】`，后端会校验并在缺失时给出提示",
                            "Citation format: `【依据：工作表=…；列=…】`; backend validates and warns when missing",
                        ))
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0)
                        .wrap(),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .flex_wrap()
                    .child(
                        text(tr("通用知识", "General knowledge"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button(
                            "pref-harness-general-strict",
                            tr("严谨", "Strict"),
                            None,
                            s.harness_general == "strict",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_general = "strict".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-general-hybrid",
                            tr("混合", "Hybrid"),
                            None,
                            s.harness_general == "hybrid",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_general = "hybrid".to_owned();
                        }),
                    )
                    .child(
                        ui_button(
                            "pref-harness-general-open",
                            tr("开放", "Open"),
                            None,
                            s.harness_general == "open",
                            s.busy,
                            o,
                        )
                        .h(30.0)
                        .px(10.0)
                        .on_press(|s: &mut State| {
                            s.harness_general = "open".to_owned();
                        }),
                    )
                    .child(
                        text(tr(
                            "严谨=仅文件与本地结果；混合=文件优先，可解释通用概念；开放=可补充通用背景",
                            "Strict=files/local results only; Hybrid=file-first with general concepts; Open=general background allowed",
                        ))
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0)
                        .wrap(),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .child(
                        text(tr("历史消息数", "History messages"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button("pref-harness-history-dec", "−", None, false, s.busy, o)
                            .h(30.0)
                            .px(11.0)
                            .on_press(|s: &mut State| {
                                s.harness_history = s.harness_history.saturating_sub(1);
                            }),
                    )
                    .child(
                        text(format!("{}", s.harness_history))
                            .font(f_label())
                            .color(o.text)
                            .w(36.0),
                    )
                    .child(
                        ui_button("pref-harness-history-inc", "+", None, false, s.busy, o)
                            .h(30.0)
                            .px(11.0)
                            .on_press(|s: &mut State| {
                                s.harness_history = (s.harness_history + 1).min(40);
                            }),
                    )
                    .child(
                        text(tr(
                            "带入模型的历史消息上限（0–40，0=不带历史）",
                            "Prior messages included for context (0–40; 0=none)",
                        ))
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0)
                        .wrap(),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(6.0)
                    .child(
                        text(tr("历史字符预算", "History char budget"))
                            .font(f_label())
                            .color(o.muted)
                            .w(170.0),
                    )
                    .child(
                        ui_button("pref-harness-budget-dec", "−", None, false, s.busy, o)
                            .h(30.0)
                            .px(11.0)
                            .on_press(|s: &mut State| {
                                s.harness_history_budget =
                                    s.harness_history_budget.saturating_sub(1000).max(2000);
                            }),
                    )
                    .child(
                        text(format!("{}", s.harness_history_budget))
                            .font(f_label())
                            .color(o.text)
                            .w(64.0),
                    )
                    .child(
                        ui_button("pref-harness-budget-inc", "+", None, false, s.busy, o)
                            .h(30.0)
                            .px(11.0)
                            .on_press(|s: &mut State| {
                                s.harness_history_budget =
                                    (s.harness_history_budget + 1000).min(80000);
                            }),
                    )
                    .child(
                        text(tr(
                            "按字符预算截断较早历史（2000–80000）；省略部分只生成用户主题的本地摘要",
                            "Older messages are bounded by chars (2000–80000); omitted parts use a local user-topic summary only",
                        ))
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0)
                        .wrap(),
                    ),
            )
            .child(
                col()
                    .w_full()
                    .gap(4.0)
                    .child(
                        row()
                            .w_full()
                            .center_y()
                            .child(
                                text(tr("自定义指令", "Custom instructions"))
                                    .font(f_label())
                                    .color(o.muted)
                                    .grow(1.0),
                            )
                            .child(
                                text(format!(
                                    "{}/2000",
                                    s.harness_custom.text.chars().count()
                                ))
                                .font(f_small())
                                .color(o.faint),
                            ),
                    )
                    .child(custom_input),
            )
            .child(
                row()
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .child(
                        text(effective_line.clone())
                            .font(f_small())
                            .color(o.muted)
                            .grow(1.0)
                            .wrap(),
                    )
                    .child(
                        ui_button(
                            "pref-harness-preview",
                            tr("提示词预览", "Prompt preview"),
                            Some(&ic::CODE),
                            false,
                            s.busy,
                            o,
                        )
                        .h(28.0)
                        .px(9.0)
                        .on_press(|s: &mut State| s.open_harness_preview()),
                    ),
            )
            .child(
                col()
                    .w_full()
                    .gap(3.0)
                    .child(
                        text(tool_policy_text)
                            .font(f_small())
                            .color(o.faint)
                            .wrap(),
                    )
                    .child(
                        text(tr(
                            "工作区可放置 `.mgiaudit/harness.json`、`.mgiaudit/AGENTS.md` 或 `HARNESS.md`，以及 `.mgiaudit/skills/*.md`；会话头部可覆盖当前会话 Harness，`/skill`、`/compact`、`/context` 在输入框中使用。",
                            "Workspace layers: `.mgiaudit/harness.json`, `.mgiaudit/AGENTS.md`/`HARNESS.md`, `.mgiaudit/skills/*.md`; the session header can override harness for one session, and `/skill`, `/compact`, `/context` work in the composer.",
                        ))
                        .font(f_small())
                        .color(o.faint)
                        .wrap(),
                    ),
            )
    };
    let (title, subtitle, panel, panel_key) = match s.settings_section {
        SettingsSection::Appearance => (
            tr("外观", "Appearance"),
            tr(
                "自定义界面主题、语言、缩放、字号与字族。",
                "Customize the interface theme, language, zoom, type size and family.",
            ),
            col()
                .w_full()
                .gap(14.0)
                .child(appearance_card)
                .child(pref_actions(s, o)),
            "settings-panel-appearance",
        ),
        SettingsSection::Composer => (
            tr("输入与会话", "Composer & sessions"),
            tr(
                "配置发送按键、自动增高、历史召回、排队、失败恢复与结果预览行数。",
                "Configure the send key, composer growth, history recall, queueing, draft restore and preview rows.",
            ),
            col()
                .w_full()
                .gap(14.0)
                .child(behavior_card)
                .child(pref_actions(s, o)),
            "settings-panel-composer",
        ),
        SettingsSection::Harness => (
            tr("Agent Harness", "Agent Harness"),
            tr(
                "由后端权威解析预设、引用依据、通用知识、历史预算、自定义指令与工具策略。",
                "Backend-authoritative presets, citations, general knowledge, history budget, custom instructions and tool policy.",
            ),
            col()
                .w_full()
                .gap(14.0)
                .child(harness_card)
                .child(pref_actions(s, o)),
            "settings-panel-harness",
        ),
        SettingsSection::Api => (
            tr("LLM API 连接", "LLM API"),
            tr(
                "配置 OpenAI 兼容接口、模型、API Key 与思考强度；修改后请先测试连接再保存。",
                "Configure the OpenAI-compatible base URL, model, API key and thinking effort; test before saving.",
            ),
            api_card,
            "settings-panel-api",
        ),
        SettingsSection::Workspace => (
            tr("本地工作区", "Workspace"),
            tr(
                "设置工作区目录：你的原始文件与生成的脱敏/还原文件保存在此目录；会话、vault、密钥等应用状态保存在应用数据目录，不在工作区内创建杂乱文件夹。",
                "Set the workspace folder: your source files and generated masked/restored outputs live here; sessions, vaults, keys and other app state live in the app data folder instead of cluttering the workspace.",
            ),
            workspace_card,
            "settings-panel-workspace",
        ),
        SettingsSection::Audit => (
            tr("脱敏与还原日志", "Mask & restore log"),
            tr(
                "查看本机脱敏与还原操作日志，仅包含元数据，不包含原始单元格值。",
                "Review local mask/restore metadata only; original cell values are never logged.",
            ),
            audit_card(s, o),
            "settings-panel-audit",
        ),
        SettingsSection::About => (
            tr("关于 MGIAdit", "About MGIAdit"),
            tr(
                "版本、架构、隐私边界与核心能力。",
                "Version, architecture, privacy boundary and core capabilities.",
            ),
            about_card(s, o),
            "settings-panel-about",
        ),
    };
    col()
        .key("settings-content")
        .w_full()
        .max_w(760.0)
        .gap(12.0)
        .pt(4.0)
        .child(text(title).font(f_heading()).color(o.text))
        .child(text(subtitle).font(f_body()).color(o.muted).wrap())
        .child(panel.key(panel_key))
}

// ---------------------------------------------------------------------------
// App menu popover + command palette (OpenCode Rune-style shell menus)
// ---------------------------------------------------------------------------

fn palette_items(
    query: &str,
) -> Vec<(&'static Icon, &'static str, &'static str, PaletteAction)> {
    let items: Vec<(&'static Icon, &'static str, &'static str, PaletteAction)> = vec![
        (
            &ic::NEW_SESSION,
            tr("新建对话", "New chat"),
            tr("开始一个空白会话", "Start a blank session"),
            PaletteAction::NewSession,
        ),
        (
            &ic::SHIELD,
            tr("数据脱敏", "Mask data"),
            tr("Excel / Word / PDF 字段级脱敏", "Excel / Word / PDF field masking"),
            PaletteAction::Goto(Page::Mask),
        ),
        (
            &ic::ARROW_UNDO_DOWN,
            tr("数据还原", "Restore data"),
            tr("从本机 vault 一键还原", "Restore from the local vault"),
            PaletteAction::Goto(Page::Restore),
        ),
        (
            &ic::DOWNLOAD,
            tr("文件", "Files"),
            tr("浏览工作区文件与生成结果", "Browse workspace files and outputs"),
            PaletteAction::Goto(Page::Files),
        ),
        (
            &ic::APPEARANCE,
            tr("外观", "Appearance"),
            tr("主题、语言、缩放与字体", "Theme, language, zoom & fonts"),
            PaletteAction::GotoSettings(SettingsSection::Appearance),
        ),
        (
            &ic::SLIDERS,
            tr("输入与会话", "Composer & sessions"),
            tr("发送键、队列、历史与预览", "Send key, queue, history & preview"),
            PaletteAction::GotoSettings(SettingsSection::Composer),
        ),
        (
            &ic::CODE,
            tr("Agent Harness", "Agent Harness"),
            tr("预设、引用、规则与技能", "Presets, citations, rules & skills"),
            PaletteAction::GotoSettings(SettingsSection::Harness),
        ),
        (
            &ic::LOCK,
            tr("LLM API 连接", "LLM API"),
            tr("Base URL、模型、Key 与思考强度", "Base URL, model, key & effort"),
            PaletteAction::GotoSettings(SettingsSection::Api),
        ),
        (
            &ic::FOLDER,
            tr("本地工作区", "Workspace"),
            tr("工作目录与存储位置", "Workspace folder and storage"),
            PaletteAction::GotoSettings(SettingsSection::Workspace),
        ),
        (
            &ic::CHECKLIST,
            tr("脱敏与还原日志", "Mask & restore log"),
            tr("仅元数据的本机操作日志", "Local metadata-only operation log"),
            PaletteAction::GotoSettings(SettingsSection::Audit),
        ),
        (
            &ic::INFO,
            tr("关于 MGIAdit", "About MGIAdit"),
            tr("版本、架构与核心能力", "Version, architecture and capabilities"),
            PaletteAction::GotoSettings(SettingsSection::About),
        ),
        (
            &ic::APPEARANCE,
            tr("切换主题", "Cycle theme"),
            tr("OpenCode Dark / Light / Everforest", "OpenCode Dark / Light / Everforest"),
            PaletteAction::CycleTheme,
        ),
        (
            &ic::SIDEBAR,
            tr("切换侧栏", "Toggle sidebar"),
            tr("展开或收起左侧栏", "Expand or collapse the sidebar"),
            PaletteAction::ToggleSidebar,
        ),
        (
            &ic::REFRESH,
            tr("刷新", "Refresh"),
            tr("重新加载工作区与会话", "Reload workspace and sessions"),
            PaletteAction::Refresh,
        ),
        (
            &ic::HELP,
            tr("帮助", "Help"),
            tr("@ 文件引用与 / 命令用法", "@ file references and / commands"),
            PaletteAction::Help,
        ),
    ];
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return items;
    }
    items
        .into_iter()
        .filter(|(_, title, detail, _)| {
            title.to_lowercase().contains(&q) || detail.to_lowercase().contains(&q)
        })
        .collect()
}

fn app_menu_item(
    key: String,
    glyph: &'static Icon,
    label: &'static str,
    detail: &'static str,
    action: PaletteAction,
    o: Pal,
) -> El {
    row()
        .key(key)
        .role("menuitem")
        .label(format!("{label} · {detail}"))
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .w_full()
        .h(34.0)
        .px(8.0)
        .gap(9.0)
        .center_y()
        .radius(7.0)
        .fill(Color::TRANSPARENT)
        .hover_fill(o.hover)
        .press_fill(o.layer2)
        .hover_group()
        .on_press(move |s: &mut State, tx: &mut Tx| s.run_palette_action(action, tx))
        .child(icon(glyph, 16.0).color(o.muted).group_color(o.text))
        .child(
            text(label)
                .font(f_label())
                .color(o.fg_soft)
                .group_color(o.text)
                .grow(1.0)
                .truncate(),
        )
        .child(text(detail).font(f_small()).color(o.faint).truncate())
}

fn effort_label(value: &str) -> &'static str {
    match value {
        "minimal" => tr("最低", "Minimal"),
        "low" => tr("低", "Low"),
        "medium" => tr("中", "Medium"),
        "high" => tr("高", "High"),
        _ => tr("默认", "Default"),
    }
}

fn model_menu_popover(s: &State, o: Pal) -> El {
    let current_model = s.settings["llm"]["model"]
        .as_str()
        .unwrap_or("")
        .trim()
        .to_owned();
    let current_effort = s.settings["llm"]["reasoning_effort"]
        .as_str()
        .unwrap_or("")
        .to_owned();
    let query = s.model_query.text.trim().to_lowercase();
    let filtered: Vec<String> = s
        .model_options
        .iter()
        .filter(|model| query.is_empty() || model.to_lowercase().contains(&query))
        .cloned()
        .collect();

    let mut list = col().w_full().gap(2.0);
    if filtered.is_empty() {
        let empty = if s.model_options_loading {
            tr("正在获取模型列表…", "Loading models…").to_owned()
        } else if !query.is_empty() {
            tr("没有匹配的模型", "No matching models").to_owned()
        } else {
            tr(
                "暂无可用模型列表；请在设置中检查 API 连接。",
                "No models available; check the API connection in Settings.",
            )
            .to_owned()
        };
        list = list.child(
            text(empty)
                .font(f_small())
                .color(o.faint)
                .w_full()
                .px(6.0)
                .py(10.0)
                .wrap(),
        );
    } else {
        for (idx, model) in filtered.iter().take(80).enumerate() {
            let selected = model == &current_model;
            let model_click = model.clone();
            let mut item = row()
                .key(format!("model-opt-{idx}"))
                .role("button")
                .label(model.clone())
                .focusable(true)
                .press_on_return()
                .cursor(Cursor::Pointer)
                .w_full()
                .h(32.0)
                .px(8.0)
                .gap(8.0)
                .center_y()
                .radius(7.0)
                .fill(if selected { o.layer2 } else { Color::TRANSPARENT })
                .hover_fill(o.pick_hover)
                .press_fill(o.layer2)
                .on_press(move |s: &mut State, _tx: &mut Tx| {
                    s.select_llm_model(model_click.clone());
                })
                .child(
                    icon(&ic::MODELS, 15.0)
                        .color(if selected { o.accent } else { o.muted }),
                )
                .child(
                    text(model.clone())
                        .font(f_body())
                        .color(o.text)
                        .grow(1.0)
                        .truncate(),
                );
            if selected {
                item = item.child(icon(&ic::CHECK, 15.0).color(o.accent));
            }
            list = list.child(item);
        }
    }

    let mut effort_row = row().w_full().gap(6.0).flex_wrap();
    for (value, key, label) in [
        ("", "model-effort-default", tr("默认", "Default")),
        ("minimal", "model-effort-minimal", tr("最低", "Minimal")),
        ("low", "model-effort-low", tr("低", "Low")),
        ("medium", "model-effort-medium", tr("中", "Medium")),
        ("high", "model-effort-high", tr("高", "High")),
    ] {
        let selected = current_effort == value;
        let value_owned = value.to_owned();
        effort_row = effort_row.child(
            ui_button(key, label, None, selected, s.busy, o)
                .h(28.0)
                .px(10.0)
                .on_press(move |s: &mut State, _tx: &mut Tx| {
                    s.select_reasoning_effort(value_owned.clone());
                }),
        );
    }

    let scroll = col()
        .key("model-menu-scroll")
        .w_full()
        .max_h(230.0)
        .min_h(0.0)
        .scroll(ScrollSpec { stick_bottom: false })
        .child(list)
        .scroll_bar_styled(
            rune_kit::ScrollBarStyle::native(o.border, o.muted)
                .inside()
                .always_visible(),
        );

    col()
        .key("model-menu")
        .role("menu")
        .label(tr("选择模型与思考强度", "Choose model & thinking effort"))
        .w(340.0)
        .padding(8.0)
        .gap(6.0)
        .radius(12.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(18.0, 36.0, Color::BLACK.alpha(0.42))
        .transition(Transition::none())
        .anchored_fit("task-model", Side::Top, Align::End, 8.0)
        .modal(true, |s: &mut State| s.model_menu_open = false)
        .child(
            row()
                .w_full()
                .px(4.0)
                .gap(6.0)
                .center_y()
                .child(icon(&ic::MODELS, 14.0).color(o.accent))
                .child(
                    text(tr("模型", "Model"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    text(current_model.clone())
                        .font(f_small())
                        .color(o.faint)
                        .truncate(),
                ),
        )
        .child(
            ui_input(
                &s.model_query,
                "model-filter",
                tr("筛选模型", "Filter models"),
                tr("输入关键词筛选模型…", "Type to filter models…"),
                o,
                |s: &mut State| &mut s.model_query,
            )
            .w_full(),
        )
        .child(scroll)
        .child(hairline("model-menu-rule", o.border_weak))
        .child(
            row()
                .w_full()
                .px(4.0)
                .gap(6.0)
                .center_y()
                .child(
                    text(tr("思考强度", "Thinking effort"))
                        .font(f_label())
                        .color(o.muted)
                        .grow(1.0),
                )
                .child(
                    text(effort_label(&current_effort))
                        .font(f_small())
                        .color(o.faint),
                ),
        )
        .child(effort_row)
        .child(hairline("model-menu-rule-2", o.border_weak))
        .child(
            ui_button(
                "model-open-settings",
                tr("模型与 API 连接设置…", "Model & API connection settings…"),
                Some(&ic::SETTINGS_GEAR),
                false,
                s.busy,
                o,
            )
            .w_full()
            .h(32.0)
            .on_press(|s: &mut State, tx: &mut Tx| {
                s.model_menu_open = false;
                s.page = Page::Settings;
                s.settings_section = SettingsSection::Api;
                s.notice = None;
                tx.color_motion(Spring::new(0.18, 0.0));
                tx.motion(Spring::new(0.26, 0.0));
                tx.instant();
            }),
        )
}

fn approval_menu_popover(s: &State, o: Pal) -> El {
    let current = s.settings["approval_mode"].as_str().unwrap_or("auto");
    let options = [
        (
            "ask",
            tr("始终询问", "Always ask"),
            tr(
                "沙盒写入、命令执行与导出，每次都需要你确认。",
                "Ask before every sandbox write, shell command and export.",
            ),
            false,
        ),
        (
            "auto",
            tr("自动批准（推荐）", "Auto-approve (recommended)"),
            tr(
                "沙盒内操作自动批准；仅在可能覆盖工作区已有文件等风险操作时确认。",
                "Sandbox operations are auto-approved; confirm only risky actions such as overwriting an existing workspace file.",
            ),
            false,
        ),
        (
            "full",
            tr("完全自动（不再询问）", "Full auto (no prompts)"),
            tr(
                "所有工具调用自动批准；仍受沙盒隔离与受控导出边界约束。",
                "Approve every tool call without asking; sandbox isolation and controlled-export limits still apply.",
            ),
            false,
        ),
    ];
    let mut menu = col()
        .key("approval-menu")
        .role("menu")
        .label(tr("审批模式", "Approval mode"))
        .w(350.0)
        .padding(6.0)
        .gap(2.0)
        .radius(12.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(18.0, 36.0, Color::BLACK.alpha(0.42))
        .transition(Transition::none())
        .anchored_fit("task-approval", Side::Top, Align::Start, 8.0)
        .modal(true, |s: &mut State| s.approval_menu_open = false);
    for (value, title, desc, danger) in options {
        let selected = current == value;
        let value_owned = value.to_owned();
        let mut item = row()
            .key(format!("approval-mode-{value}"))
            .role("menuitemradio")
            .label(title)
            .focusable(true)
            .press_on_return()
            .cursor(Cursor::Pointer)
            .w_full()
            .min_h(52.0)
            .px(8.0)
            .py(6.0)
            .gap(10.0)
            .center_y()
            .radius(8.0)
            .fill(if selected { o.layer2 } else { Color::TRANSPARENT })
            .hover_fill(o.pick_hover)
            .press_fill(o.layer2)
            .on_press(move |s: &mut State, _tx: &mut Tx| {
                s.select_approval_mode(&value_owned);
            })
            .child(
                icon(&ic::SHIELD, 17.0).color(if danger { o.danger } else { o.muted }),
            )
            .child(
                col()
                    .grow(1.0)
                    .min_w(0.0)
                    .gap(2.0)
                    .child(text(title).font(f_label()).color(o.text))
                    .child(text(desc).font(f_small()).color(o.muted).wrap()),
            );
        if selected {
            item = item.child(icon(&ic::CHECK, 15.0).color(o.accent));
        }
        menu = menu.child(item);
    }
    menu
}

fn approval_modal(pending: &Value, o: Pal) -> El {
    let tool = pending.get("tool").and_then(Value::as_str).unwrap_or("");
    let tool_label = match tool {
        "sandbox_bash" => tr("在沙盒中执行 shell 命令", "Run shell command in sandbox"),
        "sandbox_write" => tr("写入沙盒工作区文件", "Write file in sandbox workspace"),
        "sandbox_export" => tr("导出文件到工作区", "Export file to workspace"),
        _ => tool,
    };
    let summary = pending
        .get("summary")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let detail = pending
        .get("detail")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let mut dialog = col()
        .key("approval-dialog")
        .role("dialog")
        .label(tr("需要你的批准", "Approval required"))
        .w(540.0)
        .gap(12.0)
        .padding(20.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(20.0, 42.0, Color::BLACK.alpha(0.32))
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::WARNING, 17.0).color(o.accent))
                .child(
                    text(tr("需要你的批准", "Approval required"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    text(tool_label)
                        .font(f_small())
                        .color(o.muted),
                ),
        )
        .child(
            text(if ui_language_en() {
                "The agent wants to run a potentially sensitive operation. Approve this call once, or reject it."
            } else {
                "Agent 请求执行可能影响文件的操作。批准仅对本次调用生效，也可以拒绝。"
            })
            .font(f_body())
            .color(o.muted)
            .wrap(),
        );
    if !summary.is_empty() {
        dialog = dialog.child(
            text(summary)
                .font(f_label())
                .color(o.text)
                .wrap(),
        );
    }
    if !detail.is_empty() {
        dialog = dialog.child(
            col()
                .w_full()
                .min_w(0.0)
                .padding(10.0)
                .radius(8.0)
                .fill(o.input)
                .border(1.0, o.border_weak)
                .child(text(detail).font(f_mono()).color(o.text).wrap()),
        );
    }
    dialog = dialog.child(
        row()
            .w_full()
            .gap(8.0)
            .center_y()
            .child(
                text(tr(
                    "可在输入框的“审批”菜单中调整审批策略。",
                    "Change this behavior from the approval menu in the composer.",
                ))
                .font(f_small())
                .color(o.faint)
                .grow(1.0)
                .wrap(),
            )
            .child(
                ui_button("approval-deny", tr("拒绝", "Deny"), None, false, false, o)
                    .on_press(|s: &mut State, tx: &mut Tx| s.resolve_approval(false, tx)),
            )
            .child(
                ui_button(
                    "approval-approve",
                    tr("批准一次", "Approve once"),
                    Some(&ic::CHECK),
                    true,
                    false,
                    o,
                )
                .on_press(|s: &mut State, tx: &mut Tx| s.resolve_approval(true, tx)),
            ),
    );
    modal_backdrop(dialog)
}

fn app_menu_popover(s: &State, o: Pal) -> El {
    let mut menu = col()
        .key("app-menu")
        .role("menu")
        .label(tr("应用菜单", "Application menu"))
        .w(286.0)
        .padding(6.0)
        .gap(1.0)
        .radius(11.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(18.0, 36.0, Color::BLACK.alpha(0.42))
        .transition(Transition::none())
        .anchored_fit("top-menu", Side::Bottom, Align::Start, 6.0)
        .modal(true, |s: &mut State| s.close_app_menu())
        .child(
            row()
                .w_full()
                .h(28.0)
                .px(8.0)
                .gap(7.0)
                .center_y()
                .child(
                    text("MGIADIT")
                        .font(ui_style(10.5, 650.0, 13.0, false))
                        .color(o.faint),
                )
                .child(
                    text(format!("v{} · Local Privacy Agent", s.app_version))
                        .font(f_small())
                        .color(o.faint)
                        .grow(1.0)
                        .truncate(),
                ),
        );
    for (idx, (glyph, label, detail, action)) in [
        (
            &ic::NEW_SESSION,
            tr("新建对话", "New chat"),
            tr("开始新会话", "New session"),
            PaletteAction::NewSession,
        ),
        (
            &ic::SHIELD,
            tr("数据脱敏", "Mask data"),
            tr("Excel / Word / PDF", "Excel / Word / PDF"),
            PaletteAction::Goto(Page::Mask),
        ),
        (
            &ic::ARROW_UNDO_DOWN,
            tr("数据还原", "Restore data"),
            tr("本机 vault 还原", "Vault restore"),
            PaletteAction::Goto(Page::Restore),
        ),
        (
            &ic::DOWNLOAD,
            tr("文件", "Files"),
            tr("工作区文件", "Workspace files"),
            PaletteAction::Goto(Page::Files),
        ),
        (
            &ic::SETTINGS_GEAR,
            tr("设置", "Settings"),
            tr("外观、API、Harness", "Appearance, API, Harness"),
            PaletteAction::GotoSettings(SettingsSection::Appearance),
        ),
        (
            &ic::APPEARANCE,
            tr("切换主题", "Cycle theme"),
            tr("OpenCode / Light / Everforest", "OpenCode / Light / Everforest"),
            PaletteAction::CycleTheme,
        ),
        (
            &ic::INFO,
            tr("关于 MGIAdit", "About MGIAdit"),
            tr("版本与能力", "Version & features"),
            PaletteAction::GotoSettings(SettingsSection::About),
        ),
    ]
    .into_iter()
    .enumerate()
    {
        menu = menu.child(app_menu_item(
            format!("app-menu-{idx}"),
            glyph,
            label,
            detail,
            action,
            o,
        ));
    }
    menu = menu
        .child(hairline("app-menu-rule", o.border_weak))
        .child(app_menu_item(
            "app-menu-palette".to_owned(),
            &ic::MAGNIFYING_GLASS,
            tr("命令面板", "Command palette"),
            tr("搜索功能与设置", "Search features & settings"),
            PaletteAction::OpenPalette,
            o,
        ));
    menu
}

fn palette_modal(s: &State, o: Pal) -> El {
    let query = s.palette_query.text.clone();
    let items = palette_items(&query);
    let item_count = items.len();
    let active_row = if item_count == 0 {
        0
    } else {
        s.palette_index.min(item_count - 1)
    };
    let mut rows = col().w_full().gap(2.0);
    if items.is_empty() {
        rows = rows.child(
            col()
                .w_full()
                .padding(22.0)
                .center()
                .child(
                    text(tr("没有匹配的命令或设置", "No matching commands or settings"))
                        .font(f_label())
                        .color(o.muted),
                ),
        );
    } else {
        for (idx, (glyph, label, detail, action)) in items.into_iter().enumerate() {
            rows = rows.child(
                row()
                    .key(format!("palette-item-{idx}"))
                    .role("option")
                    .label(format!("{label} · {detail}"))
                    .focusable(true)
                    .press_on_return()
                    .cursor(Cursor::Pointer)
                    .w_full()
                    .h(38.0)
                    .px(10.0)
                    .gap(10.0)
                    .center_y()
                    .radius(8.0)
                    .fill(if idx == active_row {
                        o.hover
                    } else {
                        Color::TRANSPARENT
                    })
                    .hover_fill(o.hover)
                    .press_fill(o.layer2)
                    .hover_group()
                    .on_press(move |s: &mut State, tx: &mut Tx| {
                        s.run_palette_action(action, tx)
                    })
                    .child(icon(glyph, 17.0).color(o.muted).group_color(o.text))
                    .child(
                        text(label)
                            .font(f_label())
                            .color(o.text)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(text(detail).font(f_small()).color(o.faint).truncate()),
            );
        }
    }
    let scroll = col()
        .key("palette-scroll")
        .w_full()
        .max_h(392.0)
        .min_h(0.0)
        .scroll(ScrollSpec { stick_bottom: false })
        .child(rows)
        .scroll_bar_styled(
            rune_kit::ScrollBarStyle::native(o.border, o.muted)
                .inside()
                .always_visible(),
        );
    let dialog = col()
        .key("palette-dialog")
        .role("dialog")
        .label(tr("命令面板", "Command palette"))
        .w(600.0)
        .gap(6.0)
        .padding(8.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(24.0, 48.0, Color::BLACK.alpha(0.45))
        .modal_tx(true, |s: &mut State, _tx: &mut Tx| s.close_palette())
        .on_escape(|s: &mut State, _tx: &mut Tx| s.close_palette())
        .child(
            row()
                .w_full()
                .h(42.0)
                .px(8.0)
                .gap(8.0)
                .center_y()
                .child(icon(&ic::MAGNIFYING_GLASS, 17.0).color(o.muted))
                .child(
                    text_input(&s.palette_query, f_body())
                        .key("palette-input")
                        .label(tr("搜索命令或设置", "Search commands or settings"))
                        .placeholder(
                            tr("搜索功能、页面与设置…", "Search features, pages and settings…"),
                            o.faint,
                        )
                        .color(o.text)
                        .grow(1.0)
                        .h(34.0)
                        .px(6.0)
                        .radius(8.0)
                        .fill(Color::TRANSPARENT)
                        .border(0.0, Color::TRANSPARENT)
                        .focus_border(Color::TRANSPARENT)
                        .on_edit(|s: &mut State| s.palette_edit_changed())
                        .on_key_preview(|s: &mut State, ev: &KeyEvent, tx: &mut Tx| {
                            let count = palette_items(&s.palette_query.text).len();
                            if count == 0 {
                                return false;
                            }
                            match &ev.key {
                                Key::Down => {
                                    s.palette_index = (s.palette_index + 1) % count;
                                    tx.scroll_into_view_in(
                                        "palette-scroll",
                                        format!("palette-item-{}", s.palette_index),
                                    );
                                    tx.instant();
                                    true
                                }
                                Key::Up => {
                                    s.palette_index = if s.palette_index == 0 {
                                        count - 1
                                    } else {
                                        s.palette_index - 1
                                    };
                                    tx.scroll_into_view_in(
                                        "palette-scroll",
                                        format!("palette-item-{}", s.palette_index),
                                    );
                                    tx.instant();
                                    true
                                }
                                Key::Enter => {
                                    let idx = s.palette_index.min(count - 1);
                                    let action = palette_items(&s.palette_query.text)
                                        .get(idx)
                                        .map(|item| item.3);
                                    if let Some(action) = action {
                                        s.run_palette_action(action, tx);
                                        true
                                    } else {
                                        false
                                    }
                                }
                                _ => false,
                            }
                        }),
                ),
        )
        .child(hairline("palette-rule", o.border_weak))
        .child(scroll)
        .child(
            row()
                .w_full()
                .h(24.0)
                .px(8.0)
                .center_y()
                .child(
                    text(tr(
                        "↑↓ 选择 · Enter 执行 · Esc 关闭",
                        "↑↓ select · Enter runs · Esc closes",
                    ))
                    .font(f_small())
                    .color(o.faint)
                    .grow(1.0),
                ),
        );
    modal_backdrop(dialog)
}

// ---------------------------------------------------------------------------
// In-app file picker (works without XDG desktop portal)
// ---------------------------------------------------------------------------

fn picker_modal(s: &State, o: Pal) -> Option<El> {
    let picker = s.picker.as_ref()?;
    let purpose = picker.purpose;
    let cwd = picker.cwd.clone();
    let filter_query = picker.filter.text.clone();
    let all_entries = picker.entries.clone();
    let total_in_dir = all_entries.len();
    let matched_count = all_entries
        .iter()
        .filter(|entry| picker_name_matches(&entry.name, &filter_query))
        .count();
    const PICKER_VISIBLE_LIMIT: usize = 600;
    let visible_len = matched_count.min(PICKER_VISIBLE_LIMIT);
    let entries: Vec<PickerEntry> = all_entries
        .into_iter()
        .filter(|entry| picker_name_matches(&entry.name, &filter_query))
        .take(PICKER_VISIBLE_LIMIT)
        .collect();
    let error = picker.error.clone();

    let path_row = row()
        .w_full()
        .gap(6.0)
        .center_y()
        .child(
            ui_icon_button(
                "picker-up",
                &ic::CHEVRON_LEFT,
                tr("上一级目录", "Parent folder"),
                false,
                o.muted,
                o,
            )
                .on_press(|s: &mut State| s.picker_up()),
        )
        .child(
            text_input(&picker.path_edit, f_mono())
                .key("picker-path")
                .label(tr("目录路径", "Folder path"))
                .placeholder(
                    tr(
                        "输入 Windows 目录路径（如 C:\\Users\\...）后回车",
                        "Type a Windows folder path (e.g. C:\\Users\\...) and press Enter",
                    ),
                    o.faint,
                )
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
            ui_button("picker-go", tr("转到", "Go"), None, false, false, o).on_press(|s: &mut State| {
                let raw = s
                    .picker
                    .as_ref()
                    .map(|p| p.path_edit.text.clone())
                    .unwrap_or_default();
                s.set_picker_dir(PathBuf::from(raw.trim()));
            }),
        );

    let filter_row = row()
        .w_full()
        .gap(8.0)
        .center_y()
        .child(
            text_input(&picker.filter, f_body())
                .key("picker-filter")
                .label(tr("筛选文件", "Filter files"))
                .placeholder(
                    tr("按文件名筛选，空格分隔多个关键词", "Filter by name; space-separated keywords"),
                    o.faint,
                )
                .color(o.text)
                .grow(1.0)
                .h(32.0)
                .px(10.0)
                .radius(8.0)
                .fill(o.input)
                .border(1.0, o.border_weak)
                .focus_border(o.accent)
                .on_edit(|s: &mut State| &mut s.picker.as_mut().unwrap().filter),
        )
        .child(
            text(if filter_query.trim().is_empty() {
                format!("{total_in_dir}")
            } else {
                format!("{matched_count} / {total_in_dir}")
            })
            .font(f_small())
            .color(o.faint),
        );

    let workspace_root = s.settings["workspace"]["root"]
        .as_str()
        .map(PathBuf::from)
        .unwrap_or_else(default_workspace_dir);
    let mut shortcuts = row().w_full().gap(6.0).flex_wrap();
    let mut shortcut_items: Vec<(String, PathBuf)> = Vec::new();
    // Expose every actually mounted Windows drive plus the Windows user home.
    for (label, path) in windows_drive_shortcuts() {
        if !shortcut_items.iter().any(|(_, p)| p == &path) {
            shortcut_items.push((label, path));
        }
    }
    if let Some(user) = windows_user_dir()
        && picker_dir_allowed(&user)
        && user.is_dir()
        && !shortcut_items.iter().any(|(_, p)| p == &user)
    {
        shortcut_items.push((tr("Windows 主目录", "Windows home").to_owned(), user));
    }
    if purpose != PickerPurpose::Folder
        && picker_dir_allowed(&workspace_root)
        && workspace_root.is_dir()
        && !shortcut_items.iter().any(|(_, p)| p == &workspace_root)
    {
        shortcut_items.push((tr("工作区", "Workspace").to_owned(), workspace_root));
    }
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
    let mut list = col().w_full().gap(2.0);
    if entries.is_empty() {
        let empty_label = if !filter_query.trim().is_empty() {
            tr("没有符合筛选条件的文件", "No files match the filter")
        } else if purpose == PickerPurpose::Folder {
            tr("此目录为空", "This folder is empty")
        } else {
            tr("此目录没有匹配的文件", "No matching files here")
        };
        list = list.child(
            col()
                .w_full()
                .padding(24.0)
                .center()
                .child(text(empty_label).font(f_label()).color(o.muted)),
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
                tr("目录", "Folder").to_owned()
            } else if entry.size < 1024 {
                format!("{} B", entry.size)
            } else if entry.size < 1024 * 1024 {
                format!("{:.1} KB", entry.size as f64 / 1024.0)
            } else {
                format!("{:.1} MB", entry.size as f64 / (1024.0 * 1024.0))
            };
            let actionable = is_dir || purpose != PickerPurpose::Folder;
            let mut item = row()
                .key(format!("picker-entry-{idx}"))
                .w_full()
                .h(32.0)
                .px(8.0)
                .gap(8.0)
                .center_y()
                .radius(6.0)
                .fill(Color::TRANSPARENT);
            if actionable {
                item = item
                    .role("button")
                    .label(name.clone())
                    .focusable(true)
                    .press_on_return()
                    .cursor(Cursor::Pointer)
                    .hover_fill(o.hover)
                    .press_fill(o.layer2)
                    .on_press(move |s: &mut State| {
                        if is_dir {
                            s.set_picker_dir(path.clone());
                        } else {
                            s.picker_choose(path.clone());
                        }
                    });
            }
            list = list.child(
                item.child(icon(glyph, 15.0).color(if is_dir { o.accent } else { o.muted }))
                    .child(
                        text(name)
                            .font(f_body())
                            .color(if actionable { o.text } else { o.muted })
                            .grow(1.0)
                            .truncate(),
                    )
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
        .child(list)
        .scroll_bar_styled(
            rune_kit::ScrollBarStyle::native(o.border, o.muted)
                .inside()
                .always_visible(),
        );

    let footer = row()
        .w_full()
        .gap(8.0)
        .center_y()
        .child(
            text(format!(
                "{}: {}",
                tr("当前目录", "Current folder"),
                windows_display_path(&cwd)
            ))
                .font(f_small())
                .color(o.faint)
                .grow(1.0)
                .truncate(),
        )
        .child(if purpose == PickerPurpose::Folder {
            ui_button(
                "picker-choose-folder",
                tr("选择此文件夹", "Choose this folder"),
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
            ui_button("picker-cancel", tr("取消", "Cancel"), None, false, false, o)
                .on_press(|s: &mut State, tx: &mut Tx| {
                    s.picker = None;
                    s.picker_direct_workspace = false;
                    tx.instant();
                }),
        );

    let mut dialog = col()
        .key("picker-dialog")
        .role("dialog")
        .label(purpose.title())
        .w(640.0)
        .h(540.0)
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
                    ui_icon_button(
                        "picker-close",
                        &ic::CLOSE,
                        tr("关闭文件选择", "Close file picker"),
                        false,
                        o.muted,
                        o,
                    )
                        .on_press(|s: &mut State, tx: &mut Tx| {
                            s.picker = None;
                            tx.instant();
                        }),
                ),
        )
        .child(path_row)
        .child(filter_row)
        .child(shortcuts)
        .child(hairline("picker-rule", o.border_weak))
        .child(scroll);
    if matched_count > visible_len {
        let note = if ui_language_en() {
            format!(
                "{matched_count} items; showing the first {visible_len} — type a filter keyword to find the rest."
            )
        } else {
            format!(
                "共 {matched_count} 项，仅显示前 {visible_len} 项；输入筛选关键词可定位其余文件。"
            )
        };
        dialog = dialog.child(text(note).font(f_small()).color(o.faint));
    }
    if let Some(err) = error {
        dialog = dialog.child(
            row()
                .w_full()
                .min_w(0.0)
                .px(8.0)
                .py(6.0)
                .radius(6.0)
                .fill(o.danger.alpha(0.12))
                .border(1.0, o.danger.alpha(0.35))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .child(text(err).font(f_small()).color(o.text).wrap()),
                ),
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

fn help_modal(o: Pal) -> El {
    let mut commands = col().w_full().gap(2.0);
    for (cmd, _desc) in TASK_COMMANDS {
        commands = commands.child(
            row()
                .w_full()
                .h(28.0)
                .px(6.0)
                .gap(10.0)
                .center_y()
                .child(text((*cmd).to_owned()).font(f_mono()).color(o.accent).w(86.0))
                .child(
                    text(task_command_desc(cmd).to_owned())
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
        .label(tr(
            "帮助：@ 文件引用与 / 命令",
            "Help: @ file references and / commands",
        ))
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
                .child(
                    text(tr(
                        "帮助 · @ 文件与 / 命令",
                        "Help · @ files and / commands",
                    ))
                    .font(f_title())
                    .color(o.text)
                    .grow(1.0),
                )
                .child(
                    ui_icon_button(
                        "help-close",
                        &ic::CLOSE,
                        tr("关闭帮助", "Close help"),
                        false,
                        o.faint,
                        o,
                    )
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_help_modal(tx)),
                ),
        )
        .child(
            text(tr(
                "在输入框输入 @ 列出当前工作目录（本地工作区根目录）中的文件，输入 / 调用命令；↑↓ 选择，Enter 或 Tab 确认，Esc 关闭列表。",
                "Type @ in the composer to list files in the current working directory (workspace root), or / for commands. Use ↑↓ to choose, Enter/Tab to confirm, Esc to close.",
            ))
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
                    ui_button("help-ok", tr("知道了", "Got it"), None, true, false, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_help_modal(tx)),
                ),
        );
    modal_backdrop(dialog)
}

fn harness_preview_modal(s: &State, o: Pal) -> El {
    let dialog = col()
        .key("harness-preview-dialog")
        .role("dialog")
        .label(tr("系统提示词预览", "System prompt preview"))
        .w(760.0)
        .h(620.0)
        .gap(12.0)
        .padding(20.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(20.0, 42.0, Color::BLACK.alpha(0.32))
        .modal_tx(true, State::close_harness_preview)
        .on_escape(State::close_harness_preview)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::CODE, 18.0).color(o.accent))
                .child(
                    text(tr("系统提示词预览", "System prompt preview"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    ui_icon_button(
                        "harness-preview-close",
                        &ic::CLOSE,
                        tr("关闭提示词预览", "Close prompt preview"),
                        false,
                        o.muted,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| s.close_harness_preview(tx)),
                ),
        )
        .child(
            text(tr(
                "以下为当前全局与工作区生效配置组装出的系统提示词（不含会话消息、附件与表格数据）；修改并保存或调整工作区配置后可重新打开查看。",
                "System prompts assembled from the effective global/workspace harness (no session messages, attachments or table data). Reopen after saving or changing workspace config.",
            ))
            .font(f_small())
            .color(o.muted)
            .wrap(),
        )
        .child(
            col()
                .key("harness-preview-scroll")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec { stick_bottom: false })
                .child(
                    text(s.harness_preview_text.clone())
                        .font(f_mono())
                        .color(o.text)
                        .wrap(),
                ),
        )
        .child(
            row()
                .w_full()
                .center_y()
                .child(spacer())
                .child(
                    ui_button("harness-preview-ok", tr("关闭", "Close"), None, true, false, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_harness_preview(tx)),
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
        "{} · {} {}",
        if paused {
            tr("已暂停", "Paused")
        } else {
            tr("处理中", "Working")
        },
        tr("已用时", "elapsed"),
        s.job_elapsed
    );
    let stage_line = job.stage.trim().to_owned();
    let mut info_col = col()
        .grow(1.0)
        .min_w(0.0)
        .gap(2.0)
        .child(text(title).font(f_title()).color(o.text).truncate())
        .child(
            text(status_line)
                .font(f_small())
                .color(if paused { o.faint } else { o.muted }),
        );
    if !stage_line.is_empty() {
        info_col = info_col.child(
            text(stage_line)
                .font(f_small())
                .color(o.muted)
                .truncate(),
        );
    }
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
                    .child(info_col)
                    .child(
                        ui_button(
                            "job-pause",
                            if paused {
                                tr("继续", "Resume")
                            } else {
                                tr("暂停", "Pause")
                            },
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
                        ui_button("job-cancel", tr("取消", "Cancel"), None, false, false, o)
                            .h(32.0)
                            .px(13.0)
                            .on_press(|s: &mut State, tx: &mut Tx| s.cancel_active_job(tx)),
                    ),
            ),
    )
}

// ---------------------------------------------------------------------------
// Workspace file actions menu + rename/delete modals
// ---------------------------------------------------------------------------

fn file_menu_item(
    key: &'static str,
    glyph: &'static Icon,
    label: &'static str,
    danger: bool,
    o: Pal,
) -> El {
    let ink = if danger { o.danger } else { o.text };
    row().key(key)
        .role("menuitem")
        .label(label)
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .w_full()
        .h(32.0)
        .px(9.0)
        .gap(9.0)
        .center_y()
        .radius(7.0)
        .fill(Color::TRANSPARENT)
        .hover_fill(if danger { o.danger.alpha(0.16) } else { o.layer2 })
        .press_fill(if danger { o.danger.alpha(0.24) } else { o.hover })
        .child(icon(glyph, 15.0).color(if danger { o.danger } else { o.muted }))
        .child(text(label).font(f_label()).color(ink))
}

fn file_menu_popup(s: &State, target: &FileMenuTarget, o: Pal) -> El {
    let workspace_root = s.settings["workspace"]["root"]
        .as_str()
        .unwrap_or("")
        .trim_end_matches('/')
        .to_owned();
    let abs_path = if workspace_root.is_empty() {
        target.path.clone()
    } else {
        format!("{workspace_root}/{}", target.path)
    };
    let reveal_path = target.path.clone();
    let rename_target = target.clone();
    let delete_target = target.clone();
    col().key("file-menu")
        .role("menu")
        .label(tr("文件操作", "File actions"))
        .w(190.0)
        .padding(6.0)
        .gap(2.0)
        .radius(10.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(14.0, 28.0, Color::BLACK.alpha(0.36))
        .transition(Transition::none())
        .anchored_fit(format!("file-menu-btn-{}", target.idx), Side::Bottom, Align::End, 4.0)
        .modal(true, |s: &mut State| s.file_menu = None)
        .child(
            file_menu_item(
                "file-menu-reveal",
                &ic::FOLDER,
                tr("打开文件位置", "Open file location"),
                false,
                o,
            )
            .on_press(move |s: &mut State, tx: &mut Tx| {
                let path = reveal_path.clone();
                s.close_file_menu(tx);
                s.reveal_workspace_file(path);
            }),
        )
        .child(
            file_menu_item(
                "file-menu-copy",
                &ic::OUTLINE_COPY,
                tr("复制路径", "Copy path"),
                false,
                o,
            ).on_press(
                move |s: &mut State, tx: &mut Tx| {
                    tx.copy(abs_path.clone());
                    s.notice = Some(format!("{}: {abs_path}", tr("已复制文件路径", "Path copied")));
                    s.close_file_menu(tx);
                },
            ),
        )
        .child(
            file_menu_item(
                "file-menu-rename",
                &ic::EDIT_SMALL_2,
                tr("重命名", "Rename"),
                false,
                o,
            )
            .on_press(
                move |s: &mut State, tx: &mut Tx| {
                    s.open_rename_file(rename_target.clone(), tx);
                },
            ),
        )
        .child(
            file_menu_item(
                "file-menu-delete",
                &ic::TRASH,
                tr("删除文件", "Delete file"),
                true,
                o,
            )
            .on_press(
                move |s: &mut State, tx: &mut Tx| {
                    s.open_delete_file(delete_target.clone(), tx);
                },
            ),
        )
}

fn rename_modal(s: &State, target: &FileMenuTarget, o: Pal) -> El {
    let dialog = col()
        .key("rename-dialog")
        .role("dialog")
        .label(tr("重命名文件", "Rename file"))
        .w(460.0)
        .gap(12.0)
        .padding(20.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(20.0, 42.0, Color::BLACK.alpha(0.32))
        .modal_tx(true, State::close_rename_modal)
        .on_escape(State::close_rename_modal)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::EDIT_SMALL_2, 17.0).color(o.accent))
                .child(
                text(tr("重命名文件", "Rename file"))
                    .font(f_title())
                    .color(o.text)
                    .grow(1.0),
            )
                .child(
                    ui_icon_button(
                "rename-close",
                &ic::CLOSE,
                tr("关闭", "Close"),
                false,
                o.faint,
                o,
            )
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_rename_modal(tx)),
                ),
        )
        .child(
            text(format!("{}: {}", tr("原文件名", "Original name"), target.name))
                .font(f_small())
                .color(o.muted)
                .wrap(),
        )
        .child(
            text_input(&s.rename_edit, f_body())
                .key("rename-input")
                .label(tr("新文件名", "New filename"))
                .placeholder(tr("输入新的文件名", "Enter a new filename"), o.faint)
                .color(o.text)
                .w_full()
                .h(38.0)
                .px(10.0)
                .radius(8.0)
                .fill(o.input)
                .border(1.0, o.border_weak)
                .focus_border(o.accent)
                .on_edit(|s: &mut State| &mut s.rename_edit)
                .on_submit(|s: &mut State, tx: &mut Tx| s.confirm_rename_file(tx)),
        )
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(spacer())
                .child(
                    ui_button("rename-cancel", tr("取消", "Cancel"), None, false, false, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_rename_modal(tx)),
                )
                .child(
                    ui_button(
                        "rename-confirm",
                        tr("确认重命名", "Rename"),
                        Some(&ic::CHECK),
                        true,
                        s.busy,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| s.confirm_rename_file(tx)),
                ),
        );
    modal_backdrop(dialog)
}

fn delete_modal(target: &FileMenuTarget, o: Pal) -> El {
    let dialog = col()
        .key("delete-dialog")
        .role("dialog")
        .label(tr("删除文件", "Delete file"))
        .w(440.0)
        .gap(12.0)
        .padding(20.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(20.0, 42.0, Color::BLACK.alpha(0.32))
        .modal_tx(true, State::close_delete_modal)
        .on_escape(State::close_delete_modal)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::TRASH, 17.0).color(o.danger))
                .child(
                text(tr("删除文件", "Delete file"))
                    .font(f_title())
                    .color(o.text)
                    .grow(1.0),
            )
                .child(
                    ui_icon_button(
                    "delete-close",
                    &ic::CLOSE,
                    tr("关闭", "Close"),
                    false,
                    o.faint,
                    o,
                )
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_delete_modal(tx)),
                ),
        )
        .child(
            text(if ui_language_en() {
                format!(
                    "Delete “{}”? This cannot be undone; the file will be removed from the workspace.",
                    target.name
                )
            } else {
                format!(
                    "确定删除“{}”吗？此操作不可撤销，文件将从工作区移除。",
                    target.name
                )
            })
            .font(f_body())
            .color(o.muted)
            .wrap(),
        )
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(spacer())
                .child(
                    ui_button("delete-cancel", tr("取消", "Cancel"), None, false, false, o)
                        .on_press(|s: &mut State, tx: &mut Tx| s.close_delete_modal(tx)),
                )
                .child(
                    ui_danger_button(
                        "delete-confirm",
                        tr("确认删除", "Delete"),
                        Some(&ic::TRASH),
                        false,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| s.confirm_delete_file(tx)),
                ),
        );
    modal_backdrop(dialog)
}

fn session_delete_modal(target: &SessionDeleteTarget, o: Pal) -> El {
    let dialog = col()
        .key("session-delete-dialog")
        .role("dialog")
        .label(tr("永久删除会话", "Delete session permanently"))
        .w(460.0)
        .gap(12.0)
        .padding(20.0)
        .radius(14.0)
        .fill(o.panel)
        .border(1.0, o.border)
        .shadow(20.0, 42.0, Color::BLACK.alpha(0.32))
        .modal_tx(true, State::close_session_delete_modal)
        .on_escape(State::close_session_delete_modal)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(icon(&ic::TRASH, 17.0).color(o.danger))
                .child(
                    text(tr("永久删除会话", "Delete session permanently"))
                        .font(f_title())
                        .color(o.text)
                        .grow(1.0),
                )
                .child(
                    ui_icon_button(
                        "session-delete-close",
                        &ic::CLOSE,
                        tr("关闭", "Close"),
                        false,
                        o.faint,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| s.close_session_delete_modal(tx)),
                ),
        )
        .child(
            text(if ui_language_en() {
                format!(
                    "Permanently delete “{}”? This cannot be undone. The conversation history and its temporary OpenCode context will be removed.",
                    target.title
                )
            } else {
                format!(
                    "确定永久删除会话“{}”吗？此操作不可撤销，将删除该会话的聊天记录及其 OpenCode 临时上下文。",
                    target.title
                )
            })
            .font(f_body())
            .color(o.muted)
            .wrap(),
        )
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(spacer())
                .child(
                    ui_button(
                        "session-delete-cancel",
                        tr("取消", "Cancel"),
                        None,
                        false,
                        false,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| s.close_session_delete_modal(tx)),
                )
                .child(
                    ui_danger_button(
                        "session-delete-confirm",
                        tr("确认永久删除", "Delete permanently"),
                        Some(&ic::TRASH),
                        false,
                        o,
                    )
                    .on_press(|s: &mut State, tx: &mut Tx| s.confirm_session_delete(tx)),
                ),
        );
    modal_backdrop(dialog)
}

// ---------------------------------------------------------------------------
// Root view
// ---------------------------------------------------------------------------

fn view(s: &State, cx: &mut Cx<State>) -> El {
    cx.zoom(ui_zoom());
    session_view::set_type_scale(ui_font_scale());
    let o = pal();
    let [top, right, bottom, left] = cx.safe_area();
    let maximized = cx.is_maximized();
    let rects_changed = s.wm_board.borrow_mut().set_window_rects(
        cx.layout("main-panel"),
        cx.layout("landing-wordmark"),
        cx.layout("root"),
        cx.layout("task-composer"),
    );
    if rects_changed {
        s.wm_rev.bump();
    }

    let body = if s.page == Page::Settings {
        col()
            .key("settings-body")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .px(8.0)
            .pb(8.0)
            .pt(4.0)
            .child(
                col()
                    .key("settings-panel")
                    .w_full()
                    .grow(1.0)
                    .min_h(0.0)
                    .radius(12.0)
                    .clip_rounded(12.0)
                    .fill(o.panel)
                    .border(1.0, o.border_weak)
                    .child(settings_screen(s, o)),
            )
    } else {
        let (page_title, _page_tag) = s.page.labels();
        let page = match s.page {
            Page::Task => page_task(s, o),
            Page::Mask => page_mask(s, o),
            Page::Restore => page_restore(s, o),
            Page::Files => page_files(s, o),
            Page::Settings => page_settings(s, o),
        };

        let task_conversation =
            s.page == Page::Task && (!s.session_messages.is_empty() || s.task_phase.active());
        let mut page_wrapped = col()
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
            );
        if task_conversation {
            page_wrapped = page_wrapped.grow(1.0).min_h(0.0).h_full();
        }
        let page_wrapped = page_wrapped.child(page);

        let landing = s.page == Page::Task
            && s.session_messages.is_empty()
            && !s.task_phase.active();
        let content = if task_conversation {
            col()
                .key("content-task")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .items_center()
                .px(10.0)
                .pt(2.0)
                .pb(2.0)
                .child(page_wrapped)
        } else if landing {
            col()
                .key("content-landing")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .items_center()
                .justify_center()
                .pb(26.0)
                .child(page_wrapped)
        } else {
            col()
                .key("content-scroll")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec { stick_bottom: false })
                .items_center()
                .padding(18.0)
                .gap(12.0)
                .child(page_wrapped)
        };

        let mut main_panel = col()
            .key("main-panel")
            .grow(1.0)
            .min_w(0.0)
            .h_full()
            .min_h(0.0)
            .radius(12.0)
            .clip_rounded(12.0)
            .fill(o.panel)
            .border(1.0, o.border_weak);
        if s.page != Page::Task {
            main_panel = main_panel.child(
                row()
                    .key("main-header")
                    .w_full()
                    .h(48.0)
                    .px(14.0)
                    .gap(8.0)
                    .center_y()
                    .child(
                        ui_icon_button(
                            "page-back",
                            &ic::ARROW_LEFT,
                            tr("返回对话 (Esc)", "Back to chat (Esc)"),
                            false,
                            o.muted,
                            o,
                        )
                        .size(30.0, 30.0)
                        .on_press(|s: &mut State, tx: &mut Tx| s.return_to_task(tx)),
                    )
                    .child(icon(page_icon(s.page), 17.0).color(o.accent))
                    .child(
                        text(page_title.to_owned())
                            .font(ui_style(15.5, 600.0, 21.0, false))
                            .color(o.text)
                            .grow(1.0)
                            .truncate(),
                    )
                    .child(
                        text(if s.busy { s.busy_msg.clone() } else { String::new() })
                            .font(f_small())
                            .color(o.muted),
                    )
                    .child(
                        ui_icon_button(
                            "header-refresh",
                            &ic::REFRESH,
                            tr("刷新", "Refresh"),
                            s.busy,
                            o.muted,
                            o,
                        )
                        .size(30.0, 30.0)
                        .on_press(|s: &mut State| s.refresh_all()),
                    ),
            );
        }
        if let Some(err) = &s.error {
            main_panel = main_panel.child(
                col()
                    .key("banners-slot")
                    .w_full()
                    .px(18.0)
                    .pb(6.0)
                    .items_center()
                    .child(
                        col()
                            .w_full()
                            .max_w(760.0)
                            .child(error_banner(err, o)),
                    ),
            );
        }
        if !(s.page == Page::Task && s.task_phase.active())
            && let Some(card) = job_progress_card(s, o)
        {
            main_panel = main_panel.child(
                col()
                    .key("job-progress-slot")
                    .w_full()
                    .px(18.0)
                    .pt(if s.error.is_some() { 4.0 } else { 10.0 })
                    .items_center()
                    .child(col().w_full().max_w(760.0).child(card)),
            );
        }
        main_panel = main_panel.child(content);

        row()
            .key("body")
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .px(8.0)
            .pb(8.0)
            .pt(4.0)
            .gap(8.0)
            .child(sidebar(s, o))
            .child(main_panel)
    };

    let mut root = col()
        .key("root")
        .w_full()
        .h_full()
        .pt(top)
        .pr(right)
        .pb(bottom)
        .pl(left)
        .fill(o.root)
        .child(topbar(s, o, maximized))
        .child(body);
    if s.help_modal {
        root = root.child(help_modal(o));
    }
    if s.harness_preview_open {
        root = root.child(harness_preview_modal(s, o));
    }
    if let Some(modal) = picker_modal(s, o) {
        root = root.child(modal);
    }
    if let Some(menu) = &s.file_menu {
        root = root.child(file_menu_popup(s, menu, o));
    }
    if let Some(target) = &s.rename_target {
        root = root.child(rename_modal(s, target, o));
    }
    if let Some(target) = &s.delete_target {
        root = root.child(delete_modal(target, o));
    }
    if let Some(target) = &s.delete_session_target {
        root = root.child(session_delete_modal(target, o));
    }
    session_view::themes::set_active(session_view_theme());
    let sv_pal = session_view::palette::pal(ui_dark());
    for overlay in session_view::overlays(s, &sv_pal, cx) {
        root = root.child(overlay);
    }
    if s.app_menu_open {
        root = root.child(app_menu_popover(s, o));
    }
    if s.approval_menu_open {
        root = root.child(approval_menu_popover(s, o));
    }
    if s.model_menu_open {
        root = root.child(model_menu_popover(s, o));
    }
    if s.palette_open {
        root = root.child(palette_modal(s, o));
    }
    if let Some(pending) = &s.pending_approval {
        root = root.child(approval_modal(pending, o));
    }
    root
}

fn poll_spinner(s: &mut State, t: f64, tx: &mut Tx) -> bool {
    s.sv_clock = t;
    let sv_dirty = session_view::poll(s, t, tx);
    let mut dirty = sv_dirty;
    let mut keep_going = sv_dirty;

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

    {
        let mut wm = s.wm_board.borrow_mut();
        if wm.animating() {
            wm.step(t);
            let more = wm.animating();
            drop(wm);
            s.wm_rev.bump();
            if more {
                keep_going = true;
            }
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

fn setup_session_view(s: &mut State, waker: Waker) {
    s.sv_view.setup(waker, false);
}

fn is_palette_shortcut(ev: &KeyEvent) -> bool {
    match &ev.key {
        Key::Command('k') => !ev.mods.shift && !ev.mods.alt,
        Key::Text(text) if text.eq_ignore_ascii_case("k") => {
            ev.mods.ctrl && !ev.mods.shift && !ev.mods.alt
        }
        _ => false,
    }
}

fn on_key(s: &mut State, event: &KeyEvent, tx: &mut Tx) -> bool {
    if let Key::Function(11) = event.key {
        tx.toggle_full_screen();
        return true;
    }
    if is_palette_shortcut(event) {
        if s.palette_open {
            s.close_palette();
        } else {
            s.open_palette(tx);
        }
        return true;
    }
    if s.palette_open {
        if matches!(event.key, Key::Escape) {
            s.close_palette();
            return true;
        }
        return false;
    }
    if s.app_menu_open && matches!(event.key, Key::Escape) {
        s.app_menu_open = false;
        return true;
    }
    if s.model_menu_open && matches!(event.key, Key::Escape) {
        s.model_menu_open = false;
        return true;
    }
    if s.approval_menu_open && matches!(event.key, Key::Escape) {
        s.approval_menu_open = false;
        return true;
    }
    let modal_open = s.help_modal
        || s.harness_preview_open
        || s.picker.is_some()
        || s.file_menu.is_some()
        || s.rename_target.is_some()
        || s.delete_target.is_some()
        || s.delete_session_target.is_some()
        || s.app_menu_open
        || s.model_menu_open
        || s.approval_menu_open
        || s.pending_approval.is_some()
        || s.palette_open;
    if !modal_open
        && s.page == Page::Task
        && s.task_phase.active()
        && is_stop_shortcut(event)
    {
        s.stop_agent(tx);
        return true;
    }
    if !modal_open && s.page != Page::Task && matches!(event.key, Key::Escape) {
        s.return_to_task(tx);
        return true;
    }
    false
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
        setup: Some(setup_session_view),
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
        rune::Titlebar::new(44.0)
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

#[cfg(test)]
mod picker_tests {
    use super::*;

    #[test]
    fn picker_filter_matches_case_insensitive_tokens() {
        assert!(picker_name_matches("账号名单_合并.xlsx", ""));
        assert!(picker_name_matches("账号名单_合并.xlsx", "合并"));
        assert!(picker_name_matches("Sales_Order.XLSX", "sales xlsx"));
        assert!(!picker_name_matches("Sales_Order.XLSX", "invoice"));
    }

    #[test]
    fn picker_purpose_accepts_expected_extensions() {
        assert!(PickerPurpose::Task.accepts(Path::new("a.xlsx")));
        assert!(PickerPurpose::Task.accepts(Path::new("a.XLS")));
        assert!(PickerPurpose::Task.accepts(Path::new("a.csv")));
        assert!(PickerPurpose::Task.accepts(Path::new("a.txt")));
        assert!(!PickerPurpose::Task.accepts(Path::new("a.docx")));
        assert!(!PickerPurpose::Task.accepts(Path::new("a.pdf")));
        assert!(PickerPurpose::Excel.accepts(Path::new("a.xlsx")));
        assert!(PickerPurpose::Excel.accepts(Path::new("a.xls")));
        assert!(!PickerPurpose::Excel.accepts(Path::new("a.pdf")));
        assert!(PickerPurpose::Doc.accepts(Path::new("a.docx")));
        assert!(PickerPurpose::Doc.accepts(Path::new("a.pdf")));
        assert!(!PickerPurpose::Doc.accepts(Path::new("a.xlsx")));
        assert!(PickerPurpose::Processed.accepts(Path::new("a.xlsx")));
        assert!(!PickerPurpose::Processed.accepts(Path::new("a.xls")));
        assert!(!PickerPurpose::Folder.accepts(Path::new("a.xlsx")));
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn picker_only_accepts_windows_mount_paths() {
        assert_eq!(
            windows_path_from_mount(Path::new("/mnt/c/Users/Derrick/Downloads")).as_deref(),
            Some("C:\\Users\\Derrick\\Downloads")
        );
        assert_eq!(
            windows_path_from_mount(Path::new("/mnt/d/")).as_deref(),
            Some("D:\\")
        );
        assert!(windows_path_from_mount(Path::new("/home/derrick")).is_none());
        assert!(windows_path_from_mount(Path::new("/")).is_none());
        assert!(windows_path_from_mount(Path::new("/mnt/wsl/share")).is_none());
        assert!(windows_path_from_mount(Path::new("/mnt/cd/Users")).is_none());
        assert_eq!(
            windows_display_path(Path::new("/mnt/c/Users/Derrick/Documents/mgiaudit")),
            "C:\\Users\\Derrick\\Documents\\mgiaudit"
        );
        assert_eq!(normalize_picker_path(Path::new("D:")), PathBuf::from("/mnt/d"));
        assert_eq!(normalize_picker_path(Path::new("d:\\")), PathBuf::from("/mnt/d"));
        assert_eq!(
            normalize_picker_path(Path::new("D:\\Projects")),
            PathBuf::from("/mnt/d/Projects")
        );
        assert_eq!(
            normalize_picker_path(Path::new("E:/Data/2025")),
            PathBuf::from("/mnt/e/Data/2025")
        );
        assert_eq!(windows_display_path(Path::new("/mnt/e")), "E:\\");
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn windows_drives_come_from_actual_mounts() {
        let sample = concat!(
            "C:\\134 /mnt/c 9p rw,noatime 0 0\n",
            "D:\\134 /mnt/d 9p rw,noatime 0 0\n",
            "none /mnt/e ext4 rw 0 0\n",
            "none /mnt/wsl tmpfs rw 0 0\n",
            "none /mnt/wslg tmpfs rw 0 0\n",
            "X:\\134 /mnt/xdrv 9p rw 0 0\n",
        );
        assert_eq!(
            parse_windows_drive_mounts(sample),
            vec![
                ('C', PathBuf::from("/mnt/c")),
                ('D', PathBuf::from("/mnt/d")),
            ]
        );
        assert!(parse_windows_drive_mounts("").is_empty());
    }

    #[test]
    fn command_palette_filters_features_and_settings() {
        let all = palette_items("");
        assert!(all.len() >= 12);
        let api = palette_items("API");
        assert!(api
            .iter()
            .any(|item| item.3 == PaletteAction::GotoSettings(SettingsSection::Api)));
        let harness = palette_items("harness");
        assert!(harness
            .iter()
            .any(|item| item.3 == PaletteAction::GotoSettings(SettingsSection::Harness)));
        assert!(palette_items("no-such-command-xyz").is_empty());
    }

    #[test]
    fn folder_picker_lists_files_and_filters_by_purpose() {
        let dir = std::env::temp_dir().join(format!(
            "mgiaudit-picker-test-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("sub")).unwrap();
        std::fs::write(dir.join("book.xlsx"), b"x").unwrap();
        std::fs::write(dir.join("notes.md"), b"x").unwrap();
        std::fs::write(dir.join("data.txt"), b"x").unwrap();
        let folder_entries = read_picker_entries(&dir, PickerPurpose::Folder).unwrap();
        let folder_names: Vec<&str> = folder_entries.iter().map(|e| e.name.as_str()).collect();
        assert_eq!(folder_names, vec!["sub", "book.xlsx", "data.txt", "notes.md"]);
        let excel_entries = read_picker_entries(&dir, PickerPurpose::Excel).unwrap();
        let excel_names: Vec<&str> = excel_entries.iter().map(|e| e.name.as_str()).collect();
        assert_eq!(excel_names, vec!["sub", "book.xlsx"]);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
