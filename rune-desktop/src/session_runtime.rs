//! Session composer + run state ported from OpenCode Rune's `session-view` /
//! `opencode-runtime` design.
//!
//! The Python daemon still owns the privacy pipeline and LLM execution. This module
//! contains the pure, Rune-native interaction state:
//! - prompt history recall (↑/↓ with the original draft restored);
//! - the composer edit wrapper helpers used by the auto-growing prompt;
//! - queued prompts while a session is already running;
//! - the send / running / stopping phase machine, including stop shortcuts;
//! - attachment identity helpers (dedupe by workspace path).

use std::collections::VecDeque;

use rune::{Key, KeyEvent, TextEdit};

/// Desktop's editor grows from one line to this many lines, then scrolls inside.
/// Kept in the same spirit as OpenCode Rune's `COMPOSER_MAX_H` (180pt cap).
pub const COMPOSER_MIN_LINES: usize = 1;
pub const COMPOSER_MAX_LINES: usize = 8;

/// Maximum number of remembered prompts (OpenCode uses 200, with byte budgets).
pub const MAX_HISTORY: usize = 200;

#[derive(Clone, Debug, PartialEq, Eq)]
struct Recall {
    index: usize,
    draft: String,
    draft_caret: usize,
    shown: String,
}

/// Up/down prompt recall for the composer (`opencode_ui::prompt_history`).
#[derive(Clone, Debug, Default)]
pub struct PromptHistory {
    entries: VecDeque<String>,
    recall: Option<Recall>,
}

impl PromptHistory {
    pub fn add(&mut self, text: &str) -> bool {
        let raw = text.trim();
        if raw.is_empty() {
            return false;
        }
        self.recall = None;
        if self.entries.front().map(String::as_str) == Some(raw) {
            return false;
        }
        // Keep the full text bounded so a huge pasted prompt cannot pin memory forever.
        let capped: String = raw.chars().take(12_000).collect();
        self.entries.push_front(capped);
        self.entries.truncate(MAX_HISTORY);
        true
    }

    /// Used when a failed send puts its prompt back into the composer.
    pub fn remove(&mut self, text: &str) -> bool {
        let raw = text.trim();
        let before = self.entries.len();
        self.entries.retain(|entry| entry != raw);
        if self.entries.len() != before {
            self.recall = None;
            true
        } else {
            false
        }
    }

    pub fn reset(&mut self) {
        self.recall = None;
    }

    fn put(&self, edit: &mut TextEdit, text: &str, caret: usize) -> bool {
        if edit.text == text && edit.focus == caret && edit.anchor == caret {
            return false;
        }
        edit.replace_text(text);
        let caret = caret.min(text.len());
        edit.set_selection(caret, caret);
        true
    }

    /// ↑ / ↓ while the suggestion popup is closed. Returns `true` when the
    /// key was consumed by history browsing and should not move the caret.
    pub fn step(&mut self, edit: &mut TextEdit, up: bool) -> bool {
        if edit.anchor != edit.focus || edit.is_composing() {
            return false;
        }
        if let Some(recall) = &self.recall
            && recall.shown != edit.text
        {
            self.recall = None;
        }
        let at = edit.focus.min(edit.text.len());
        let browsing = self.recall.is_some();
        if browsing {
            // While walking history, arrows still move the caret through multi-line prompts.
            if at != 0 && at != edit.text.len() {
                return false;
            }
        } else {
            // ↑ starts only on an empty composer at offset 0; ↓ only at the end.
            if up {
                if !edit.text.is_empty() || at != 0 {
                    return false;
                }
            } else if at != edit.text.len() {
                return false;
            }
        }

        if up {
            let index = self.recall.as_ref().map_or(0, |recall| recall.index + 1);
            let Some(entry) = self.entries.get(index).cloned() else {
                return false;
            };
            let (draft, caret) = match self.recall.take() {
                Some(recall) => (recall.draft, recall.draft_caret),
                None => (edit.text.clone(), at),
            };
            self.put(edit, &entry, entry.len());
            self.recall = Some(Recall {
                index,
                draft,
                draft_caret: caret,
                shown: entry,
            });
            return true;
        }

        let Some(recall) = self.recall.take() else {
            return false;
        };
        if let Some(newer) = recall.index.checked_sub(1)
            && let Some(entry) = self.entries.get(newer).cloned()
        {
            self.put(edit, &entry, entry.len());
            self.recall = Some(Recall {
                index: newer,
                draft: recall.draft,
                draft_caret: recall.draft_caret,
                shown: entry,
            });
            return true;
        }
        // ↓ past the newest entry restores the draft that was there before ↑.
        self.put(edit, &recall.draft, recall.draft_caret);
        true
    }
}

/// Unmodified ↑ (`true`) / ↓ (`false`).
pub fn arrow_up(ev: &KeyEvent) -> Option<bool> {
    if ev.mods.alt || ev.mods.ctrl || ev.mods.cmd || ev.mods.shift {
        return None;
    }
    match ev.key {
        Key::Up => Some(true),
        Key::Down => Some(false),
        _ => None,
    }
}

/// OpenCode Rune's composer stop shortcut: Escape or Ctrl/Cmd+G.
pub fn is_stop_shortcut(ev: &KeyEvent) -> bool {
    match &ev.key {
        Key::Escape => !ev.mods.shift && !ev.mods.alt,
        // Off macOS, Ctrl+G may arrive as `Command('g')` or as text with Ctrl.
        Key::Command('g') => !ev.mods.shift && !ev.mods.alt,
        Key::Text(text) if text.eq_ignore_ascii_case("g") => {
            ev.mods.ctrl && !ev.mods.shift && !ev.mods.alt
        }
        _ => false,
    }
}

/// A prompt waiting for the current run to finish.
#[derive(Clone, Debug)]
pub struct QueuedPrompt {
    pub question: String,
    pub files: Vec<(String, String)>,
    pub mask_first: bool,
    pub session_id: Option<String>,
}

/// Top-level composer / run phase machine.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum RunPhase {
    #[default]
    Idle,
    Running,
    Stopping,
}

impl RunPhase {
    pub fn active(self) -> bool {
        !matches!(self, Self::Idle)
    }
}

/// Per-session composer draft snapshot (OpenCode keeps drafts per session tab).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct TaskDraft {
    pub question: String,
    pub files: Vec<(String, String)>,
}

impl TaskDraft {
    pub fn is_empty(&self) -> bool {
        self.question.trim().is_empty() && self.files.is_empty()
    }
}

pub fn push_unique_file(files: &mut Vec<(String, String)>, path: String, name: String) -> bool {
    if files.iter().any(|(existing, _)| existing == &path) {
        return false;
    }
    files.push((path, name));
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    fn edit(text: &str) -> TextEdit {
        let mut edit = TextEdit::new(text);
        let end = text.len();
        edit.set_selection(end, end);
        edit
    }

    #[test]
    fn history_recall_and_restores_draft() {
        let mut history = PromptHistory::default();
        history.add("first");
        history.add("second");
        let mut field = edit("");
        assert!(history.step(&mut field, true));
        assert_eq!(field.text, "second");
        assert!(history.step(&mut field, true));
        assert_eq!(field.text, "first");
        assert!(!history.step(&mut field, true));
        assert!(history.step(&mut field, false));
        assert_eq!(field.text, "second");
        assert!(history.step(&mut field, false));
        assert_eq!(field.text, "");
    }

    #[test]
    fn history_does_not_start_in_middle_of_draft() {
        let mut history = PromptHistory::default();
        history.add("old");
        let mut field = edit("draft");
        field.set_selection(2, 2);
        assert!(!history.step(&mut field, true));
        assert_eq!(field.text, "draft");
    }

    #[test]
    fn history_preserves_unsent_draft() {
        let mut history = PromptHistory::default();
        history.add("old");
        let mut field = edit("");
        assert!(history.step(&mut field, true));
        assert_eq!(field.text, "old");
        assert!(history.step(&mut field, false));
        assert_eq!(field.text, "");
    }

    #[test]
    fn stop_shortcut_matches_escape_and_ctrl_g() {
        assert!(is_stop_shortcut(&KeyEvent::from(Key::Escape)));
        let mut ctrl_g = KeyEvent::from(Key::Command('g'));
        ctrl_g.mods.ctrl = true;
        assert!(is_stop_shortcut(&ctrl_g));
    }

    #[test]
    fn attachments_dedupe_by_workspace_path() {
        let mut files = Vec::new();
        assert!(push_unique_file(&mut files, "uploads/a.xlsx".into(), "a.xlsx".into()));
        assert!(!push_unique_file(&mut files, "uploads/a.xlsx".into(), "a.xlsx".into()));
        assert_eq!(files.len(), 1);
    }
}
