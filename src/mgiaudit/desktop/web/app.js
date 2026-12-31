'use strict';

/* ------------------------------------------------------------------ */
/* Utilities                                                           */
/* ------------------------------------------------------------------ */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function icon(name, extraClass = '') {
  return `<svg class="icon ${extraClass}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
}

let wordmarkController = null;

function destroyWordmark() {
  if (wordmarkController) {
    try {
      wordmarkController.destroy();
    } catch {
      /* ignore */
    }
    wordmarkController = null;
  }
}

function themeMode() {
  const stored = localStorage.getItem('mgiaudit_web_theme') || 'dark';
  if (stored === 'light' || stored === 'dark' || stored === 'system') return stored;
  if (stored === 'paper') return 'light';
  return 'dark';
}

function currentTheme() {
  const mode = themeMode();
  if (mode === 'system') {
    return window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  return mode === 'light' ? 'light' : 'dark';
}

function currentUiLanguage() {
  return String(S.settings?.preferences?.language || 'zh').toLowerCase() === 'en' ? 'en' : 'zh';
}

function translateUiText(value) {
  const text = String(value ?? '');
  if (currentUiLanguage() !== 'en' || !window.MGI_I18N) return text;
  return window.MGI_I18N.translate(text);
}

function applyUiLanguage() {
  const lang = currentUiLanguage();
  if (S.uiLanguage === lang) return;
  S.uiLanguage = lang;
  window.MGI_I18N?.setLanguage(lang);
}

function applyUiPreferences() {
  const size = Math.max(11, Math.min(20, Number(S.settings?.ui?.font_size) || 16));
  document.documentElement.style.setProperty('--chat-font-size', `${size}px`);
  applyUiLanguage();
}

class ApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#039;');
}

function fmtSize(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function fmtTime(value) {
  const text = String(value || '').trim();
  if (!text) return '';
  return text.replace('T', ' ').replace(/\.\d+$/, '');
}

function fmtValue(value) {
  if (value === null || value === undefined) return '';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function clone(value) {
  return JSON.parse(JSON.stringify(value ?? null));
}

function toast(message, kind = 'ok') {
  const node = $('#toast');
  node.textContent = String(message || '');
  node.className = `toast ${kind === 'error' ? 'error' : ''}`;
  node.hidden = false;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => {
    node.hidden = true;
  }, kind === 'error' ? 7000 : 3800);
}

async function api(path, options = {}) {
  const init = {
    method: options.method || 'GET',
    credentials: 'same-origin',
    headers: { ...(options.headers || {}) },
  };
  if (options.json !== undefined) {
    init.body = JSON.stringify(options.json);
    init.headers['Content-Type'] = 'application/json';
  } else if (options.body !== undefined) {
    init.body = options.body;
  }
  if (options.signal) init.signal = options.signal;
  let response;
  try {
    response = await fetch(path, init);
  } catch (err) {
    throw new ApiError(`无法连接服务：${err.message || err}`);
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { error: text };
    }
  }
  if (response.status === 401) {
    throw new ApiError(data?.error || '未授权：如启用了访问认证，请通过反向代理访问。', 401);
  }
  if (!response.ok) {
    throw new ApiError(data?.error || `请求失败（HTTP ${response.status}）`, response.status);
  }
  return data;
}

function apiBinary(path, blob, filename, headers = {}) {
  return api(path, {
    method: 'POST',
    body: blob,
    headers: {
      'Content-Type': 'application/octet-stream',
      'X-Filename': encodeURIComponent(filename),
      ...headers,
    },
  });
}

/* ------------------------------------------------------------------ */
/* Card-style select menus (replaces native select popups)             */
/* ------------------------------------------------------------------ */

function closeCardSelectMenu() {
  const menu = $('#card-select-menu');
  if (!menu) return;
  menu.hidden = true;
  menu.innerHTML = '';
  if (menu._trigger) menu._trigger.setAttribute('aria-expanded', 'false');
  menu._select = null;
  menu._trigger = null;
}

function cardSelectMenuHtml(select) {
  const value = String(select.value ?? '');
  const options = Array.from(select.options || []);
  if (!options.length) return '<div class="composer-menu-empty">没有可选项</div>';
  return options
    .map((option) => {
      const active = String(option.value) === value;
      const label = String(option.textContent || option.value || '').trim();
      return `<button class="card-select-option ${active ? 'active' : ''}" type="button" role="option" aria-selected="${active}" data-action="pick-card-select-option" data-value="${esc(option.value)}" ${option.disabled ? 'disabled' : ''}><span class="card-select-option-label">${esc(label)}</span>${active ? `<span class="card-select-check">${icon('check')}</span>` : ''}</button>`;
    })
    .join('');
}

function positionCardSelectMenu(trigger, menu) {
  if (!trigger || !menu || menu.hidden) return;
  const margin = 8;
  const gap = 6;
  const rect = trigger.getBoundingClientRect();
  const width = Math.min(Math.max(rect.width, 150), window.innerWidth - margin * 2);
  menu.style.minWidth = `${Math.round(width)}px`;
  const menuRect = menu.getBoundingClientRect();
  let left = rect.left;
  if (left + menuRect.width > window.innerWidth - margin) {
    left = window.innerWidth - margin - menuRect.width;
  }
  left = Math.max(margin, left);
  let top = rect.bottom + gap;
  if (top + menuRect.height > window.innerHeight - margin && rect.top - menuRect.height - gap >= margin) {
    top = rect.top - menuRect.height - gap;
  }
  top = Math.max(margin, Math.min(top, window.innerHeight - margin - menuRect.height));
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
}

function openCardSelectMenu(select, trigger) {
  const menu = $('#card-select-menu');
  if (!menu || !select || !trigger || select.disabled) return;
  const dialog = select.closest('dialog[open]');
  const host = dialog || document.body;
  if (menu.parentElement !== host) host.appendChild(menu);
  menu.innerHTML = cardSelectMenuHtml(select);
  menu._select = select;
  menu._trigger = trigger;
  menu.hidden = false;
  trigger.setAttribute('aria-expanded', 'true');
  positionCardSelectMenu(trigger, menu);
}

function syncCardSelect(select) {
  if (!select) return;
  const wrapper = select.closest('.card-select');
  if (!wrapper) return;
  const trigger = wrapper.querySelector('.card-select-trigger');
  if (!trigger) return;
  const option = select.options[select.selectedIndex] || select.options[0];
  const label = option ? String(option.textContent || option.value || '').trim() : '';
  const valueNode = trigger.querySelector('.card-select-value');
  if (valueNode) valueNode.textContent = label || '请选择';
  trigger.title = label;
  trigger.disabled = !!select.disabled;
  wrapper.classList.toggle('is-disabled', !!select.disabled);
  const menu = $('#card-select-menu');
  if (menu && !menu.hidden && menu._select === select) {
    menu.innerHTML = cardSelectMenuHtml(select);
    positionCardSelectMenu(trigger, menu);
  }
}

function enhanceCardSelects(root = document) {
  const scope = root && typeof root.querySelectorAll === 'function' ? root : document;
  scope.querySelectorAll('select:not([data-card-enhanced])').forEach((select) => {
    if (select.closest('.card-select')) return;
    select.dataset.cardEnhanced = '1';
    const wrapper = document.createElement('div');
    wrapper.className = 'card-select';
    if (select.style.maxWidth) wrapper.style.maxWidth = select.style.maxWidth;
    if (select.style.width) wrapper.style.width = select.style.width;
    select.parentNode?.insertBefore(wrapper, select);
    wrapper.appendChild(select);
    select.classList.add('card-select-native');
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'card-select-trigger';
    trigger.dataset.action = 'toggle-card-select';
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.innerHTML = `<span class="card-select-value"></span>${icon('chevron', 'chevron')}`;
    wrapper.appendChild(trigger);
    select.addEventListener('change', () => syncCardSelect(select));
    syncCardSelect(select);
  });
}

function pickLocalFile(accept) {
  return new Promise((resolve) => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = accept || '';
    input.style.position = 'fixed';
    input.style.left = '-9999px';
    document.body.appendChild(input);
    input.addEventListener('change', () => {
      const file = input.files && input.files[0] ? input.files[0] : null;
      input.remove();
      resolve(file);
    });
    input.click();
  });
}

function tableHtml(preview, title = '结果预览') {
  if (!preview || !Array.isArray(preview.columns) || !preview.columns.length) return '';
  const cols = preview.columns || [];
  const rows = preview.rows || [];
  const head = cols.map((col) => `<th>${esc(col)}</th>`).join('');
  const body = rows.length
    ? rows
        .map((row) => `<tr>${row.map((cell) => `<td>${esc(fmtValue(cell))}</td>`).join('')}</tr>`)
        .join('')
    : `<tr><td colspan="${cols.length}" class="muted">没有结果行</td></tr>`;
  const copyLabel = translateUiText('复制表格');
  return `<div class="result-block">
    <div class="result-block-head">
      <span>${esc(title)}</span>
      <span class="result-block-actions">
        <span>${rows.length} 行 · ${cols.length} 列</span>
        <button class="md-table-copy" type="button" data-action="copy-table" data-tooltip="${esc(copyLabel)}" aria-label="${esc(copyLabel)}">${icon('copy')}</button>
      </span>
    </div>
    <table class="result-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>
  </div>`;
}

function previewHtml(preview, title = '结果预览') {
  if (!preview) return '';
  if (Array.isArray(preview.sheets)) {
    return preview.sheets.map((sheet) => tableHtml(sheet, `工作表 ${sheet.sheet || ''}`)).join('');
  }
  return tableHtml(preview, title);
}

const CODE_KEYWORDS = {
  python: new Set('False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield'.split(' ')),
  javascript: new Set('as async await break case catch class const continue debugger default delete do else export extends false finally for from function if import in instanceof let new null return static super switch this throw true try typeof undefined var void while with yield of'.split(' ')),
  bash: new Set('if then else elif fi for do done case esac function in select while until time'.split(' ')),
  sql: new Set('select from where group by order having join left right inner outer on as and or not null is in like limit offset insert into values update set delete create table alter drop distinct count sum avg min max'.split(' ')),
  json: new Set(['true', 'false', 'null']),
  yaml: new Set(['true', 'false', 'null', 'yes', 'no']),
};
const CODE_BUILTINS = new Set('abs all any bool dict enumerate float int isinstance len list max min open print range set sorted str sum tuple type zip echo cd ls cat grep sed awk python pip git docker curl npm node'.split(' '));
const CODE_LANG_ALIASES = {
  py: 'python', python3: 'python', js: 'javascript', mjs: 'javascript', cjs: 'javascript', ts: 'javascript', tsx: 'javascript', jsx: 'javascript',
  sh: 'bash', shell: 'bash', zsh: 'bash', yml: 'yaml', json: 'json', jsonc: 'json', sql: 'sql', yaml: 'yaml',
};

function normaliseCodeLanguage(raw, text = '') {
  const value = String(raw || '').trim().toLowerCase().split(/[\s:]/)[0];
  const mapped = CODE_LANG_ALIASES[value] || value;
  if (mapped && (CODE_KEYWORDS[mapped] || mapped === 'text' || mapped === 'generic')) return mapped === 'generic' ? 'text' : mapped;
  if (value) return 'text';
  const trimmed = String(text || '').trimStart();
  if (/^[\[{]/.test(trimmed)) return 'json';
  if (/^(?:import |from |def |class |for .*:|while .*:)/m.test(trimmed)) return 'python';
  if (/^(?:#!|\$ |sudo |npm |pip |python |git |docker |curl )/m.test(trimmed)) return 'bash';
  return 'text';
}

function codeLanguageFromPath(path) {
  const ext = String(path || '').toLowerCase().split('.').pop() || '';
  return CODE_LANG_ALIASES[ext] || ({ json: 'json', md: 'text', txt: 'text', html: 'text', css: 'text' }[ext] || '');
}

const CODE_WRAP_WIDTH = 88;

function splitTopLevel(text, separator) {
  const parts = [];
  let start = 0;
  let depth = 0;
  let quote = '';
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\') i += 1;
      else if (ch === quote) quote = '';
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      continue;
    }
    if (ch === '(' || ch === '[' || ch === '{') depth += 1;
    else if (ch === ')' || ch === ']' || ch === '}') depth -= 1;
    else if (ch === separator && depth === 0) {
      parts.push(text.slice(start, i));
      start = i + 1;
    }
  }
  parts.push(text.slice(start));
  return parts;
}

function splitPythonChain(text) {
  const parts = [];
  let start = 0;
  let depth = 0;
  let quote = '';
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\') i += 1;
      else if (ch === quote) quote = '';
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      continue;
    }
    if (ch === '(' || ch === '[' || ch === '{') depth += 1;
    else if (ch === ')' || ch === ']' || ch === '}') depth -= 1;
    else if (
      ch === '.'
      && depth === 0
      && i > start
      && !/\d/.test(text[i - 1])
      && /[A-Za-z_]/.test(text[i + 1] || '')
    ) {
      parts.push(text.slice(start, i));
      start = i;
    }
  }
  parts.push(text.slice(start));
  return parts.filter((part) => part.trim());
}

function pythonAssignment(text) {
  let depth = 0;
  let quote = '';
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\') i += 1;
      else if (ch === quote) quote = '';
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      continue;
    }
    if (ch === '(' || ch === '[' || ch === '{') depth += 1;
    else if (ch === ')' || ch === ']' || ch === '}') depth -= 1;
    else if (
      ch === '='
      && depth === 0
      && !['=', '!', '<', '>'].includes(text[i - 1] || '')
      && text[i + 1] !== '='
    ) {
      return [text.slice(0, i).trim(), text.slice(i + 1).trim()];
    }
  }
  return null;
}

function formatPythonSegment(segment, indent) {
  const trimmed = segment.trim();
  if (!trimmed) return [];
  const open = trimmed.indexOf('(');
  if (open < 0 || !trimmed.endsWith(')')) return [`${indent}${trimmed}`];
  const head = trimmed.slice(0, open + 1);
  const inner = trimmed.slice(open + 1, -1);
  const args = splitTopLevel(inner, ',').map((arg) => arg.trim()).filter(Boolean);
  if (!args.length || (args.length === 1 && `${indent}${trimmed}`.length <= CODE_WRAP_WIDTH)) {
    return [`${indent}${trimmed}`];
  }
  if (`${indent}${trimmed}`.length <= CODE_WRAP_WIDTH && args.length <= 2) {
    return [`${indent}${trimmed}`];
  }
  const lines = [`${indent}${head}`];
  args.forEach((arg) => lines.push(`${indent}    ${arg},`));
  lines.push(`${indent})`);
  return lines;
}

function formatPythonLine(line) {
  const indentMatch = line.match(/^\s*/);
  const indent = indentMatch ? indentMatch[0] : '';
  const body = line.slice(indent.length);
  if (!body.trim() || body.trim().startsWith('#') || line.length <= CODE_WRAP_WIDTH) {
    return [line];
  }
  const assignment = pythonAssignment(body);
  const lhs = assignment ? assignment[0] : '';
  const rhs = assignment ? assignment[1] : body.trim();
  if (!rhs) return [line];
  const chain = splitPythonChain(rhs);
  const simplePrefix = chain.length === 2 && /^[A-Za-z_$][\w$]*$/.test(chain[0].trim());
  if (chain.length > 1 && !simplePrefix) {
    const lines = [`${indent}${lhs ? `${lhs} = (` : '('}`];
    const innerIndent = `${indent}    `;
    const segments = [...chain];
    if (
      segments.length > 2
      && innerIndent.length + segments[0].trim().length + segments[1].trim().length <= CODE_WRAP_WIDTH
      && segments[1].trim().startsWith('.')
    ) {
      segments.splice(0, 2, segments[0].trim() + segments[1].trim());
    }
    segments.forEach((segment) => {
      lines.push(...formatPythonSegment(segment, innerIndent));
    });
    lines.push(`${indent})`);
    return lines;
  }
  const formatted = formatPythonSegment(rhs, indent);
  if (formatted.length > 1) {
    const prefix = lhs ? `${lhs} = ` : '';
    formatted[0] = `${indent}${prefix}${formatted[0].slice(indent.length)}`;
    return formatted;
  }
  return [line];
}

function formatPythonDisplay(raw) {
  return String(raw ?? '')
    .replace(/\r\n/g, '\n')
    .split('\n')
    .flatMap((line) => formatPythonLine(line))
    .join('\n');
}

function highlightCode(raw, rawLang = '', { preformatted = false } = {}) {
  const text = String(raw ?? '');
  if (!text) return '';
  const lang = normaliseCodeLanguage(rawLang, text);
  if (lang === 'text') return esc(text);
  const source = lang === 'python' && !preformatted ? formatPythonDisplay(text) : text;
  const keywords = CODE_KEYWORDS[lang] || new Set();
  const commentPattern = ['python', 'bash', 'yaml'].includes(lang)
    ? '#[^\\n]*'
    : (lang === 'sql' ? '--[^\\n]*|/\\*[\\s\\S]*?\\*/' : '//[^\\n]*|/\\*[\\s\\S]*?\\*/');
  const re = new RegExp(
    `("""[\\s\\S]*?"""|'''[\\s\\S]*?'''|"(?:\\\\.|[^"\\\\\\n])*"|'(?:\\\\.|[^'\\\\\\n])*'|\`(?:\\\\.|[^\`\\\\])*\`)`
    + `|(${commentPattern})`
    + '|(\\b(?:0[xX][0-9a-fA-F]+|\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\b)'
    + '|([A-Za-z_$][A-Za-z0-9_$]*)',
    'g',
  );
  let out = '';
  let last = 0;
  let match;
  while ((match = re.exec(source))) {
    if (match.index > last) out += esc(source.slice(last, match.index));
    const [token, stringToken, commentToken, numberToken, identToken] = match;
    if (stringToken) {
      const isKey = lang === 'json' && /^\s*:/.test(source.slice(re.lastIndex));
      out += `<span class="tok-${isKey ? 'key' : 'string'}">${esc(token)}</span>`;
    } else if (commentToken) {
      out += `<span class="tok-comment">${esc(token)}</span>`;
    } else if (numberToken) {
      out += `<span class="tok-number">${esc(token)}</span>`;
    } else if (identToken) {
      const lookup = lang === 'sql' ? identToken.toLowerCase() : identToken;
      let cls = '';
      if (keywords.has(lookup)) cls = 'tok-keyword';
      else if (identToken.startsWith('$')) cls = 'tok-variable';
      else if (CODE_BUILTINS.has(identToken)) cls = 'tok-builtin';
      else if ((lang === 'python' || lang === 'javascript') && /^\s*\(/.test(source.slice(re.lastIndex))) cls = 'tok-function';
      out += cls ? `<span class="${cls}">${esc(identToken)}</span>` : esc(identToken);
    }
    last = re.lastIndex;
  }
  if (last < source.length) out += esc(source.slice(last));
  return out;
}

function inlineCodeHtml(raw) {
  const text = String(raw ?? '');
  const re = /(https?:\/\/[^\s<>"']+)|\b(\d+(?:\.\d+)?(?:%|ms|s|k|m)?)\b|((?:^|\s)--?[A-Za-z][\w-]+)/g;
  let out = '';
  let last = 0;
  let match;
  while ((match = re.exec(text))) {
    if (match.index > last) out += esc(text.slice(last, match.index));
    const [token, url, number, flag] = match;
    if (url) out += `<span class="ic-url">${esc(url)}</span>`;
    else if (number) out += `<span class="ic-number">${esc(number)}</span>`;
    else if (flag) {
      const parts = flag.match(/^(\s*)(--?[A-Za-z][\w-]+)$/);
      out += `${esc(parts ? parts[1] : '')}<span class="ic-flag">${esc(parts ? parts[2] : flag)}</span>`;
    } else out += esc(token);
    last = re.lastIndex;
  }
  if (last < text.length) out += esc(text.slice(last));
  return `<code class="md-inline-code">${out}</code>`;
}

function inlineMarkdown(text) {
  const raw = String(text ?? '');
  const tokens = [];
  const stash = (html) => {
    const marker = `\uE000${tokens.length}\uE001`;
    tokens.push(html);
    return marker;
  };
  let out = raw.replace(/`([^`\n]+)`/g, (_, code) => stash(inlineCodeHtml(code)));
  out = out.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    (_, label, url) => stash(
      `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`,
    ),
  );
  out = out.replace(
    /(^|[\s(])(https?:\/\/[^\s<>"'）)]+)/g,
    (match, prefix, url) => `${prefix}${stash(
      `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(url)}</a>`,
    )}`,
  );
  out = esc(out);
  out = out.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/__([^_\n]+)__/g, '<strong>$1</strong>');
  out = out.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
  out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  out = out.replace(/(^|[^\w_])_([^_\n]+)_/g, '$1<em>$2</em>');
  out = out.replace(/\uE000(\d+)\uE001/g, (_, index) => tokens[Number(index)] || '');
  return out;
}

function markdownHtml(raw) {
  const lines = String(raw || '').replace(/\r\n/g, '\n').split('\n');
  const out = [];
  const isTableStart = (index) => {
    if (!lines[index]?.includes('|')) return false;
    const next = lines[index + 1] || '';
    return /^\s*\|?\s*:?-{2,}/.test(next);
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^```/.test(line.trim())) {
      const lang = line.trim().slice(3).trim().split(/\s+/)[0] || '';
      const code = [];
      i += 1;
      while (i < lines.length && !/^```/.test(lines[i].trim())) {
        code.push(lines[i]);
        i += 1;
      }
      i += 1;
      const codeText = code.join('\n');
      out.push(`<pre class="md-code"><code>${highlightCode(codeText, lang)}</code></pre>`);
      continue;
    }
    if (isTableStart(i)) {
      const splitRow = (row) =>
        row
          .trim()
          .replace(/^\|/, '')
          .replace(/\|$/, '')
          .split('|')
          .map((cell) => cell.trim());
      const headers = splitRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
        rows.push(splitRow(lines[i]));
        i += 1;
      }
      const copyLabel = translateUiText('复制表格');
      out.push(
        `<div class="md-table-block">
          <button class="md-table-copy" type="button" data-action="copy-table" data-tooltip="${esc(copyLabel)}" aria-label="${esc(copyLabel)}">${icon('copy')}</button>
          <div class="md-table-wrap"><table class="md-table"><thead><tr>${headers
            .map((cell) => `<th>${inlineMarkdown(cell)}</th>`)
            .join('')}</tr></thead><tbody>${rows
            .map((row) => `<tr>${row.map((cell) => `<td>${inlineMarkdown(cell)}</td>`).join('')}</tr>`)
            .join('')}</tbody></table></div>
        </div>`,
      );
      continue;
    }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      const level = Math.min(heading[1].length + 2, 6);
      out.push(`<h${level} class="md-h">${inlineMarkdown(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }
    if (/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      out.push('<hr class="md-hr">');
      i += 1;
      continue;
    }
    const orderedItem = (value) => /^\s*\d+[.)]\s+/.test(value);
    const unorderedItem = (value) => /^\s*[-*+]\s+/.test(value);
    if (orderedItem(line) || unorderedItem(line)) {
      const ordered = orderedItem(line);
      const tag = ordered ? 'ol' : 'ul';
      const items = [];
      while (i < lines.length && (ordered ? orderedItem(lines[i]) : unorderedItem(lines[i]))) {
        let text = lines[i].replace(/^\s*(?:[-*+]|\d+[.)])\s+/, '');
        let prefix = '';
        let cls = '';
        const task = text.match(/^\[([ xX])\]\s+(.*)$/);
        if (task) {
          const done = task[1].toLowerCase() === 'x';
          text = task[2];
          prefix = `<span class="md-task${done ? ' done' : ''}" aria-hidden="true">${done ? '☑' : '☐'}</span> `;
          if (done) cls = ' class="md-task-done"';
        }
        items.push(`<li${cls}>${prefix}${inlineMarkdown(text)}</li>`);
        i += 1;
      }
      out.push(`<${tag} class="md-list">${items.join('')}</${tag}>`);
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      const quoted = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quoted.push(lines[i].replace(/^\s*>\s?/, ''));
        i += 1;
      }
      out.push(`<blockquote class="md-quote">${quoted.map(inlineMarkdown).join('<br>')}</blockquote>`);
      continue;
    }
    if (line.trim() === '') {
      i += 1;
      continue;
    }
    const paragraph = [line];
    i += 1;
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !/^```/.test(lines[i].trim()) &&
      !/^#{1,4}\s+/.test(lines[i]) &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i]) &&
      !/^\s*>\s?/.test(lines[i]) &&
      !isTableStart(i)
    ) {
      paragraph.push(lines[i]);
      i += 1;
    }
    out.push(`<p class="md-p">${paragraph.map(inlineMarkdown).join('<br>')}</p>`);
  }
  return out.join('');
}

function markdownTableText(table) {
  const rows = [];
  for (const row of table?.querySelectorAll('tr') || []) {
    const cells = [...row.children]
      .filter((cell) => cell.tagName === 'TH' || cell.tagName === 'TD')
      .map((cell) => String(cell.innerText ?? cell.textContent ?? '').replace(/\s+/g, ' ').trim());
    if (cells.length) rows.push(cells.join('\t'));
  }
  return rows.join('\n');
}

async function copyTextToClipboard(text) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.style.position = 'fixed';
  area.style.left = '-9999px';
  document.body.appendChild(area);
  area.select();
  document.execCommand('copy');
  area.remove();
}

function exportedFilesFromMessage(message) {
  const names = [];
  const trace = Array.isArray(message?.trace) ? message.trace : [];
  for (const item of trace) {
    if (!item || item.type !== 'tool') continue;
    if (!String(item.name || '').endsWith('sandbox_export')) continue;
    if (item.state?.status && item.state.status !== 'completed') continue;
    for (const part of item.state?.content || []) {
      if (part?.type !== 'text') continue;
      try {
        const parsed = JSON.parse(part.text || '');
        if (parsed && typeof parsed.name === 'string' && parsed.name) names.push(parsed.name);
      } catch {
        /* ignore non-JSON tool output */
      }
    }
  }
  return [...new Set(names)];
}

/* ------------------------------------------------------------------ */
/* State                                                               */
/* ------------------------------------------------------------------ */

  const S = {
  boot: null,
  settings: null,
  runs: [],
  sessions: [],
  activeRuns: {},
  drafts: {},
  sessionErrors: {},
  currentSessionId: null,
  session: null,
  view: 'chat',
  approvalSeen: new Set(),
  approvalOpen: false,
  modal: null,
  chat: {
    draft: '',
    attachments: [],
    maskFirst: false,
    error: '',
    effort: null,
    approval: 'auto',
    popup: null,
    workspaceFiles: null,
    workspaceFilesError: '',
    workspaceFilesLoading: false,
    usagePopover: null,
  },
  sessionStats: null,
  sessionStatsSessionId: '',
  sessionStatsLoading: false,
  workspaceBrowser: null,
  mask: {
    inspected: null,
    states: {},
    selectedSheets: {},
    outputName: '',
    result: null,
    error: '',
  },
  doc: {
    inspected: null,
    fields: [],
    redactSeals: false,
    outputName: '',
    customValue: '',
    customKind: 'token',
    result: null,
    processing: null,
    added: '',
    error: '',
  },
  restore: {
    result: null,
    error: '',
    processedFile: null,
    processedMaskedFile: null,
    processedMaskedName: '',
    processedOutput: '',
    processedResult: null,
    docBFile: null,
    docBName: '',
    docRun: null,
    docCFile: null,
    docCName: '',
    docOutput: '',
    docResult: null,
    docError: '',
  },
  files: {
    items: [],
    selected: new Set(),
    loaded: false,
    query: '',
    error: '',
  },
  policy: {
    data: null,
    yaml: '',
    error: '',
    loading: false,
  },
  audit: {
    events: [],
    loaded: false,
    error: '',
    loading: false,
  },
  llmForm: null,
  llmTestMessage: '',
  llmTestOk: null,
  models: [],
  modelsLoaded: false,
  modelsLoading: false,
  modelsMessage: '',
  settingsTab: 'general',
  settingsOpen: false,
  archivedLimit: 5,
  agentError: '',
  uiLanguage: null,
};

let agentAutoSaveTimer = null;
const SETTINGS_TAB_IDS = new Set(['general', 'models', 'plugins', 'agent', 'policy', 'audit', 'archived', 'about']);
const GENERAL_AUTOSAVE_IDS = new Set([
  'pref-approval-mode',
  'pref-language',
  'pref-font-size',
  'pref-work-steps-mode',
  'pref-work-steps-collapse',
  'pref-send-shortcut',
  'pref-composer-lines',
]);
const AGENT_AUTOSAVE_IDS = new Set([
  'pref-tools-enabled',
  'pref-thinking-enabled',
  'harness-preset',
  'harness-language',
  'harness-style',
  'harness-file-policy',
  'harness-custom',
]);

/* ------------------------------------------------------------------ */
/* Auth + shell                                                        */
/* ------------------------------------------------------------------ */

function showLoginScreen() {
  const shell = $('#app-shell');
  if (shell) shell.hidden = true;
  let screen = document.getElementById('auth-screen');
  if (!screen) {
    screen = document.createElement('div');
    screen.id = 'auth-screen';
    screen.className = 'auth-screen';
    document.body.appendChild(screen);
  }
  screen.hidden = false;
  screen.innerHTML = `
    <form class="auth-card" id="auth-login-form" autocomplete="off">
      <div class="auth-brand"><img src="/brand-logo.png" alt="MGI"><span>MGI Audit</span></div>
      <h1>访问认证</h1>
      <p class="hint">请输入访问密码登录。</p>
      <label class="field">
        <span>密码 / Token</span>
        <input id="auth-password" type="password" autocomplete="current-password" required>
      </label>
      <p class="form-error" id="auth-error" hidden></p>
      <button class="btn btn-primary btn-block" id="auth-submit" type="submit">登录</button>
    </form>`;
  const form = screen.querySelector('#auth-login-form');
  const input = screen.querySelector('#auth-password');
  const error = screen.querySelector('#auth-error');
  const submit = screen.querySelector('#auth-submit');
  input?.focus();
  form?.addEventListener('submit', async (event) => {
    event.preventDefault();
    const password = String(input?.value || '');
    if (!password) {
      if (error) {
        error.textContent = '请输入密码。';
        error.hidden = false;
      }
      return;
    }
    if (submit) submit.disabled = true;
    try {
      await api('/api/auth/login', { method: 'POST', json: { password } });
      screen.remove();
      if (shell) shell.hidden = false;
      await enterApp();
    } catch (err) {
      if (error) {
        error.textContent = err.message || '登录失败。';
        error.hidden = false;
      }
      if (submit) submit.disabled = false;
    }
  });
}

async function bootApp() {
  try {
    const auth = await api('/api/auth/status');
    if (auth?.auth_required && !auth?.authenticated) {
      showLoginScreen();
      return;
    }
    await enterApp();
  } catch (err) {
    toast(err.message || '加载失败。', 'error');
  }
}

async function enterApp() {
  const boot = await api('/api/bootstrap');
  S.boot = boot;
  S.settings = boot.settings;
  S.runs = boot.runs || [];
  S.sessions = boot.sessions || [];
  const savedEffort = localStorage.getItem('mgiaudit_chat_effort');
  S.chat.effort = savedEffort !== null ? savedEffort : null;
  const savedApproval = localStorage.getItem('mgiaudit_chat_approval');
  const settingApproval = boot.settings?.approval_mode;
  S.chat.approval = CHAT_APPROVAL_OPTIONS.some(([value]) => value === savedApproval)
    ? savedApproval
    : (['readonly', 'auto', 'full'].includes(settingApproval) ? settingApproval : 'auto');
  S.chat.maskFirst = false;
  S.llmForm = {
    base_url: boot.settings?.llm?.base_url || '',
    model: boot.settings?.llm?.model || '',
    api_key: '',
    timeout: boot.settings?.llm?.timeout || 120,
    reasoning_effort: boot.settings?.llm?.reasoning_effort || '',
    mode: boot.settings?.llm?.mode || 'code',
    mock: !!boot.settings?.llm?.mock,
    clear_api_key: false,
    has_api_key: !!boot.settings?.llm?.has_api_key,
  };
  updateShell();
  if (location.hash === '' || location.hash === '#') {
    location.hash = '#/chat';
  }
  route();
}

function updateShell() {
  const ws = S.settings?.workspace?.root || S.settings?.workspace_dir || '—';
  const workspaceName = String(ws).replace(/[\\/]+$/, '').split(/[\\/]/).pop() || ws;
  const wsNode = $('#workspace-path');
  if (wsNode) {
    wsNode.textContent = workspaceName;
    wsNode.title = ws;
  }
  const privacy = $('#privacy-chip');
  if (privacy) {
    const webMode = !!S.settings?.web_mode;
    privacy.title = webMode ? '沙盒计算' : '本地边界';
    privacy.innerHTML = `<span class="presence-dot"></span>${webMode ? '沙盒' : '本地'}`;
  }
  renderSidebarSessions();
  applyUiPreferences();
  applyTheme();
  applySidebarState();
}

function activeWorkspaceRoot() {
  return String(S.settings?.workspace?.root || S.settings?.workspace_dir || '').trim();
}

function workspacePathsMatch(left, right) {
  const normalize = (value) => String(value || '')
    .trim()
    .replace(/\\/g, '/')
    .replace(/\/+$/, '')
    .toLowerCase();
  return normalize(left) === normalize(right);
}

function sessionWorkspaceLabel(item) {
  const workspace = String(item?.workspace_dir || '').trim();
  if (!workspace) return '';
  const activeWorkspace = activeWorkspaceRoot();
  if (activeWorkspace && workspacePathsMatch(workspace, activeWorkspace)) return '';
  return String(
    item?.workspace_name
    || workspace.replace(/[\\/]+$/, '').split(/[\\/]/).pop()
    || workspace,
  );
}

function sessionRowHtml(item) {
  const active = item.id === S.currentSessionId;
  const running = !!S.activeRuns[item.id];
  const pinned = !!item.pinned;
  const workspaceLabel = sessionWorkspaceLabel(item);
  const title = String(item.title || '新会话');
  const tooltip = workspaceLabel ? `${title} · ${item.workspace_dir || workspaceLabel}` : title;
  return `<div class="sb-session ${active ? 'current' : ''} ${pinned ? 'pinned' : ''} ${running ? 'running' : ''}" data-session-id="${esc(item.id)}">
    <button class="sb-session-main" type="button" data-action="select-session" data-id="${esc(item.id)}" title="${esc(tooltip)}">
      ${running ? '<span class="sb-run-dot" aria-label="运行中"></span>' : icon(pinned ? 'pin' : 'chat')}<span class="sb-session-text"><span class="sb-session-title">${esc(title)}</span>${workspaceLabel ? `<span class="sb-session-workspace">${esc(workspaceLabel)}</span>` : ''}</span>
    </button>
    <div class="sb-session-actions">
      <button class="sb-action sb-session-more" type="button" data-action="toggle-session-menu" data-id="${esc(item.id)}" title="会话操作" aria-label="会话操作" aria-haspopup="menu">${icon('more')}</button>
    </div>
  </div>`;
}

function closeSessionMenu() {
  const menu = $('#session-menu');
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  menu.innerHTML = '';
  delete menu.dataset.id;
}

function openSessionMenu(anchor, id) {
  const menu = $('#session-menu');
  if (!menu) return;
  const item = (S.sessions || []).find((entry) => entry.id === id);
  if (!item) return;
  const archived = !!item.archived_at;
  const pinned = !!item.pinned;
  const entries = [
    archived
      ? { action: 'session-menu-archive', label: '恢复会话', icon: 'restore' }
      : { action: 'session-menu-archive', label: '归档会话', icon: 'archive' },
    { action: 'session-menu-rename', label: '重命名', icon: 'edit' },
  ];
  if (!archived) {
    entries.push({
      action: 'session-menu-pin',
      label: pinned ? '取消置顶' : '置顶会话',
      icon: 'pin',
    });
  }
  entries.push({ action: 'session-menu-delete', label: '删除会话', icon: 'trash', danger: true });
  menu.dataset.id = id;
  menu.innerHTML = entries
    .map(
      (entry) => `<button class="session-menu-item ${entry.danger ? 'danger' : ''}" type="button" role="menuitem" data-action="${entry.action}" data-id="${esc(id)}">${icon(entry.icon)}<span>${esc(entry.label)}</span></button>`,
    )
    .join('');
  menu.hidden = false;
  const rect = anchor.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  let top = rect.bottom + 6;
  if (top + menuRect.height > window.innerHeight - 8) {
    top = Math.max(8, rect.top - menuRect.height - 6);
  }
  let left = rect.right - menuRect.width;
  left = Math.min(Math.max(8, left), Math.max(8, window.innerWidth - menuRect.width - 8));
  menu.style.top = `${Math.round(top)}px`;
  menu.style.left = `${Math.round(left)}px`;
}

function renderSidebarSessions() {
  closeSessionMenu();
  const container = $('#sidebar-sessions');
  if (!container) return;
  const all = (S.sessions || []).slice();
  const byUpdated = (a, b) => String(b.updated_at || b.created_at || '').localeCompare(String(a.updated_at || a.created_at || ''));
  const active = all
    .filter((item) => !item.archived_at)
    .sort((a, b) => {
      const ap = a.pinned ? 1 : 0;
      const bp = b.pinned ? 1 : 0;
      if (ap !== bp) return bp - ap;
      return byUpdated(a, b);
    });
  container.innerHTML = active.length
    ? active.map((item) => sessionRowHtml(item)).join('')
    : '<div class="sb-empty">还没有进行中的会话</div>';
}

function applyTheme() {
  const theme = currentTheme();
  document.documentElement.dataset.theme = theme;
  const btn = $('#theme-toggle');
  if (btn) {
    btn.innerHTML = icon(theme === 'dark' ? 'sun' : 'moon');
    btn.title = theme === 'dark' ? '切换为浅色' : '切换为深色';
    btn.setAttribute('aria-label', btn.title);
  }
  if (wordmarkController) wordmarkController.setTheme(theme);
}

const SIDEBAR_COLLAPSED_KEY = 'mgiaudit_web_sidebar_collapsed';

function isMobileNav() {
  return window.matchMedia('(max-width: 860px)').matches;
}

function isSidebarCollapsed() {
  return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
}

function applySidebarState() {
  const shell = $('#app-shell');
  const rail = $('#rail');
  const mobile = isMobileNav();
  if (!mobile) rail?.classList.remove('open');
  const collapsed = !mobile && isSidebarCollapsed();
  shell?.classList.toggle('sidebar-collapsed', collapsed);
  const open = !!rail?.classList.contains('open');
  const btn = $('#sidebar-toggle');
  if (btn) {
    btn.setAttribute('aria-expanded', String(mobile ? open : !collapsed));
    const label = mobile
      ? (open ? '关闭导航' : '打开导航')
      : (collapsed ? '展开侧边栏' : '收起侧边栏');
    btn.title = label;
    btn.setAttribute('aria-label', label);
  }
}

function closeMobileSidebar() {
  $('#rail')?.classList.remove('open');
  applySidebarState();
}

function toggleSidebar() {
  const rail = $('#rail');
  if (!rail) return;
  if (isMobileNav()) {
    rail.classList.toggle('open');
  } else {
    localStorage.setItem(SIDEBAR_COLLAPSED_KEY, isSidebarCollapsed() ? '0' : '1');
    rail.classList.remove('open');
  }
  applySidebarState();
}

/* ------------------------------------------------------------------ */
/* Routing                                                             */
/* ------------------------------------------------------------------ */

const PAGE_TITLES = {
  home: '新会话',
  chat: '新会话',
  mask: '脱敏',
  doc: '脱敏',
  restore: '还原',
  files: '文件',
  policy: '脱敏策略',
  audit: '审计日志',
  settings: '设置',
};

function route() {
  const raw = (location.hash || '#/chat').replace(/^#\/?/, '').split('?')[0];
  const normalized = raw === 'home' ? 'chat' : raw;
  if (normalized === 'settings') {
    if (!S.view || S.view === 'settings') S.view = 'chat';
    const view = $('#view');
    if (!view?.childElementCount) {
      const pageTitleFallback = translateUiText(PAGE_TITLES[S.view] || '新会话');
      const titleFallback = $('#topbar-title');
      if (titleFallback) titleFallback.textContent = pageTitleFallback;
      renderView();
    }
    openSettingsOverlay();
    return;
  }
  if (S.settingsOpen) closeSettingsOverlay({ keepHash: true });
  const allowed = new Set(['chat', 'mask', 'doc', 'restore', 'files', 'policy', 'audit']);
  S.view = allowed.has(normalized) ? normalized : 'chat';
  $('#rail')?.classList.remove('open');
  applySidebarState();
  const navRoute = S.view === 'doc' ? 'mask' : S.view;
  $$('.nav-link[data-route]').forEach((link) => {
    link.classList.toggle('active', link.dataset.route === navRoute);
  });
  const view = $('#view');
  if (view) view.classList.toggle('view-chat', S.view === 'chat');
  const pageTitle = translateUiText(PAGE_TITLES[S.view] || '新会话');
  const title = $('#topbar-title');
  if (title) title.textContent = pageTitle;
  document.title = `${pageTitle} · MGI Audit`;
  renderView();
}

function renderView() {
  destroyWordmark();
  closeCardSelectMenu();
  const view = $('#view');
  switch (S.view) {
    case 'chat':
      renderChat();
      break;
    case 'mask':
      renderMask();
      break;
    case 'doc':
      renderDoc();
      break;
    case 'restore':
      renderRestore();
      break;
    case 'files':
      renderFiles();
      if (!S.files.loaded) loadFiles();
      break;
    case 'policy':
      renderPolicy();
      if (!S.policy.data && !S.policy.loading) loadPolicy();
      break;
    case 'audit':
      renderAudit();
      if (!S.audit.loaded && !S.audit.loading) loadAudit();
      break;
    default:
      renderChat();
  }
  enhanceCardSelects(view);
  view.focus({ preventScroll: true });
}

/* ------------------------------------------------------------------ */
/* Job progress + approvals                                            */
/* ------------------------------------------------------------------ */

function newJobId() {
  return `web-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
}

async function runWithJob(label, fn, options = {}) {
  const jobId = newJobId();
  const onStage = typeof options?.onStage === 'function' ? options.onStage : null;
  let active = true;
  let polling = false;
  let lastStage = String(label || '');
  const poll = async () => {
    if (!active || polling) return;
    polling = true;
    try {
      const status = await api(`/api/job/status?job_id=${encodeURIComponent(jobId)}`);
      const job = status?.job || status;
      if (
        active
        && job
        && typeof job.stage === 'string'
        && job.stage
        && job.stage !== lastStage
      ) {
        lastStage = job.stage;
        onStage?.(lastStage);
      }
    } catch {
      /* job may finish between polls; ignore */
    } finally {
      polling = false;
    }
  };
  const timer = setInterval(poll, 250);
  try {
    return await fn(jobId);
  } finally {
    active = false;
    clearInterval(timer);
  }
}

async function pollApprovals() {
  if (S.approvalOpen) return;
  try {
    const data = await api('/api/approvals/pending');
    const pending = data.pending || [];
    for (const item of pending) {
      if (S.approvalSeen.has(item.id)) continue;
      S.approvalSeen.add(item.id);
      openApprovalModal(item);
      break;
    }
  } catch {
    /* approvals are optional */
  }
}

function openApprovalModal(item) {
  S.approvalOpen = true;
  let resolved = false;
  const finish = async (decision) => {
    if (resolved) return;
    resolved = true;
    S.approvalOpen = false;
    try {
      await api('/api/approvals/resolve', {
        method: 'POST',
        json: { id: item.id, decision },
      });
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      S.approvalSeen.delete(item.id);
      setTimeout(pollApprovals, 300);
    }
  };
  openModal({
    title: `需要确认：${item.summary || item.tool}`,
    body: `<p>${esc(item.detail || item.summary || '')}</p>
      <p class="hint">工具 <span class="mono">${esc(item.tool || '')}</span>，请求来自当前会话。</p>`,
    actions: [
      { label: '拒绝', className: 'btn-danger', onClick: () => finish('deny') },
      { label: '批准一次', className: 'btn-primary', onClick: () => finish('approve') },
    ],
    onClose: () => {
      if (!resolved) finish('deny');
    },
  });
}

/* ------------------------------------------------------------------ */
/* Modal                                                               */
/* ------------------------------------------------------------------ */

function openModal({ title, bodyHtml, actions = [], onClose = null, modalClass = '' }) {
  const modal = $('#modal');
  if (modal.open) modal.close();
  modal.classList.remove('modal-wide');
  for (const name of String(modalClass || '').split(/\s+/).filter(Boolean)) {
    modal.classList.add(name);
  }
  $('#modal-title').textContent = title || '';
  $('#modal-body').innerHTML = bodyHtml || '';
  const footer = $('#modal-actions');
  footer.innerHTML = '';
  const state = { onClose };
  S.modal = state;
  for (const action of actions) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `btn ${action.className || ''}`.trim();
    btn.textContent = action.label || '确定';
    btn.addEventListener('click', async () => {
      try {
        const keepOpen = await action.onClick?.();
        if (keepOpen !== false) closeModal();
      } catch (err) {
        toast(err.message || String(err), 'error');
      }
    });
    footer.appendChild(btn);
  }
  modal.showModal();
  return modal;
}

function closeModal() {
  const modal = $('#modal');
  if (modal.open) modal.close();
  else cleanupModal();
}

function cleanupModal() {
  const state = S.modal;
  S.modal = null;
  if (state && typeof state.onClose === 'function') {
    try {
      state.onClose();
    } catch {
      /* ignore */
    }
  }
}

function confirmModal(title, message, confirmLabel = '确认', danger = false) {
  return new Promise((resolve) => {
    let settled = false;
    const settle = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    openModal({
      title,
      bodyHtml: `<p>${esc(message)}</p>`,
      actions: [
        { label: '取消', onClick: () => settle(false) },
        {
          label: confirmLabel,
          className: danger ? 'btn-danger' : 'btn-primary',
          onClick: () => settle(true),
        },
      ],
      onClose: () => settle(false),
    });
  });
}

/* ------------------------------------------------------------------ */
/* Data loading                                                        */
/* ------------------------------------------------------------------ */

async function loadRuns() {
  try {
    const data = await api('/api/runs');
    S.runs = data.runs || [];
  } catch {
    /* keep previous list */
  }
}

async function loadSessions() {
  try {
    const data = await api('/api/sessions');
    S.sessions = data.sessions || [];
  } catch {
    /* keep previous list */
  }
  renderSidebarSessions();
}

async function uploadWorkspaceFile(file) {
  const result = await apiBinary('/api/workspace/upload', file, file.name);
  S.files.loaded = false;
  invalidateMentionFiles();
  return result;
}

function bindWorkspaceBrowsePathInput() {
  const input = $('#workspace-browse-path');
  if (!input) return;
  input.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    loadWorkspaceBrowse(input.value);
  });
}

function renderWorkspaceBrowserError(path, message) {
  const body = $('#modal-body');
  if (!body) return;
  body.innerHTML = `<div class="dir-picker">
    <div class="dir-picker-path">
      <input id="workspace-browse-path" type="text" value="${esc(path || '')}" spellcheck="false" autocomplete="off" placeholder="输入目录路径后点击前往">
      <button class="btn" type="button" data-action="workspace-browse-go">前往</button>
    </div>
    <div class="dir-picker-error">${esc(message || '无法读取目录。')}</div>
  </div>`;
  bindWorkspaceBrowsePathInput();
}

function renderWorkspaceBrowser(data) {
  const body = $('#modal-body');
  if (!body) return;
  const shortcuts = (data.shortcuts || [])
    .map(
      (item) => `<button class="dir-shortcut" type="button" data-action="workspace-browse-enter" data-path="${esc(item.path)}">${icon('folder')}<span>${esc(item.label)}</span></button>`,
    )
    .join('');
  const parentRow = data.parent
    ? `<button class="dir-row parent" type="button" data-action="workspace-browse-enter" data-path="${esc(data.parent)}">${icon('folder')}<span class="dir-name">.. 上一级</span>${icon('chevron', 'chevron')}</button>`
    : '';
  const rows = (data.dirs || []).length
    ? data.dirs
        .map(
          (item) => `<button class="dir-row" type="button" data-action="workspace-browse-enter" data-path="${esc(item.path)}">${icon('folder')}<span class="dir-name">${esc(item.name)}</span>${icon('chevron', 'chevron')}</button>`,
        )
        .join('')
    : '<div class="dir-picker-empty">此目录下没有子文件夹</div>';
  body.innerHTML = `<div class="dir-picker">
    ${shortcuts ? `<div class="dir-picker-shortcuts">${shortcuts}</div>` : ''}
    <div class="dir-picker-path">
      <input id="workspace-browse-path" type="text" value="${esc(data.path || '')}" spellcheck="false" autocomplete="off" placeholder="输入目录路径后点击前往">
      <button class="btn" type="button" data-action="workspace-browse-go">前往</button>
    </div>
    <div class="dir-picker-error" id="workspace-browse-error" hidden></div>
    <div class="dir-list" role="list">${parentRow}${rows}</div>
    <p class="dir-picker-current">当前目录：<span class="mono">${esc(data.path || '')}</span></p>
  </div>`;
  bindWorkspaceBrowsePathInput();
}

async function loadWorkspaceBrowse(path = '') {
  const modal = $('#modal');
  if (!modal?.open) return;
  const requestId = (S.workspaceBrowser?.requestId || 0) + 1;
  if (!S.workspaceBrowser) S.workspaceBrowser = { path: '', data: null, requestId };
  S.workspaceBrowser.requestId = requestId;
  const target = String(path || '').trim();
  const query = target ? `?path=${encodeURIComponent(target)}` : '';
  try {
    const data = await api(`/api/workspace/browse${query}`);
    if (!S.workspaceBrowser || S.workspaceBrowser.requestId !== requestId || !$('#modal')?.open) return;
    S.workspaceBrowser.path = data.path || '';
    S.workspaceBrowser.data = data;
    renderWorkspaceBrowser(data);
  } catch (err) {
    if (!S.workspaceBrowser || S.workspaceBrowser.requestId !== requestId || !$('#modal')?.open) return;
    if (S.workspaceBrowser.data) {
      const errorNode = $('#workspace-browse-error');
      if (errorNode) {
        errorNode.textContent = err.message || '无法读取目录。';
        errorNode.hidden = false;
      } else {
        toast(err.message, 'error');
      }
    } else {
      renderWorkspaceBrowserError(target, err.message);
    }
  }
}

async function browseWorkspaceDirectory() {
  const input = $('#settings-workspace-dir');
  const initial = String(input?.value || S.settings?.workspace?.root || '').trim();
  const button = document.querySelector('[data-action="workspace-browse-open"]');
  if (button) button.disabled = true;
  try {
    const data = await api('/api/workspace/pick-directory', {
      method: 'POST',
      json: { initial },
    });
    if (data?.native) {
      if (data.cancelled) return;
      if (data.path) {
        if (input) input.value = data.path;
        await applyWorkspaceDirectoryInput(data.path);
      }
      return;
    }
    await openWorkspaceDirectoryPicker(initial);
  } catch (err) {
    toast(err.message || String(err), 'error');
  } finally {
    if (button) button.disabled = false;
  }
}

async function openWorkspaceDirectoryPicker(startPath = '') {
  const initial = String(startPath || S.settings?.workspace?.root || '').trim();
  S.workspaceBrowser = { path: initial, data: null, requestId: 0 };
  openModal({
    title: '选择工作区目录',
    bodyHtml: '<div class="dir-picker"><div class="dir-picker-empty">正在读取目录…</div></div>',
    actions: [
      { label: '取消' },
      {
        label: '选择此文件夹',
        className: 'btn-primary',
        onClick: async () => {
          const chosen = String(S.workspaceBrowser?.path || '').trim();
          if (!chosen) {
            toast('请先进入一个目录。', 'error');
            return false;
          }
          const input = $('#settings-workspace-dir');
          if (input) input.value = chosen;
          await applyWorkspaceDirectoryInput(chosen);
          return true;
        },
      },
    ],
    onClose: () => {
      S.workspaceBrowser = null;
    },
  });
  await loadWorkspaceBrowse(initial);
}

async function applyWorkspaceDirectoryInput(rawValue = null) {
  const input = $('#settings-workspace-dir');
  const target = String(rawValue ?? input?.value ?? '').trim();
  const current = String(S.settings?.workspace?.root || S.settings?.workspace_dir || '').trim();
  if (!target) {
    toast('请输入工作区目录。', 'error');
    if (input) input.value = current;
    return false;
  }
  if (target === current) return true;
  try {
    const root = await changeWorkspaceDir(target);
    toast(`工作区已切换：${root}`);
    return true;
  } catch (err) {
    if (input) input.value = current;
    toast(err.message || String(err), 'error');
    return false;
  }
}

async function switchWorkspaceRoot(
  target,
  { resetChat = true, clearDrafts = true } = {},
) {
  const next = String(target || '').trim();
  if (!next) throw new ApiError('请输入工作区目录。');
  const data = await api('/api/settings', {
    method: 'PUT',
    json: { workspace_dir: next },
  });
  S.settings = data.settings || S.settings;
  if (S.settings?.skills) {
    S.boot = { ...(S.boot || {}), skills: S.settings.skills };
  }
  invalidateMentionFiles();
  S.files.items = [];
  S.files.selected = new Set();
  S.files.loaded = false;
  S.files.query = '';
  S.files.error = '';
  if (resetChat) {
    S.currentSessionId = null;
    S.session = { id: null, title: '新会话', messages: [] };
    S.sessionStats = null;
    S.sessionStatsSessionId = '';
    S.chat.popup = null;
    S.chat.attachments = [];
    S.chat.usagePopover = null;
  }
  if (clearDrafts) {
    S.drafts = {};
    S.sessionErrors = {};
  }
  closeCardSelectMenu();
  await loadSessions();
  await loadRuns();
  updateShell();
  if (resetChat) {
    if (S.view === 'chat') renderChat();
    else renderView();
    if (S.settingsOpen) renderSettings();
  }
  return S.settings?.workspace?.root || S.settings?.workspace_dir || next;
}

async function changeWorkspaceDir(target) {
  return switchWorkspaceRoot(target, { resetChat: true, clearDrafts: true });
}

async function loadFiles() {
  try {
    const query = S.files.query ? `?q=${encodeURIComponent(S.files.query)}` : '';
    const data = await api(`/api/workspace/files${query}`);
    S.files.items = data.files || [];
    if (!(S.files.selected instanceof Set)) S.files.selected = new Set();
    const visible = new Set(S.files.items.map((item) => item.path));
    for (const path of Array.from(S.files.selected)) {
      if (!visible.has(path)) S.files.selected.delete(path);
    }
    S.files.loaded = true;
    S.files.error = '';
  } catch (err) {
    S.files.error = err.message;
    S.files.loaded = true;
  }
  if (S.view === 'files') renderFiles();
}

/* ------------------------------------------------------------------ */
/* File picker modal from workspace                                    */
/* ------------------------------------------------------------------ */

async function openWorkspacePicker({ title, extensions = [], onPick }) {
  let files = [];
  try {
    const data = await api('/api/workspace/files');
    files = data.files || [];
  } catch (err) {
    toast(err.message, 'error');
    return;
  }
  const filtered = extensions.length
    ? files.filter((item) => extensions.some((ext) => String(item.name || '').toLowerCase().endsWith(ext)))
    : files;
  const rows = filtered.length
    ? filtered
        .map(
          (item) => `<tr>
        <td class="file-name">${esc(item.name)}</td>
        <td>${esc(item.kind_label || item.kind || '')}</td>
        <td class="mono">${fmtSize(item.size)}</td>
        <td class="actions"><button class="btn btn-small js-pick-file" type="button" data-path="${esc(item.path)}">选择</button></td>
      </tr>`,
        )
        .join('')
    : `<tr><td colspan="4" class="muted">工作区没有符合条件的文件，请先上传。</td></tr>`;
  openModal({
    title,
    bodyHtml: `<p class="hint">工作区文件：${esc(S.settings?.workspace?.root || '')}</p>
      <table class="file-table"><thead><tr><th>文件名</th><th>类型</th><th>大小</th><th></th></tr></thead><tbody>${rows}</tbody></table>`,
    actions: [{ label: '关闭' }],
  });
  $$('.js-pick-file', $('#modal-body')).forEach((btn) => {
    btn.addEventListener('click', async () => {
      const path = btn.dataset.path;
      closeModal();
      await onPick(path);
    });
  });
}

async function fetchWorkspaceFile(path, name = '') {
  const response = await fetch(`/api/workspace/file?path=${encodeURIComponent(path)}`, {
    credentials: 'same-origin',
  });
  if (response.status === 401) {
    throw new ApiError('未授权。', 401);
  }
  if (!response.ok) throw new ApiError(`读取工作区文件失败（HTTP ${response.status}）`, response.status);
  const blob = await response.blob();
  return new File([blob], name || path.split('/').pop() || 'file', { type: blob.type });
}

/* ------------------------------------------------------------------ */
/* Agent workspace                                                     */
/* ------------------------------------------------------------------ */

function chatModelLabel() {
  return S.settings?.llm?.mock
    ? 'Mock 离线模式'
    : (S.settings?.llm?.model || '未配置模型');
}

function chatModelId() {
  return S.settings?.llm?.mock ? '' : String(S.settings?.llm?.model || '');
}

const CHAT_EFFORT_OPTIONS = [
  ['off', '关闭'],
  ['low', '低'],
  ['high', '中'],
  ['max', '高'],
];

function chatEffortLabel(value) {
  const key = String(value || 'off');
  const found = CHAT_EFFORT_OPTIONS.find(([item]) => item === key)
    || CHAT_EFFORT_OPTIONS.find(([item]) => item === ({ none: 'off', minimal: 'low', medium: 'high', xhigh: 'max' })[key]);
  return found ? found[1] : CHAT_EFFORT_OPTIONS[0][1];
}

function selectedChatEffort() {
  if (S.chat.effort !== null && S.chat.effort !== undefined) return String(S.chat.effort);
  return String(S.settings?.llm?.reasoning_effort || 'off');
}

async function loadAvailableModels({ force = false } = {}) {
  if (S.settings?.llm?.mock) {
    S.models = [];
    S.modelsLoaded = true;
    S.modelsLoading = false;
    S.modelsMessage = '当前为 Mock 离线模式，无远程模型。';
    renderChatModelMenu();
    if (S.settingsOpen && S.settingsTab === 'models') renderSettings();
    return false;
  }
  if (S.modelsLoading) return false;
  if (!force && S.modelsLoaded && S.models.length) return true;
  S.modelsLoading = true;
  S.modelsMessage = '';
  if (S.settingsOpen && S.settingsTab === 'models') renderSettings();
  renderChatModelMenu();
  let ok = false;
  try {
    const data = await api('/api/llm/models');
    S.models = Array.isArray(data?.models) ? data.models : [];
    S.modelsLoaded = true;
    if (!data?.ok) {
      S.modelsMessage = data?.message || '无法获取模型列表。';
    } else if (!S.models.length) {
      S.modelsMessage = '当前服务没有返回可用模型。';
    }
    ok = !!data?.ok;
  } catch (err) {
    S.models = [];
    S.modelsLoaded = true;
    S.modelsMessage = err.message || '无法获取模型列表。';
  } finally {
    S.modelsLoading = false;
    renderChatModelMenu();
    if (S.settingsOpen && S.settingsTab === 'models') renderSettings();
  }
  return ok;
}

async function selectChatModel(model) {
  const value = String(model || '').trim();
  if (!value) return;
  if (value === chatModelId()) {
    closeModelMenu();
    return;
  }
  if (Object.keys(S.activeRuns || {}).length > 0) {
    toast('有会话正在运行，请完成或停止后再切换模型。', 'error');
    return;
  }
  try {
    const data = await api('/api/settings', {
      method: 'PUT',
      json: { llm: { model: value } },
    });
    S.settings = data.settings || S.settings;
    if (S.llmForm) S.llmForm.model = value;
    const label = $('#chat-model-label');
    if (label) label.textContent = chatModelLabel();
    const trigger = $('#chat-model-trigger');
    if (trigger) trigger.title = `切换模型：${chatModelLabel()}`;
    renderChatModelMenu();
    closeModelMenu();
    if (S.settingsOpen && S.settingsTab === 'models') renderSettings();
    toast(`已切换模型：${value}`);
  } catch (err) {
    toast(err.message || '切换模型失败。', 'error');
  }
}

const CHAT_APPROVAL_OPTIONS = [
  ['readonly', '仅可查看', '只能查看与计算，不能写入文件或执行命令'],
  ['auto', '工作区内修改', '允许沙盒内的写入与命令，覆盖导出前确认'],
  ['full', '完全权限', '自动执行所有工具，不再请求确认'],
];
const CHAT_APPROVAL_ICONS = { readonly: 'eye', auto: 'shield', full: 'unlock' };

function selectedChatApproval() {
  const value = String(S.chat.approval || 'auto');
  return CHAT_APPROVAL_OPTIONS.some(([mode]) => mode === value) ? value : 'auto';
}

function chatApprovalMeta(mode) {
  return CHAT_APPROVAL_OPTIONS.find(([value]) => value === mode) || CHAT_APPROVAL_OPTIONS[1];
}

function chatDraftKey() {
  return S.currentSessionId || '__new__';
}

function saveChatDraft() {
  S.drafts[chatDraftKey()] = {
    draft: S.chat.draft || '',
    attachments: (S.chat.attachments || []).slice(),
  };
}

function restoreChatDraft(key) {
  const saved = S.drafts[key];
  S.chat.draft = saved?.draft || '';
  S.chat.attachments = saved?.attachments ? clone(saved.attachments) : [];
  S.chat.error = S.sessionErrors[key] || '';
}

function currentChatRun() {
  return S.currentSessionId ? S.activeRuns[S.currentSessionId] || null : null;
}

function composerBaseCommands() {
  const actions = {
    new: 'new',
    clear: 'new',
    mask: 'navigate',
    restore: 'navigate',
    files: 'navigate',
    policy: 'navigate',
    audit: 'navigate',
    model: 'settings-llm',
    prefs: 'settings-prefs',
    workspace: 'workspace',
    analyze: 'insert',
    skill: 'insert',
    compact: 'compact',
    help: 'help',
  };
  const out = [];
  const seen = new Set();
  const add = (name, item = {}) => {
    name = String(name || '').trim().toLowerCase();
    if (!name || seen.has(name)) return;
    seen.add(name);
    const action = actions[name] || 'insert';
    let insert = '';
    if (name === 'analyze') insert = '/analyze ';
    else if (name === 'skill') insert = '/skill ';
    out.push({
      name,
      display: `/${name}`,
      usage: item.usage || `/${name}`,
      desc: item.desc || '',
      action,
      insert,
    });
  };
  for (const item of S.boot?.commands || []) {
    add(item.name, item);
  }
  [
    ['new', '新建会话'],
    ['compact', '压缩当前会话上下文'],
    ['skill', '按技能指令执行，例如 /skill reconcile 问题'],
    ['help', '查看可用命令与 @ 文件用法'],
  ].forEach(([name, desc]) => {
    if (!seen.has(name)) add(name, { desc });
  });
  const skills = S.boot?.skills || S.settings?.skills || [];
  for (const skill of skills) {
    const id = String(skill?.id || '').trim();
    if (!id) continue;
    out.push({
      name: `skill:${id}`,
      display: `/skill ${id}`,
      usage: `/skill ${id} <问题>`,
      desc: skill.description || skill.name || '',
      action: 'insert',
      insert: `/skill ${id} `,
      skill: true,
    });
  }
  return out;
}

function filteredCommandItems(query) {
  const q = String(query || '').toLowerCase();
  return composerBaseCommands().filter((item) => {
    if (!q) return true;
    return item.name.toLowerCase().includes(q)
      || item.display.toLowerCase().includes(q)
      || String(item.desc || '').toLowerCase().includes(q);
  });
}

function mentionFileItems(query) {
  const q = String(query || '').toLowerCase();
  const files = Array.isArray(S.chat.workspaceFiles) ? S.chat.workspaceFiles : [];
  return files
    .filter((item) => {
      if (!q) return true;
      return String(item.name || '').toLowerCase().includes(q)
        || String(item.path || '').toLowerCase().includes(q);
    })
    .slice(0, 40);
}

function scrollComposerPopupToActive(node) {
  if (!node || node.hidden) return;
  const active = node.querySelector('.composer-popup-item.active');
  if (!active) return;
  const nodeRect = node.getBoundingClientRect();
  const activeRect = active.getBoundingClientRect();
  if (activeRect.top < nodeRect.top + 4) {
    node.scrollTop -= nodeRect.top + 4 - activeRect.top;
  } else if (activeRect.bottom > nodeRect.bottom - 4) {
    node.scrollTop += activeRect.bottom - nodeRect.bottom + 4;
  }
}

function renderComposerPopup() {
  const node = $('#composer-popup');
  if (!node) return;
  const popup = S.chat.popup;
  if (!popup) {
    node.hidden = true;
    node.innerHTML = '';
    return;
  }
  if (popup.kind === 'command') {
    popup.items = filteredCommandItems(popup.query);
  } else {
    popup.items = mentionFileItems(popup.query);
  }
  popup.index = Math.max(0, Math.min(popup.index || 0, Math.max(0, popup.items.length - 1)));
  if (!popup.items.length) {
    if (popup.kind === 'file') {
      const hasFiles = Array.isArray(S.chat.workspaceFiles) && S.chat.workspaceFiles.length > 0;
      const message = S.chat.workspaceFilesError
        ? `读取工作区文件失败：${S.chat.workspaceFilesError}`
        : (S.chat.workspaceFiles === null
          ? '正在读取工作区文件…'
          : (hasFiles && popup.query ? '没有匹配的工作区文件' : '工作区没有可引用的文件，可先上传或更改工作区目录'));
      node.innerHTML = `<div class="composer-popup-head">引用工作区文件</div><div class="composer-popup-empty">${esc(message)}</div>`;
      node.hidden = false;
      return;
    }
    if (popup.query) {
      node.innerHTML = `<div class="composer-popup-head">命令</div><div class="composer-popup-empty">没有匹配的命令</div>`;
      node.hidden = false;
      return;
    }
    node.hidden = true;
    node.innerHTML = '';
    return;
  }
  if (popup.kind === 'command') {
    node.innerHTML = `<div class="composer-popup-head">命令</div>${popup.items
      .map(
        (item, index) => `<button class="composer-popup-item ${index === popup.index ? 'active' : ''}" type="button" data-action="pick-composer-item" data-index="${index}">
          <span class="cpi-title">${esc(item.display)}</span>
          <span class="cpi-desc">${esc(item.desc || '')}</span>
        </button>`,
      )
      .join('')}`;
  } else {
    const files = popup.items;
    node.innerHTML = `<div class="composer-popup-head">引用工作区文件</div>${files
      .map(
        (item, index) => `<button class="composer-popup-item ${index === popup.index ? 'active' : ''}" type="button" data-action="pick-composer-item" data-index="${index}">
          <span class="cpi-title">@${esc(item.name)}</span>
          <span class="cpi-desc">${esc(item.path !== item.name ? item.path : fmtSize(item.size))}</span>
        </button>`,
      )
      .join('')}`;
  }
  node.hidden = false;
  scrollComposerPopupToActive(node);
}

function invalidateMentionFiles() {
  S.chat.workspaceFiles = null;
  S.chat.workspaceFilesError = '';
  S.chat.workspaceFilesLoading = false;
}

async function loadMentionFiles(force = false) {
  if (S.chat.workspaceFilesLoading) return;
  if (!force && S.chat.workspaceFiles !== null) return;
  const showLoading = S.chat.workspaceFiles === null;
  S.chat.workspaceFilesLoading = true;
  S.chat.workspaceFilesError = '';
  if (showLoading) renderComposerPopup();
  try {
    const data = await api('/api/workspace/files');
    S.chat.workspaceFiles = Array.isArray(data.files) ? data.files : [];
  } catch (err) {
    if (S.chat.workspaceFiles === null) S.chat.workspaceFiles = [];
    S.chat.workspaceFilesError = err?.message || '请求失败';
  } finally {
    S.chat.workspaceFilesLoading = false;
  }
  if (S.chat.popup?.kind === 'file') {
    const input = $('#chat-input');
    if (input) updateComposerPopupFromInput(input, true);
    else renderComposerPopup();
  }
}

function updateComposerPopupFromInput(input, keepIndex = false) {
  if (!input) return;
  const pos = input.selectionStart ?? input.value.length;
  const before = input.value.slice(0, pos);
  const match = before.match(/(?:^|[^A-Za-z0-9_/@])([/@])([^\s/@]*)$/);
  if (!match) {
    S.chat.popup = null;
    renderComposerPopup();
    return;
  }
  const kind = match[1] === '/' ? 'command' : 'file';
  const query = match[2] || '';
  const start = before.length - query.length - 1;
  if (kind === 'command' && start !== 0 && /[A-Za-z0-9_/@]/.test(before[start - 1] || '')) {
    S.chat.popup = null;
    renderComposerPopup();
    return;
  }
  const prev = S.chat.popup;
  const sameMention = !!(prev && prev.kind === kind && prev.start === start);
  if (sameMention) {
    if (prev.query !== query) {
      prev.query = query;
      prev.index = 0;
    }
    prev.end = pos;
  } else {
    S.chat.popup = { kind, query, start, end: pos, index: 0, items: [] };
  }
  renderComposerPopup();
  if (kind === 'file' && !sameMention) loadMentionFiles(true);
}

function closeComposerPopup() {
  S.chat.popup = null;
  renderComposerPopup();
}

function replaceComposerRange(start, end, text) {
  const input = $('#chat-input');
  const value = input ? input.value : S.chat.draft;
  const next = String(value || '').slice(0, start) + text + String(value || '').slice(end);
  if (input) {
    input.value = next;
    const caret = start + text.length;
    try {
      input.focus();
      input.setSelectionRange(caret, caret);
    } catch {
      /* ignore */
    }
    resizeChatInput(input);
    S.chat.draft = next;
  } else {
    S.chat.draft = next;
  }
  closeComposerPopup();
}

function showCommandHelp() {
  const commands = composerBaseCommands();
  const rows = commands
    .map(
      (item) => `<tr><td class="mono">${esc(item.display)}</td><td>${esc(item.desc || '')}</td><td class="mono muted">${esc(item.usage || '')}</td></tr>`,
    )
    .join('');
  const hint = currentUiLanguage() === 'en'
    ? 'Type <span class="mono">/</span> for commands or <span class="mono">@</span> to reference workspace files. Use arrow keys to navigate, and Enter or Tab to confirm.'
    : '输入 <span class="mono">/</span> 调用命令，输入 <span class="mono">@</span> 引用工作区文件；也可以用键盘上下键选择、Enter 或 Tab 确认。';
  openModal({
    title: '命令与 @ 文件引用',
    bodyHtml: `<p class="hint">${hint}</p>
      <table class="file-table"><thead><tr><th>命令</th><th>说明</th><th>用法</th></tr></thead><tbody>${rows}</tbody></table>`,
    actions: [{ label: '关闭' }],
  });
}

async function compactCurrentChat() {
  const id = S.currentSessionId;
  if (!id) {
    toast('当前没有可压缩的会话。', 'error');
    return;
  }
  try {
    const data = await api('/api/sessions/compact', { method: 'POST', json: { id } });
    if (data.session) S.session = data.session;
    renderChat();
    toast('已压缩当前会话上下文。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function runSlashAction(action, name, arg = '') {
  if (action === 'new') {
    await newSession();
    return;
  }
  if (action === 'help') {
    showCommandHelp();
    return;
  }
  if (action === 'compact') {
    await compactCurrentChat();
    return;
  }
  if (action === 'workspace') {
    const target = String(arg || '').trim();
    if (!target) {
      toast(`当前工作区：${S.settings?.workspace?.root || S.settings?.workspace_dir || '—'}`);
      return;
    }
    try {
      const root = await changeWorkspaceDir(target);
      toast(`工作区已切换：${root}`);
    } catch (err) {
      toast(err.message, 'error');
    }
    return;
  }
  if (action === 'settings-llm' || action === 'settings-prefs') {
    openSettingsOverlay(action === 'settings-llm' ? 'models' : 'general');
    return;
  }
  if (action === 'navigate') {
    const route = ['mask', 'restore', 'files', 'policy', 'audit'].includes(name) ? name : 'chat';
    location.hash = `#/${route}`;
  }
}

async function pickComposerItem(index) {
  const popup = S.chat.popup;
  const item = popup?.items?.[Number(index)];
  if (!popup || !item) return;
  const start = popup.start;
  const end = popup.end;
  if (popup.kind === 'file') {
    replaceComposerRange(start, end, `@${item.name} `);
    if (isMaskableChatFile(item.name)) toast(`正在读取 ${item.name}…`);
    try {
      const added = await attachWorkspaceChatPath(item.path, item.name);
      if (!added) {
        removeComposerMention(item.name);
        renderChat();
        focusChatInput();
      }
    } catch (err) {
      removeComposerMention(item.name);
      renderChat();
      focusChatInput();
      toast(err.message, 'error');
    }
    return;
  }
  if (item.action === 'insert') {
    replaceComposerRange(start, end, item.insert || `${item.display} `);
    return;
  }
  const input = $('#chat-input');
  if (input) input.value = '';
  S.chat.draft = '';
  closeComposerPopup();
  await runSlashAction(item.action, item.name, '');
}

const TABULAR_CHAT_EXTENSIONS = ['.xlsx', '.xls', '.csv', '.txt'];
const DOCUMENT_CHAT_EXTENSIONS = ['.docx', '.pdf'];

function isTabularChatFile(name) {
  const low = String(name || '').toLowerCase();
  return TABULAR_CHAT_EXTENSIONS.some((ext) => low.endsWith(ext));
}

function isDocumentChatFile(name) {
  const low = String(name || '').toLowerCase();
  return DOCUMENT_CHAT_EXTENSIONS.some((ext) => low.endsWith(ext));
}

function isMaskableChatFile(name) {
  return isTabularChatFile(name) || isDocumentChatFile(name);
}

function attachmentMaskSummary(item) {
  const masking = item?.masking;
  if (!masking) return '';
  if (masking.kind === 'doc' || String(masking.file_kind || '') === 'word' || String(masking.file_kind || '') === 'pdf') {
    let masked = 0;
    let total = 0;
    if (Array.isArray(masking.fields)) {
      for (const field of masking.fields) {
        if (!field || !String(field.value || '').trim()) continue;
        total += 1;
        if (field.checked !== false && field.kind && field.kind !== 'keep') masked += 1;
      }
    } else {
      masked = Number(masking.masked_fields || 0);
      total = masked + Number(masking.kept_fields || 0);
    }
    const seals = masking.redact_seals ? ' · 清除印章' : '';
    if (!masked) return `全部字段保留原文${seals}`;
    return total && total > masked ? `${masked}/${total} 个字段脱敏${seals}` : `${masked} 个字段脱敏${seals}`;
  }
  if (!Array.isArray(masking.selected_sheets)) return '';
  let masked = 0;
  let total = 0;
  for (const sheet of masking.selected_sheets) {
    const columns = masking.states?.[sheet] || {};
    for (const state of Object.values(columns)) {
      total += 1;
      if (state && state.kind && state.kind !== 'keep') masked += 1;
    }
  }
  if (!total) return '未选择字段';
  return masked ? `${masked}/${total} 个字段脱敏` : '全部字段保留原文';
}

function composerAttachmentsHtml() {
  return (S.chat.attachments || [])
    .map((item) => {
      const summary = attachmentMaskSummary(item);
      const editable = isTabularChatFile(item.name)
        ? !!item.inspection
        : isDocumentChatFile(item.name);
      const label = `${esc(item.name)}${summary ? `<span class="attachment-summary"> · ${esc(summary)}</span>` : ''}`;
      const main = editable
        ? `<button class="attachment-edit" type="button" data-action="edit-attachment-mask" data-path="${esc(item.path)}" title="调整脱敏范围">${label}</button>`
        : `<span class="attachment-name">${label}</span>`;
      return `<span class="chip seal attachment-chip">${main}<button type="button" data-action="remove-attachment" data-path="${esc(item.path)}" aria-label="移除附件">×</button></span>`;
    })
    .join('');
}

function buildAttachmentMaskModel(inspected, existingConfig = null) {
  const kindOptions = Array.isArray(S.boot?.kind_options) ? S.boot.kind_options : [];
  const allKinds = kindOptions.map((item) => item.value);
  const selected = existingConfig && Array.isArray(existingConfig.selected_sheets)
    ? new Set(existingConfig.selected_sheets.map((name) => String(name)))
    : null;
  const sheets = (Array.isArray(inspected?.sheets) ? inspected.sheets : []).map((sheet) => {
    const sheetName = String(sheet.sheet || '');
    const perColumn = existingConfig?.states?.[sheetName] || inspected?.states?.[sheetName] || {};
    const columns = (sheet.columns || []).map((col) => {
      const name = String(col.name || '');
      const existing = perColumn[name] || {};
      const allowed = Array.isArray(col.allowed) && col.allowed.length
        ? col.allowed.slice()
        : allKinds.slice();
      const nonKeepKinds = allowed.filter((kind) => kind !== 'keep');
      const fallbackKind = nonKeepKinds[0] || 'keep';
      const suggestedRaw = String(col.kind || 'keep');
      const suggestedKind = suggestedRaw !== 'keep' && allowed.includes(suggestedRaw)
        ? suggestedRaw
        : 'keep';
      const suggestedNonKeep = suggestedKind !== 'keep' ? suggestedKind : fallbackKind;
      let kind = String(existing.kind || col.kind || 'keep');
      if (kind !== 'keep' && !allowed.includes(kind)) kind = fallbackKind;
      if (kind === 'keep' && existing.kind !== 'keep' && col.kind && col.kind !== 'keep' && allowed.includes(col.kind)) {
        kind = String(col.kind);
      }
      let lastKind = kind !== 'keep' ? kind : '';
      if (!lastKind) {
        lastKind = suggestedNonKeep;
      }
      return {
        name,
        sample: col.sample,
        dtype: col.family || col.dtype || '',
        family: col.family || '',
        nonKeepKinds,
        suggestedKind,
        suggestedNonKeep,
        kind,
        lastKind,
        type: String(existing.type || inspected?.states?.[sheetName]?.[name]?.type || 'generic'),
      };
    });
    return {
      name: sheetName,
      rows: Number(sheet.rows || 0),
      cols: Number(sheet.cols || 0),
      selected: selected ? selected.has(sheetName) : true,
      columns,
    };
  });
  return { filename: String(inspected?.filename || ''), sheets };
}

function attachmentMaskDialogInnerHtml(model) {
  const blocks = model.sheets.map((sheet, sheetIndex) => {
    const rows = sheet.columns.map((col, colIndex) => {
      const masked = col.kind !== 'keep';
      const kindChoices = ['keep', ...col.nonKeepKinds];
      const options = kindChoices
        .map((kind) => {
          const selected = masked ? kind === col.lastKind : kind === 'keep';
          return `<option value="${esc(kind)}" ${selected ? 'selected' : ''}>${kind === 'keep' ? '保留原文' : esc(kindLabel(kind))}</option>`;
        })
        .join('');
      const disableCol = !sheet.selected || !col.nonKeepKinds.length;
      return `<tr class="mask-config-row ${masked ? '' : 'is-kept'}">
        <td class="mask-check-cell"><input type="checkbox" data-chat-mask-col-check data-sheet-index="${sheetIndex}" data-col-index="${colIndex}" ${masked ? 'checked' : ''} ${disableCol ? 'disabled' : ''} aria-label="脱敏字段 ${esc(col.name)}"></td>
        <td><strong>${esc(col.name)}</strong><br><span class="mono muted">${esc(col.dtype)}</span></td>
        <td class="sample-cell">${esc(fmtValue(col.sample))}</td>
        <td><select data-chat-mask-col-kind data-sheet-index="${sheetIndex}" data-col-index="${colIndex}" ${(!sheet.selected || !col.nonKeepKinds.length) ? 'disabled' : ''}>${options}</select></td>
      </tr>`;
    }).join('');
    return `<section class="sheet-block mask-config-sheet ${sheet.selected ? '' : 'is-excluded'}" data-sheet-block="${sheetIndex}">
      <div class="sheet-head">
        <h3>${esc(sheet.name)} <span class="muted">· ${sheet.rows} 行 × ${sheet.cols} 列</span></h3>
        <label class="check-row"><input type="checkbox" data-chat-mask-sheet-check data-sheet-index="${sheetIndex}" ${sheet.selected ? 'checked' : ''}> 提供给 Agent</label>
      </div>
      <div style="overflow-x:auto">
        <table class="policy-table mask-config-table">
          <thead><tr><th>脱敏</th><th>字段</th><th>样例</th><th>脱敏方式</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="4" class="muted">没有可处理的列</td></tr>'}</tbody>
        </table>
      </div>
    </section>`;
  }).join('');
  return `<div class="attach-mask-presets" aria-label="批量设置">
      <button type="button" class="btn btn-small" data-mask-preset="suggested">建议</button>
      <button type="button" class="btn btn-small" data-mask-preset="text">脱敏文本</button>
      <button type="button" class="btn btn-small" data-mask-preset="numeric">保留数字</button>
      <button type="button" class="btn btn-small" data-mask-preset="all">全部</button>
    </div>
    <div class="attach-mask-summary" data-attach-mask-summary></div>
    <div class="attach-mask-error alert error" data-attach-mask-error hidden></div>
    ${blocks || '<div class="empty">没有可处理的工作表</div>'}`;
}

function attachmentMaskDialogHtml(model) {
  return `<div id="attach-mask-dialog" class="attach-mask-dialog">${attachmentMaskDialogInnerHtml(model)}</div>`;
}

function updateAttachmentMaskSummary(root, model) {
  let sheets = 0;
  let masked = 0;
  let kept = 0;
  for (const sheet of model.sheets) {
    if (!sheet.selected) continue;
    sheets += 1;
    for (const col of sheet.columns) {
      if (col.kind === 'keep') kept += 1;
      else masked += 1;
    }
  }
  const box = root.querySelector('[data-attach-mask-summary]');
  if (!box) return;
  box.innerHTML = `<span class="chip seal">${sheets} 个工作表</span>
    <span class="chip ok">${masked} 个字段脱敏</span>
    <span class="chip">${kept} 个字段保留原文</span>`;
}

function updateAttachmentMaskSheetBlock(root, model, sheetIndex) {
  const sheet = model.sheets[sheetIndex];
  const block = root.querySelector(`[data-sheet-block="${sheetIndex}"]`);
  if (!sheet || !block) return;
  block.classList.toggle('is-excluded', !sheet.selected);
  block.querySelectorAll('[data-chat-mask-col-check]').forEach((input) => {
    const col = sheet.columns[Number(input.dataset.colIndex)];
    input.disabled = !sheet.selected || !col || !col.nonKeepKinds.length;
  });
  block.querySelectorAll('[data-chat-mask-col-kind]').forEach((select) => {
    const col = sheet.columns[Number(select.dataset.colIndex)];
    select.disabled = !sheet.selected || !col || !col.nonKeepKinds.length;
    if (col) select.value = col.kind === 'keep' ? 'keep' : col.lastKind;
    syncCardSelect(select);
  });
}

function syncAttachmentMaskColumnRow(row, sheet, col) {
  if (!row || !col) return;
  const masked = col.kind !== 'keep';
  row.classList.toggle('is-kept', !masked);
  const check = row.querySelector('[data-chat-mask-col-check]');
  if (check) {
    check.checked = masked;
    check.disabled = !sheet.selected || !col.nonKeepKinds.length;
  }
  const select = row.querySelector('[data-chat-mask-col-kind]');
  if (select) {
    select.value = masked ? col.lastKind : 'keep';
    select.disabled = !sheet.selected || !col.nonKeepKinds.length;
    syncCardSelect(select);
  }
}

function applyAttachmentMaskPreset(model, preset) {
  for (const sheet of model.sheets) {
    for (const col of sheet.columns) {
      if (preset === 'suggested') {
        col.kind = col.suggestedKind || 'keep';
        if (col.kind !== 'keep' && col.suggestedNonKeep) col.lastKind = col.suggestedNonKeep;
        continue;
      }
      if (preset === 'text') {
        if (col.family !== 'text') {
          if (col.kind !== 'keep') col.lastKind = col.kind;
          col.kind = 'keep';
          continue;
        }
        const preferred = col.nonKeepKinds.includes('token')
          ? 'token'
          : (col.suggestedNonKeep !== 'keep' ? col.suggestedNonKeep : col.nonKeepKinds[0]);
        if (preferred && preferred !== 'keep') {
          col.kind = preferred;
          col.lastKind = preferred;
        } else {
          col.kind = 'keep';
        }
        continue;
      }
      if (preset === 'numeric') {
        if (col.family === 'numeric') {
          if (col.kind !== 'keep') col.lastKind = col.kind;
          col.kind = 'keep';
          continue;
        }
        const preferred = col.suggestedNonKeep && col.suggestedNonKeep !== 'keep'
          ? col.suggestedNonKeep
          : (col.nonKeepKinds[0] || 'keep');
        if (preferred !== 'keep') {
          col.kind = preferred;
          col.lastKind = preferred;
        } else {
          col.kind = 'keep';
        }
        continue;
      }
      if (preset === 'all') {
        const preferred = col.suggestedNonKeep && col.suggestedNonKeep !== 'keep'
          ? col.suggestedNonKeep
          : (col.nonKeepKinds[0] || 'keep');
        if (preferred !== 'keep') {
          col.kind = preferred;
          col.lastKind = preferred;
        } else {
          col.kind = 'keep';
        }
      }
    }
  }
}

function wireAttachmentMaskDialog(root, model) {
  root.addEventListener('click', (event) => {
    const btn = event.target instanceof Element ? event.target.closest('[data-mask-preset]') : null;
    if (!btn || !root.contains(btn)) return;
    applyAttachmentMaskPreset(model, btn.dataset.maskPreset || 'suggested');
    closeCardSelectMenu();
    root.innerHTML = attachmentMaskDialogInnerHtml(model);
    enhanceCardSelects(root);
    updateAttachmentMaskSummary(root, model);
  });
  root.addEventListener('change', (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement || target instanceof HTMLSelectElement)) return;
    if (target.hasAttribute('data-chat-mask-sheet-check')) {
      const index = Number(target.dataset.sheetIndex);
      const sheet = model.sheets[index];
      if (!sheet) return;
      sheet.selected = target.checked;
      updateAttachmentMaskSheetBlock(root, model, index);
      updateAttachmentMaskSummary(root, model);
      return;
    }
    if (target.hasAttribute('data-chat-mask-col-check')) {
      const sheet = model.sheets[Number(target.dataset.sheetIndex)];
      const col = sheet?.columns?.[Number(target.dataset.colIndex)];
      if (!sheet || !col) return;
      if (target.checked) {
        col.kind = col.lastKind && col.lastKind !== 'keep' ? col.lastKind : (col.nonKeepKinds[0] || 'keep');
      } else {
        if (col.kind !== 'keep') col.lastKind = col.kind;
        col.kind = 'keep';
      }
      syncAttachmentMaskColumnRow(target.closest('tr'), sheet, col);
      updateAttachmentMaskSummary(root, model);
      return;
    }
    if (target.hasAttribute('data-chat-mask-col-kind')) {
      const sheet = model.sheets[Number(target.dataset.sheetIndex)];
      const col = sheet?.columns?.[Number(target.dataset.colIndex)];
      if (!sheet || !col) return;
      if (target.value === 'keep') {
        if (col.kind !== 'keep') col.lastKind = col.kind;
        col.kind = 'keep';
      } else {
        col.kind = target.value;
        col.lastKind = target.value;
      }
      syncAttachmentMaskColumnRow(target.closest('tr'), sheet, col);
      updateAttachmentMaskSummary(root, model);
    }
  });
}

function attachmentMaskConfigFromModel(model) {
  const selectedSheets = [];
  const states = {};
  for (const sheet of model.sheets) {
    if (!sheet.selected) continue;
    selectedSheets.push(sheet.name);
    states[sheet.name] = {};
    for (const col of sheet.columns) {
      states[sheet.name][col.name] = {
        kind: col.kind === 'keep' ? 'keep' : (col.kind || 'keep'),
        type: col.type || 'generic',
      };
    }
  }
  return { selected_sheets: selectedSheets, states };
}

function openAttachmentMaskDialog({ name, inspected, existing = null, confirmLabel = '确认并添加附件' }) {
  const model = buildAttachmentMaskModel(inspected, existing);
  if (name) model.filename = String(name);
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    openModal({
      title: `确认脱敏范围 · ${model.filename}`,
      modalClass: 'modal-wide',
      bodyHtml: attachmentMaskDialogHtml(model),
      actions: [
        { label: '取消', onClick: () => finish(null) },
        {
          label: confirmLabel,
          className: 'btn-primary',
          onClick: () => {
            const config = attachmentMaskConfigFromModel(model);
            const root = $('#attach-mask-dialog');
            if (!config.selected_sheets.length) {
              const errorNode = root?.querySelector('[data-attach-mask-error]');
              if (errorNode) {
                errorNode.textContent = '请至少选择一个要提供给 Agent 的工作表。';
                errorNode.hidden = false;
              }
              return false;
            }
            finish(config);
            return true;
          },
        },
      ],
      onClose: () => finish(null),
    });
    const root = $('#attach-mask-dialog');
    if (root) {
      wireAttachmentMaskDialog(root, model);
      enhanceCardSelects(root);
      updateAttachmentMaskSummary(root, model);
    }
  });
}

function buildDocAttachmentModel(inspected, existingConfig = null) {
  const info = inspected?.info || {};
  const candidates = Array.isArray(info.candidates) ? info.candidates : [];
  const existingFields = Array.isArray(existingConfig?.fields) ? existingConfig.fields : null;
  const existingMap = new Map(
    (existingFields || [])
      .map((field) => [String(field?.value || '').trim(), field])
      .filter(([value]) => !!value),
  );
  const seen = new Set();
  const fields = [];
  for (const candidate of candidates) {
    const value = String(candidate?.value || '').trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    const existing = existingMap.get(value);
    const suggestedKind = candidate?.kind === 'mask' ? 'mask' : 'token';
    const kind = existing?.kind === 'mask'
      ? 'mask'
      : existing?.kind === 'token'
        ? 'token'
        : suggestedKind;
    fields.push({
      value,
      kind,
      suggestedKind,
      checked: existing ? existing.checked !== false : false,
      count: Number(candidate?.count || 0),
    });
  }
  for (const field of existingFields || []) {
    const value = String(field?.value || '').trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    const kind = field?.kind === 'mask' ? 'mask' : 'token';
    fields.push({
      value,
      kind,
      suggestedKind: kind,
      checked: field?.checked !== false,
      count: 0,
    });
  }
  const filename = String(inspected?.filename || '');
  const fileKind = String(
    inspected?.file_kind
    || (filename.toLowerCase().endsWith('.pdf') ? 'pdf' : 'word'),
  );
  return {
    filename,
    fileKind,
    fields,
    redactSeals: !!existingConfig?.redact_seals,
    sealCount: Number(info.seal_count || 0),
    sealPages: Array.isArray(info.seal_pages) ? info.seal_pages : [],
  };
}

function docAttachmentDialogInnerHtml(model) {
  const rows = model.fields
    .map((field, index) => {
      const kind = field.kind === 'mask' ? 'mask' : 'token';
      return `<div class="field-row ${field.checked !== false ? '' : 'is-kept'}" data-doc-mask-row="${index}">
        <input type="checkbox" data-doc-mask-check="${index}" ${field.checked !== false ? 'checked' : ''} aria-label="启用字段">
        <input class="field-value" type="text" data-doc-mask-value="${index}" value="${esc(field.value)}" aria-label="字段原文">
        <select data-doc-mask-kind="${index}">
          <option value="token" ${kind === 'token' ? 'selected' : ''}>Token 可还原</option>
          <option value="mask" ${kind === 'mask' ? 'selected' : ''}>▇ 打码不可还原</option>
        </select>
        <button class="btn btn-small btn-danger field-remove" type="button" data-doc-mask-remove="${index}">移除</button>
      </div>`;
    })
    .join('');
  const sealPages = model.sealPages.length ? `（第 ${model.sealPages.join('、')} 页）` : '';
  const seals = model.fileKind === 'pdf' && (model.sealCount > 0 || model.redactSeals)
    ? `<label class="check-row" style="margin-top:12px"><input type="checkbox" data-doc-mask-seals ${model.redactSeals ? 'checked' : ''}>
        <span><strong>清除红色印章 / 签章</strong><br><small>检测到 ${model.sealCount} 处候选印章${esc(sealPages)}；此操作不可逆。</small></span>
      </label>`
    : '';
  const lead = currentUiLanguage() === 'en'
    ? `Confirm the masking scope for document <strong>${esc(model.filename)}</strong>. Checked fields are masked before the document text is sent to Agent; unchecked fields are sent as-is.`
    : `为文档 <strong>${esc(model.filename)}</strong> 确认脱敏范围。勾选的字段脱敏后再提供给 Agent；未勾选字段会以原文进入模型上下文。`;
  return `<p class="attach-mask-lead">${lead}</p>
    <div class="attach-mask-presets" aria-label="批量设置">
      <button type="button" class="btn btn-small" data-doc-mask-preset="suggested">恢复建议</button>
      <button type="button" class="btn btn-small" data-doc-mask-preset="token">全部 Token 脱敏</button>
      <button type="button" class="btn btn-small" data-doc-mask-preset="none">全部保留原文</button>
    </div>
    <div class="attach-mask-summary" data-doc-mask-summary></div>
    <div class="attach-mask-error alert error" data-doc-mask-error hidden></div>
    <div class="field-list" id="doc-mask-fields">${rows || '<div class="empty" style="border:0">未自动识别到字段，可在下方手动添加。</div>'}</div>
    <div class="row" style="margin-top:12px">
      <input type="text" data-doc-mask-custom placeholder="手动添加字段原文" style="max-width:240px">
      <select data-doc-mask-custom-kind style="max-width:150px">
        <option value="token" selected>Token 可还原</option>
        <option value="mask">▇ 打码不可还原</option>
      </select>
      <button class="btn btn-small" type="button" data-doc-mask-add>${icon('plus')}添加</button>
    </div>
    ${seals}`;
}

function docAttachmentMaskDialogHtml(model) {
  return `<div id="attach-doc-mask-dialog" class="attach-mask-dialog">${docAttachmentDialogInnerHtml(model)}</div>`;
}

function showDocAttachmentMaskError(root, message) {
  const node = root?.querySelector('[data-doc-mask-error]');
  if (!node) return;
  node.textContent = message || '';
  node.hidden = !message;
}

function updateDocAttachmentMaskSummary(root, model) {
  const box = root?.querySelector('[data-doc-mask-summary]');
  if (!box) return;
  let masked = 0;
  let tokens = 0;
  let masks = 0;
  let kept = 0;
  for (const field of model.fields) {
    if (!String(field.value || '').trim()) continue;
    if (field.checked === false) {
      kept += 1;
      continue;
    }
    masked += 1;
    if (field.kind === 'mask') masks += 1;
    else tokens += 1;
  }
  const warning = kept
    ? '<span class="attach-mask-warning">保留原文字段会进入模型上下文，请确认不含敏感信息。</span>'
    : (!masked && !model.redactSeals
      ? '<span class="attach-mask-warning">未选择脱敏字段，文档原文会进入模型上下文，请确认不含敏感信息。</span>'
      : '');
  box.innerHTML = `<span class="chip seal">${masked} 个字段脱敏</span>
    <span class="chip ok">Token ${tokens} · 打码 ${masks}</span>
    <span class="chip">${kept} 个字段保留原文</span>
    ${model.redactSeals ? '<span class="chip seal">清除印章</span>' : ''}
    ${warning}`;
}

function applyDocAttachmentMaskPreset(model, preset) {
  for (const field of model.fields) {
    if (preset === 'none') {
      field.checked = false;
      continue;
    }
    field.checked = true;
    if (preset === 'token') field.kind = 'token';
    else field.kind = field.suggestedKind === 'mask' ? 'mask' : 'token';
  }
}

function docAttachmentConfigFromModel(model) {
  return {
    kind: 'doc',
    file_kind: model.fileKind,
    fields: model.fields
      .map((field) => ({
        value: String(field.value || '').trim(),
        kind: field.kind === 'mask' ? 'mask' : 'token',
        checked: field.checked !== false,
      }))
      .filter((field) => !!field.value),
    redact_seals: !!model.redactSeals && model.fileKind === 'pdf',
  };
}

function wireDocAttachmentMaskDialog(root, model) {
  const rerender = () => {
    closeCardSelectMenu();
    root.innerHTML = docAttachmentDialogInnerHtml(model);
    enhanceCardSelects(root);
    updateDocAttachmentMaskSummary(root, model);
  };
  root.addEventListener('click', (event) => {
    const target = event.target instanceof Element
      ? event.target.closest('[data-doc-mask-preset], [data-doc-mask-add], [data-doc-mask-remove]')
      : null;
    if (!target || !root.contains(target)) return;
    if (target.hasAttribute('data-doc-mask-preset')) {
      applyDocAttachmentMaskPreset(model, target.dataset.docMaskPreset || 'suggested');
      rerender();
      return;
    }
    if (target.hasAttribute('data-doc-mask-add')) {
      const input = root.querySelector('[data-doc-mask-custom]');
      const kindSelect = root.querySelector('[data-doc-mask-custom-kind]');
      const value = String(input?.value || '').trim();
      if (!value) {
        showDocAttachmentMaskError(root, '请输入要添加的字段原文。');
        input?.focus();
        return;
      }
      if (model.fields.some((field) => String(field.value || '').trim() === value)) {
        showDocAttachmentMaskError(root, '该字段已在列表中。');
        input?.focus();
        return;
      }
      const kind = kindSelect?.value === 'mask' ? 'mask' : 'token';
      model.fields.push({
        value,
        kind,
        suggestedKind: kind,
        checked: true,
        count: 0,
      });
      rerender();
      root.querySelector('[data-doc-mask-custom]')?.focus();
      return;
    }
    if (target.hasAttribute('data-doc-mask-remove')) {
      const index = Number(target.dataset.docMaskRemove);
      if (Number.isInteger(index) && index >= 0 && index < model.fields.length) {
        model.fields.splice(index, 1);
        rerender();
      }
    }
  });
  root.addEventListener('change', (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement || target instanceof HTMLSelectElement)) return;
    if (target.hasAttribute('data-doc-mask-check')) {
      const field = model.fields[Number(target.dataset.docMaskCheck)];
      if (!field) return;
      field.checked = target.checked;
      target.closest('[data-doc-mask-row]')?.classList.toggle('is-kept', !target.checked);
      showDocAttachmentMaskError(root, '');
      updateDocAttachmentMaskSummary(root, model);
      return;
    }
    if (target.hasAttribute('data-doc-mask-kind')) {
      const field = model.fields[Number(target.dataset.docMaskKind)];
      if (!field) return;
      field.kind = target.value === 'mask' ? 'mask' : 'token';
      updateDocAttachmentMaskSummary(root, model);
      return;
    }
    if (target.hasAttribute('data-doc-mask-seals')) {
      model.redactSeals = target.checked;
      updateDocAttachmentMaskSummary(root, model);
    }
  });
  root.addEventListener('input', (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    if (target.hasAttribute('data-doc-mask-value')) {
      const field = model.fields[Number(target.dataset.docMaskValue)];
      if (!field) return;
      field.value = target.value;
      showDocAttachmentMaskError(root, '');
      updateDocAttachmentMaskSummary(root, model);
    }
  });
}

function openDocAttachmentMaskDialog({ name, inspected, existing = null, confirmLabel = '确认并添加附件' }) {
  const model = buildDocAttachmentModel(inspected, existing);
  if (name) model.filename = String(name);
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    openModal({
      title: `确认文档脱敏范围 · ${model.filename}`,
      modalClass: 'modal-wide',
      bodyHtml: docAttachmentMaskDialogHtml(model),
      actions: [
        { label: '取消', onClick: () => finish(null) },
        {
          label: confirmLabel,
          className: 'btn-primary',
          onClick: () => {
            finish(docAttachmentConfigFromModel(model));
            return true;
          },
        },
      ],
      onClose: () => finish(null),
    });
    const root = $('#attach-doc-mask-dialog');
    if (root) {
      wireDocAttachmentMaskDialog(root, model);
      enhanceCardSelects(root);
      updateDocAttachmentMaskSummary(root, model);
    }
  });
}

async function inspectChatAttachment(file) {
  return runWithJob('正在读取文件结构（工作表与字段）…', (jobId) =>
    apiBinary('/api/inspect', file, file.name, { 'X-Job-Id': jobId }),
  );
}

async function inspectChatDocument(file) {
  return runWithJob('正在读取文档（扫描版 PDF 会自动 OCR）…', (jobId) =>
    apiBinary('/api/doc/inspect', file, file.name, { 'X-Job-Id': jobId }),
  );
}

async function inspectWorkspaceChatAttachment(path, name) {
  const documentFile = isDocumentChatFile(name);
  const label = documentFile
    ? '正在读取文档（扫描版 PDF 会自动 OCR）…'
    : '正在读取文件结构（工作表与字段）…';
  return runWithJob(label, (jobId) =>
    api('/api/workspace/inspect', {
      method: 'POST',
      json: { path },
      headers: { 'X-Job-Id': jobId },
    }),
  { onStage: (stage) => toast(stage) });
}

async function configureChatAttachment({ file, path = '', name = '', inspection = null }) {
  const displayName = name || file?.name || String(path || '').split('/').pop() || '文件';
  let masking = null;
  const documentFile = isDocumentChatFile(displayName);
  if (isTabularChatFile(displayName) || documentFile) {
    if (!inspection) {
      if (!file) throw new ApiError('无法读取待脱敏文件。');
      inspection = documentFile
        ? await inspectChatDocument(file)
        : await inspectChatAttachment(file);
    }
    masking = documentFile
      ? await openDocAttachmentMaskDialog({ name: displayName, inspected: inspection })
      : await openAttachmentMaskDialog({ name: displayName, inspected: inspection });
    if (!masking) return false;
  }
  let finalPath = path;
  if (!finalPath) {
    if (!file) return false;
    const uploaded = await uploadWorkspaceFile(file);
    finalPath = uploaded.path;
  }
  const entry = {
    path: finalPath,
    name: displayName,
    inspection,
    masking,
  };
  const existingIndex = S.chat.attachments.findIndex((item) => item.path === finalPath);
  if (existingIndex >= 0) S.chat.attachments[existingIndex] = entry;
  else S.chat.attachments.push(entry);
  S.chat.draft = $('#chat-input')?.value ?? S.chat.draft;
  renderChat();
  focusChatInput();
  toast(`已添加附件：${entry.name}`);
  return true;
}

async function attachWorkspaceChatPath(path, name = '') {
  const displayName = name || String(path || '').split('/').pop() || '文件';
  if (S.chat.attachments.some((item) => item.path === path)) {
    toast('该文件已在附件中。');
    return true;
  }
  if (!isMaskableChatFile(displayName)) {
    S.chat.attachments.push({ path, name: displayName, inspection: null, masking: null });
    S.chat.draft = $('#chat-input')?.value ?? S.chat.draft;
    renderChat();
    focusChatInput();
    toast(`已添加附件：${displayName}`);
    return true;
  }
  const inspection = await inspectWorkspaceChatAttachment(path, displayName);
  return configureChatAttachment({ path, name: displayName, inspection });
}

async function editAttachmentMask(path) {
  const item = S.chat.attachments.find((entry) => entry.path === path);
  if (!item || !isMaskableChatFile(item.name)) return;
  try {
    const documentFile = isDocumentChatFile(item.name);
    let inspection = item.inspection;
    if (!inspection) {
      inspection = await inspectWorkspaceChatAttachment(path, item.name);
    }
    const masking = documentFile
      ? await openDocAttachmentMaskDialog({
        name: item.name,
        inspected: inspection,
        existing: item.masking || null,
        confirmLabel: '保存设置',
      })
      : await openAttachmentMaskDialog({
        name: item.name,
        inspected: inspection,
        existing: item.masking || null,
        confirmLabel: '保存设置',
      });
    if (!masking) return;
    item.inspection = inspection;
    item.masking = masking;
    renderChat();
    toast(`已更新附件脱敏设置：${item.name}`);
  } catch (err) {
    toast(err.message, 'error');
  }
}

function chatComposerHtml() {
  const attachments = composerAttachmentsHtml();
  const run = currentChatRun();
  const busy = !!run;
  const sendButton = busy
    ? `<button class="send-btn stop" type="button" data-action="stop-chat" title="停止" aria-label="停止">${icon('stop')}</button>`
    : `<button class="send-btn" type="button" data-action="send-chat" title="发送" aria-label="发送">${icon('arrow-up')}</button>`;
  const effort = selectedChatEffort();
  const effortLabel = chatEffortLabel(effort);
  const effortMenu = chatEffortMenuHtml(effort);
  const approval = selectedChatApproval();
  const approvalMeta = chatApprovalMeta(approval);
  const approvalMenu = CHAT_APPROVAL_OPTIONS.map(([value, label, desc]) => {
    const active = value === approval;
    return `<button class="composer-permission-option" type="button" role="menuitemradio" aria-checked="${active}" data-action="set-approval-mode" data-mode="${esc(value)}" title="${esc(desc)}">${icon(CHAT_APPROVAL_ICONS[value])}<span>${esc(label)}</span><span class="perm-check">${icon('check')}</span></button>`;
  }).join('');
  return `<div class="agent-composer" id="chat-composer">
    <div class="composer-popup" id="composer-popup" role="listbox" hidden></div>
    <div class="composer-attachments" ${attachments ? '' : 'hidden'}>${attachments}</div>
    <textarea id="chat-input" data-chat-draft rows="1" placeholder="输入问题，/ 调用命令，@ 引用工作区文件…">${esc(S.chat.draft)}</textarea>
    <div class="composer-bottom">
      <div class="composer-left">
        <label class="composer-icon-btn" title="上传文件" aria-label="上传文件">${icon('upload')}<input type="file" accept=".xlsx,.xls,.csv,.txt,.md,.docx,.pdf,.png,.jpg,.jpeg,.gif,.webp,.bmp" data-file-role="chat-upload" hidden></label>
        <button class="composer-icon-btn" type="button" data-action="chat-pick-workspace" title="从工作区添加文件" aria-label="从工作区添加文件">${icon('folder')}</button>
        <div class="composer-permission" id="composer-permission">
          <button class="composer-permission-trigger" id="approval-trigger" type="button" data-action="toggle-approval-menu" aria-haspopup="menu" aria-expanded="false" title="${esc(approvalMeta[2])}">
            ${icon(CHAT_APPROVAL_ICONS[approval])}<span>${esc(approvalMeta[1])}</span>${icon('chevron', 'chevron')}
          </button>
          <div class="composer-permission-menu" id="approval-menu" role="menu" hidden>${approvalMenu}</div>
        </div>
        <label class="composer-option" title="将脱敏副本保存到工作区"><input type="checkbox" id="chat-mask-first" ${S.chat.maskFirst ? 'checked' : ''}> 保存脱敏副本</label>
      </div>
      <div class="composer-right">
        <div class="composer-picker composer-effort-picker">
          <button class="composer-picker-trigger" id="chat-effort-trigger" type="button" data-action="toggle-effort-menu" aria-haspopup="menu" aria-expanded="false" title="思考强度：${esc(effortLabel)}">
            <span class="composer-picker-value" id="chat-effort-label">${esc(effortLabel)}</span>${icon('chevron', 'chevron')}
          </button>
          <div class="composer-picker-menu composer-effort-menu" id="effort-menu" role="menu" hidden>${effortMenu}</div>
        </div>
        <div class="composer-picker composer-model-picker">
          <button class="composer-picker-trigger composer-model-trigger" id="chat-model-trigger" type="button" data-action="toggle-model-menu" aria-haspopup="menu" aria-expanded="false" title="切换模型：${esc(chatModelLabel())}">
            <span class="composer-picker-value" id="chat-model-label">${esc(chatModelLabel())}</span>${icon('chevron', 'chevron')}
          </button>
          <div class="composer-picker-menu composer-model-menu" id="model-menu" role="menu" hidden></div>
        </div>
        ${sendButton}
      </div>
    </div>
  </div>`;
}

function syncApprovalControl() {
  const mode = selectedChatApproval();
  const meta = chatApprovalMeta(mode);
  const trigger = $('#approval-trigger');
  if (trigger) {
    trigger.innerHTML = `${icon(CHAT_APPROVAL_ICONS[mode])}<span>${esc(meta[1])}</span>${icon('chevron', 'chevron')}`;
    trigger.title = meta[2];
    trigger.setAttribute('aria-expanded', trigger.getAttribute('aria-expanded') === 'true' ? 'true' : 'false');
  }
  $$('#approval-menu [data-action="set-approval-mode"]').forEach((button) => {
    button.setAttribute('aria-checked', String(button.dataset.mode === mode));
  });
}

function closeApprovalMenu() {
  const menu = $('#approval-menu');
  const trigger = $('#approval-trigger');
  if (menu) menu.hidden = true;
  if (trigger) trigger.setAttribute('aria-expanded', 'false');
}

function chatEffortMenuHtml(effort) {
  return CHAT_EFFORT_OPTIONS.map(([value, label]) => {
    const active = value === effort;
    return `<button class="composer-choice ${active ? 'active' : ''}" type="button" role="menuitemradio" aria-checked="${active}" data-action="set-chat-effort" data-effort="${esc(value)}"><span class="composer-choice-label">${esc(label)}</span>${active ? `<span class="composer-choice-check">${icon('check')}</span>` : ''}</button>`;
  }).join('');
}

function closeEffortMenu() {
  const menu = $('#effort-menu');
  const trigger = $('#chat-effort-trigger');
  if (menu) menu.hidden = true;
  if (trigger) trigger.setAttribute('aria-expanded', 'false');
}

function closeModelMenu() {
  const menu = $('#model-menu');
  const trigger = $('#chat-model-trigger');
  if (menu) menu.hidden = true;
  if (trigger) trigger.setAttribute('aria-expanded', 'false');
}

function closeComposerPickerMenus() {
  closeEffortMenu();
  closeModelMenu();
}

function syncEffortControl() {
  const effort = selectedChatEffort();
  const label = chatEffortLabel(effort);
  const labelNode = $('#chat-effort-label');
  if (labelNode) labelNode.textContent = label;
  const trigger = $('#chat-effort-trigger');
  if (trigger) trigger.title = `思考强度：${label}`;
  const menu = $('#effort-menu');
  if (menu) menu.innerHTML = chatEffortMenuHtml(effort);
}

function renderChatModelMenu() {
  const menu = $('#model-menu');
  if (!menu) return;
  const current = chatModelId();
  let body = '';
  if (S.modelsLoading) {
    body = '<div class="composer-menu-empty">正在获取模型列表…</div>';
  } else if (!S.models.length) {
    const message = S.modelsMessage || '暂无可用模型，请先在设置中配置 API 连接。';
    body = `<div class="composer-menu-empty">${esc(message)}</div>`;
  } else {
    const models = !current || S.models.includes(current) ? S.models : [current, ...S.models];
    body = `<div class="composer-choice-list">${models
      .map((name) => {
        const active = name === current;
        return `<button class="composer-choice ${active ? 'active' : ''}" type="button" role="menuitemradio" aria-checked="${active}" data-action="set-chat-model" data-model="${esc(name)}"><span class="composer-choice-label">${esc(name)}</span>${active ? `<span class="composer-choice-check">${icon('check')}</span>` : ''}</button>`;
      })
      .join('')}</div>`;
  }
  menu.innerHTML = `<div class="composer-menu-head"><span>选择模型</span><button class="composer-menu-icon-btn" type="button" data-action="refresh-chat-models" title="刷新模型列表" aria-label="刷新模型列表">${icon('refresh')}</button></div>${body}`;
}

function resizeChatInput(input) {
  if (!input) return;
  const maxLines = Math.max(2, Math.min(16, Number(S.settings?.preferences?.composer_max_lines) || 8));
  const maxHeight = maxLines * 22 + 8;
  input.style.maxHeight = `${maxHeight}px`;
  input.style.height = 'auto';
  input.style.height = `${Math.min(Math.max(input.scrollHeight, 24), maxHeight)}px`;
}

function focusChatInput() {
  const input = $('#chat-input');
  if (!input) return;
  input.focus();
  try {
    input.setSelectionRange(input.value.length, input.value.length);
  } catch {
    /* ignore */
  }
}

function wireChatComposer() {
  const composer = $('#chat-composer');
  if (!composer) return;
  ['dragenter', 'dragover'].forEach((name) => {
    composer.addEventListener(name, (event) => {
      event.preventDefault();
      composer.classList.add('dragover');
    });
  });
  composer.addEventListener('dragleave', (event) => {
    if (!composer.contains(event.relatedTarget)) composer.classList.remove('dragover');
  });
  composer.addEventListener('drop', async (event) => {
    event.preventDefault();
    composer.classList.remove('dragover');
    const file = event.dataTransfer?.files?.[0];
    if (file) await attachChatFile(file);
  });
  const popup = $('#composer-popup');
  popup?.addEventListener('mousedown', (event) => event.preventDefault());
  renderChatModelMenu();
  const input = $('#chat-input');
  if (!input) return;
  resizeChatInput(input);
  input.addEventListener('paste', async (event) => {
    const items = Array.from(event.clipboardData?.items || []);
    const images = items
      .filter((item) => item.kind === 'file' && String(item.type || '').startsWith('image/'))
      .map((item) => item.getAsFile())
      .filter(Boolean)
      .map((file, index) => pastedImageFile(file, index));
    if (!images.length) return;
    event.preventDefault();
    for (const file of images) await attachChatFile(file);
  });
  input.addEventListener('input', () => {
    S.chat.draft = input.value;
    closeComposerPickerMenus();
    updateComposerPopupFromInput(input);
  });
  input.addEventListener('click', () => updateComposerPopupFromInput(input));
  input.addEventListener('blur', () => {
    setTimeout(() => {
      if (document.activeElement !== input) closeComposerPopup();
    }, 100);
  });
  input.addEventListener('keydown', (event) => {
    if (event.isComposing) return;
    const activePopup = S.chat.popup;
    if (activePopup && activePopup.items && activePopup.items.length) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        const delta = event.key === 'ArrowDown' ? 1 : -1;
        activePopup.index = (activePopup.index + delta + activePopup.items.length) % activePopup.items.length;
        renderComposerPopup();
        return;
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault();
        pickComposerItem(activePopup.index);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        closeComposerPopup();
        return;
      }
    }
    if (event.key !== 'Enter') return;
    const shortcut = S.settings?.preferences?.send_shortcut || 'enter';
    const shouldSend = shortcut === 'ctrl_enter'
      ? (event.ctrlKey || event.metaKey)
      : !event.shiftKey;
    if (shouldSend) {
      event.preventDefault();
      sendChat();
    }
  });
}

function pastedImageFile(file, index = 0) {
  const rawName = String(file?.name || '');
  if (/\.[a-z0-9]+$/i.test(rawName)) return file;
  const type = String(file?.type || 'image/png').toLowerCase();
  const ext = type === 'image/jpeg' ? 'jpg' : ((type.split('/')[1] || 'png').replace(/[^a-z0-9]/g, '') || 'png');
  const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
  return new File([file], `粘贴图片-${stamp}${index ? `-${index + 1}` : ''}.${ext}`, { type: type || 'image/png' });
}

async function attachChatFile(file) {
  if (!file) return;
  try {
    await configureChatAttachment({ file });
  } catch (err) {
    toast(err.message, 'error');
  }
}

function chatWelcomeHtml() {
  return `<section class="chat-welcome">
    <canvas id="particle-board" role="img" aria-label="MGIAUDIT 像素粒子字标"></canvas>
    <div class="welcome-inner">
      <div class="wordmark-stage" id="wordmark-anchor" aria-hidden="true"></div>
      ${chatComposerHtml()}
    </div>
  </section>`;
}

function pendingAssistantBodyHtml(run) {
  return `<div class="pending-status">
    <span class="pending-dots"><i></i><i></i><i></i></span>
    <span class="pending-copy">正在分析并调用工具…</span>
    <span class="pending-stage" data-run-stage="${esc(run.sessionId)}">${esc(run.stage || '')}</span>
  </div>
  ${renderActivityTrace(run.trace || [])}`;
}

function pendingAssistantHtml(run) {
  return `<div class="msg msg-assistant pending" data-pending-assistant="${esc(run.sessionId)}">
    <span class="msg-avatar" aria-hidden="true">M</span>
    <div class="msg-body">${pendingAssistantBodyHtml(run)}</div>
  </div>`;
}

function updateRunStageDom(run) {
  const node = document.querySelector(`[data-run-stage="${run.sessionId.replaceAll('"', '\\"')}"]`);
  if (node) node.textContent = run.stage || '';
}

function updatePendingAssistantTraceDom(run) {
  const root = document.querySelector(`[data-pending-assistant="${run.sessionId.replaceAll('"', '\\"')}"]`);
  const body = root?.querySelector('.msg-body');
  if (!body) return;
  const currentTrace = body.querySelector('.activity-trace');
  const wasOpen = Boolean(currentTrace?.open);
  const openItems = new Set(
    [...body.querySelectorAll('.trace-item')]
      .map((item, index) => (item.open ? index : -1))
      .filter((index) => index >= 0),
  );
  body.innerHTML = pendingAssistantBodyHtml(run);
  const nextTrace = body.querySelector('.activity-trace');
  if (nextTrace && wasOpen) nextTrace.open = true;
  if (nextTrace) {
    [...nextTrace.querySelectorAll('.trace-item')].forEach((item, index) => {
      if (openItems.has(index)) item.open = true;
    });
  }
}

function shortToolName(name) {
  return String(name || '').replace(/^mgiaudit_/, '').toLowerCase();
}

function toolTraceMeta(name) {
  const short = shortToolName(name);
  if (short === 'bash' || short.includes('bash') || short === 'shell') {
    return { key: 'commands', label: 'Bash', noun: '次命令', previewKeys: ['command', 'cmd'] };
  }
  if (short.includes('run_code')) {
    return { key: 'code', label: 'Run code', noun: '次计算', previewKeys: ['title', 'sheet', 'dataset_id', 'code'] };
  }
  if (short.includes('export')) {
    return { key: 'exports', label: 'Export', noun: '次导出', previewKeys: ['name', 'path', 'filePath'] };
  }
  if (short.includes('write') || short.includes('edit') || short.includes('patch')) {
    const isEdit = short.includes('edit') || short.includes('patch');
    return { key: 'edits', label: isEdit ? 'Edit' : 'Write', noun: '次编辑', previewKeys: ['filePath', 'path', 'file'] };
  }
  if (short === 'grep') {
    return { key: 'reads', label: 'Grep', noun: '次读取', previewKeys: ['pattern', 'query', 'path'] };
  }
  if (short === 'glob') {
    return { key: 'reads', label: 'Glob', noun: '次读取', previewKeys: ['pattern', 'path'] };
  }
  if (short.includes('list_datasets') || short.includes('inspect') || short.includes('read') || short.includes('list')) {
    const label = short.includes('inspect') ? 'Inspect' : (short.includes('list') ? 'List' : 'Read');
    return { key: 'reads', label, noun: '次读取', previewKeys: ['dataset_id', 'path', 'filePath', 'sheet', 'pattern'] };
  }
  if (short === 'webfetch' || short === 'fetch') {
    return { key: 'tools', label: 'Fetch', noun: '次工具', previewKeys: ['url', 'query'] };
  }
  return { key: 'tools', label: short || 'Tool', noun: '次工具', previewKeys: ['command', 'filePath', 'path', 'dataset_id', 'query', 'url'] };
}

function traceInputHint(item) {
  const input = item?.state?.input;
  if (!input) return '';
  if (typeof input === 'string') return String(input).replace(/\s+/g, ' ').slice(0, 100);
  if (typeof input !== 'object') return '';
  const meta = toolTraceMeta(item.name);
  const keys = [...(meta.previewKeys || []), 'command', 'cmd', 'filePath', 'path', 'file', 'dataset_id', 'sheet', 'name', 'query', 'pattern', 'url', 'code', 'title'];
  for (const key of keys) {
    if (!(key in input)) continue;
    const raw = input[key];
    if (raw === null || raw === undefined || raw === '') continue;
    const text = typeof raw === 'string' ? raw : JSON.stringify(raw);
    const clean = String(text).replace(/\s+/g, ' ').trim();
    if (clean) return clean.slice(0, 120);
  }
  return '';
}

function traceToolOutput(item) {
  const content = item?.state?.content;
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .filter((part) => part && part.type === 'text')
      .map((part) => String(part.text || ''))
      .join('\n')
      .trim();
  }
  return '';
}

function traceInputText(input) {
  if (!input) return '';
  if (typeof input === 'string') return input;
  try {
    return JSON.stringify(input, null, 2) || '';
  } catch {
    return String(input);
  }
}

function traceOutputSection(text) {
  const raw = String(text || '');
  const trimmed = raw.trim();
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      return { text: JSON.stringify(JSON.parse(trimmed), null, 2), lang: 'json' };
    } catch {
      return { text: raw, lang: 'json' };
    }
  }
  return { text: raw, lang: '' };
}

function traceToolSections(item, meta) {
  const input = item?.state?.input;
  const inputObject = input && typeof input === 'object' ? input : null;
  const short = shortToolName(item.name);
  const sections = [];
  const add = (label, text, error = false, lang = '', preformatted = false) => {
    const value = String(text ?? '');
    if (!value.trim()) return;
    sections.push({ label, text: value, error, lang, preformatted });
  };
  if (short.includes('run_code')) {
    const displayCode = typeof item?.state?.display_code === 'string' ? item.state.display_code : '';
    const code = displayCode || inputObject?.code;
    if (typeof code === 'string' && code.trim()) {
      add('代码', code, false, 'python', Boolean(displayCode));
      const extra = Object.fromEntries(
        Object.entries(inputObject).filter(([key]) => key !== 'code'),
      );
      if (Object.keys(extra).length) add('参数', traceInputText(extra), false, 'json');
    } else if (input) {
      add('输入', traceInputText(input), false, 'json');
    }
  } else if (short === 'bash' || short.includes('bash') || short === 'shell') {
    const command = inputObject?.command ?? inputObject?.cmd;
    if (command !== undefined && command !== null) add('命令行', String(command), false, 'bash');
    if (inputObject) {
      const extra = Object.fromEntries(
        Object.entries(inputObject).filter(([key]) => key !== 'command' && key !== 'cmd'),
      );
      if (Object.keys(extra).length) add('参数', traceInputText(extra), false, 'json');
    }
    if (!sections.length && input) add('输入', traceInputText(input), false, 'json');
  } else if (short.includes('edit') || short.includes('write') || short.includes('patch')) {
    const path = inputObject?.filePath ?? inputObject?.path ?? inputObject?.file;
    const lang = codeLanguageFromPath(path);
    if (path !== undefined && path !== null) add('文件路径', String(path));
    const oldText = inputObject?.oldString ?? inputObject?.old_string;
    if (oldText !== undefined && oldText !== null) add('原内容', String(oldText), false, lang);
    const newText = inputObject?.newString ?? inputObject?.new_string;
    if (newText !== undefined && newText !== null) add('新内容', String(newText), false, lang);
    const content = inputObject?.content;
    if (content !== undefined && content !== null) add('内容', String(content), false, lang);
    if (!sections.length && input) add('输入', traceInputText(input), false, 'json');
  } else if (input) {
    add('输入', traceInputText(input), false, 'json');
  }
  const output = traceToolOutput(item);
  if (output) {
    const section = traceOutputSection(output);
    add('输出', section.text, false, section.lang);
  }
  const error = item?.state?.error;
  if (error) add('错误', typeof error === 'string' ? error : traceInputText(error), true);
  return sections;
}

function traceStatusWord(status) {
  const value = String(status || '').toLowerCase();
  if (value === 'completed' || value === 'done') return 'finished';
  if (value === 'error' || value === 'failed') return 'failed';
  if (value === 'running' || value === 'in_progress') return 'running';
  if (value === 'pending' || value === 'queued') return 'pending';
  return value || 'finished';
}

function traceDuration(item) {
  const time = item?.time;
  if (!time) return '';
  const start = Number(time.created ?? time.start ?? 0);
  const end = Number(time.completed ?? time.end ?? 0);
  if (start > 0 && end >= start) {
    const raw = end - start;
    const ms = raw >= 10 ? raw : raw * 1000;
    if (ms >= 100) return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`;
  }
  return '';
}

function renderTraceItem(item) {
  if (item.type === 'reasoning') {
    const text = String(item.text || '').trim();
    if (!text) return '';
    const first = text.split('\n').find((line) => line.trim()) || '';
    const excerpt = first.length > 110 ? `${first.slice(0, 110)}…` : first;
    const duration = traceDuration(item);
    return `<details class="trace-item reasoning">
      <summary class="trace-row">
        <span class="trace-tag thought">思考${duration ? ` · ${esc(duration)}` : ''}</span>
        <span class="trace-hint">${esc(excerpt)}</span>
      </summary>
      <div class="trace-detail"><pre class="trace-pre thought">${esc(text.slice(0, 4000))}</pre></div>
    </details>`;
  }
  if (item.type !== 'tool') return '';
  const meta = toolTraceMeta(item.name);
  const status = traceStatusWord(item.state?.status);
  const hint = traceInputHint(item);
  const error = Boolean(item.state?.error);
  const sections = traceToolSections(item, meta);
  const body = sections
    .map((section) => {
      const text = section.preformatted ? section.text : section.text.slice(0, 4000);
      return `<div class="trace-detail-label${section.error ? ' error' : ''}">${esc(section.label)}</div><pre class="trace-pre${section.error ? ' error' : ''}${section.lang ? ' code' : ''}">${section.lang ? highlightCode(text, section.lang, { preformatted: section.preformatted }) : esc(text)}</pre>`;
    })
    .join('');
  return `<details class="trace-item tool ${status}${error ? ' error' : ''}">
    <summary class="trace-row">
      <span class="trace-tag ${esc(meta.key)}">${esc(meta.label)} ${esc(status)}</span>
      ${hint ? `<span class="trace-hint">${esc(hint)}</span>` : ''}
    </summary>
    <div class="trace-detail">${body || '<div class="trace-detail-empty">无附加输出</div>'}</div>
  </details>`;
}

function traceCountLabel(language, key, noun, count) {
  if (language !== 'en') return `${count} ${noun}`;
  const labels = {
    commands: ['command', 'commands'],
    edits: ['edit', 'edits'],
    reads: ['read', 'reads'],
    code: ['calculation', 'calculations'],
    exports: ['export', 'exports'],
    thoughts: ['thought', 'thoughts'],
    tools: ['tool call', 'tool calls'],
  };
  const pair = labels[key] || [noun, noun];
  return `${count} ${pair[count === 1 ? 0 : 1]}`;
}

function renderActivityTrace(rawTrace) {
  const prefs = S.settings?.preferences || {};
  const showTools = prefs.show_tools !== false;
  const showThinking = prefs.show_thinking !== false;
  const trace = (Array.isArray(rawTrace) ? rawTrace : []).filter((item) => {
    if (!item || !item.type) return false;
    if (item.type === 'tool') return showTools;
    if (item.type === 'reasoning') return showThinking && String(item.text || '').trim();
    return false;
  });
  if (!trace.length) return '';
  const counts = new Map();
  const order = [
    ['commands', '次命令'],
    ['edits', '次编辑'],
    ['reads', '次读取'],
    ['code', '次计算'],
    ['exports', '次导出'],
    ['thoughts', '段思考'],
    ['tools', '次工具'],
  ];
  for (const item of trace) {
    const key = item.type === 'reasoning' ? 'thoughts' : toolTraceMeta(item.name).key;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  const language = currentUiLanguage();
  const countText = order
    .filter(([key]) => counts.get(key))
    .map(([key, noun]) => traceCountLabel(language, key, noun, counts.get(key)))
    .join(', ');
  const rows = trace.map((item) => renderTraceItem(item)).filter(Boolean).join('');
  if (!rows) return '';
  const collapseMode = localStorage.getItem('mgiaudit_work_steps_collapse') || 'after_answer';
  return `<details class="activity-trace" ${collapseMode === 'never' ? 'open' : ''}>
    <summary class="activity-summary">
      <span class="activity-counts"><span class="trace-plus" aria-hidden="true"></span>${esc(countText)}</span>
    </summary>
    <div class="activity-list">${rows}</div>
  </details>`;
}

function fmtUsageDuration(ms) {
  const value = Number(ms) || 0;
  if (value <= 0) return '—';
  if (value < 60000) return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)}秒`;
  const totalSeconds = Math.round(value / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}分${seconds}秒`;
}

function fmtUsageTtft(ms) {
  const value = Number(ms) || 0;
  if (value <= 0) return '—';
  return `${(value / 1000).toFixed(1)}秒`;
}

function fmtUsageTps(tps) {
  const value = Number(tps) || 0;
  if (value <= 0) return '—';
  const rounded = value >= 100 ? String(Math.round(value)) : value.toFixed(1);
  return `${rounded} tok/s`;
}

function fmtUsageTokens(value) {
  const number = Number(value) || 0;
  if (number <= 0) return '0';
  const compact = (divisor, digits) => (number / divisor).toFixed(digits).replace(/\.0$/, '');
  if (number >= 1e9) return `${compact(1e9, number >= 1e10 ? 0 : 1)}B`;
  if (number >= 1e6) return `${compact(1e6, number >= 1e7 ? 0 : 1)}M`;
  if (number >= 1e3) return `${compact(1e3, number >= 1e5 ? 0 : 1)}K`;
  return String(Math.round(number));
}

function fmtUsageInt(value) {
  return Math.max(0, Math.round(Number(value) || 0)).toLocaleString('en-US');
}

function fmtMessageTime(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const now = new Date();
  const month = date.getMonth() + 1;
  const day = date.getDate();
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  const year = date.getFullYear() === now.getFullYear() ? '' : `${date.getFullYear()}年`;
  return `${year}${month}月${day}日 ${hh}:${mm}`;
}

function fmtArchivedTime(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return fmtTime(value);
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日 ${hh}:${mm}`;
}

function messageUsageHtml(message) {
  const usage = message?.usage;
  if (!usage || !(Number(usage.total) > 0)) return '';
  const outputTotal = Number(usage.output_total ?? ((Number(usage.output) || 0) + (Number(usage.reasoning) || 0)));
  const cacheHit = Math.max(0, Math.min(100, Math.round(Number(usage.cache_hit_percent || 0))));
  const timing = message?.timing || {};
  const duration = Number(timing.model_ms) > 0 ? ` · 模型用时 ${fmtUsageDuration(timing.model_ms)}` : '';
  const toolDuration = Number(timing.tool_ms) > 0 ? ` · 工具用时 ${fmtUsageDuration(timing.tool_ms)}` : '';
  const tip = `未缓存输入 ${fmtUsageInt(usage.input)} · 缓存读取 ${fmtUsageInt(usage.cache_read)} · 输出 ${fmtUsageInt(outputTotal)} · 缓存命中 ${cacheHit}%${duration}${toolDuration}`;
  return `<span class="msg-usage" title="${esc(tip)}">${icon('database')}<span>用量 ${esc(fmtUsageTokens(usage.total))} tok</span></span>`;
}

function renderChatUsageBar() {
  const bar = $('#chat-usage-bar');
  if (!bar) return;
  const sessionId = S.currentSessionId;
  const stats = S.sessionStats && S.sessionStatsSessionId === sessionId && S.sessionStats.available
    ? S.sessionStats
    : null;
  if (!stats) {
    bar.hidden = true;
    bar.innerHTML = '';
    return;
  }
  const turns = Number(stats.turns || 0);
  const steps = Number(stats.steps || 0);
  const tokens = stats.tokens || {};
  const totalTokens = Number(tokens.total || 0);
  const inputTokens = Number(tokens.input || 0);
  const cacheRead = Number(tokens.cache_read || 0);
  const cacheWrite = Number(tokens.cache_write || 0);
  const outputTotal = Number(tokens.output_total ?? ((Number(tokens.output) || 0) + (Number(tokens.reasoning) || 0)));
  const cacheHit = Math.max(0, Math.min(100, Math.round(Number(stats.cache_hit_percent || 0))));
  const lastHitRaw = Number(stats.last_request_cache_hit_percent);
  const lastCacheHit = Number.isFinite(lastHitRaw) && lastHitRaw > 0
    ? Math.max(0, Math.min(100, Math.round(lastHitRaw)))
    : null;
  const rawContext = Number(stats.context?.percent || 0);
  const contextPercent = Math.max(0, Math.min(100, Number.isFinite(rawContext) ? rawContext : 0));
  const contextRounded = Math.round(contextPercent);
  const measured = Number(stats.context?.measured || 0);
  const limit = Number(stats.context?.limit || 0);
  const breakdown = stats.context?.breakdown || {};
  const systemTokens = Number(breakdown.system || 0);
  const toolsTokens = Number(breakdown.tools || 0);
  const conversationTokens = Number(breakdown.conversation || 0);
  const timing = stats.timing || {};
  const tps = Number(timing.tps || 0);
  const ringClass = contextPercent >= 90 ? 'danger' : contextPercent >= 70 ? 'warn' : '';
  const popover = S.chat.usagePopover || null;
  const openAttr = (name) => (popover === name ? '' : 'hidden');
  const expanded = (name) => String(popover === name);
  bar.hidden = false;
  bar.innerHTML = `
    <div class="usage-controls">
      <div class="usage-control usage-control-stats">
        <button class="usage-pill usage-stats-btn" type="button" data-action="toggle-session-stats" aria-haspopup="dialog" aria-expanded="${expanded('stats')}" title="查看当前会话统计">
          ${icon('gauge')}<span>${turns} 轮 ${steps} 步${tps > 0 ? ` · ${esc(fmtUsageTps(tps))}` : ''}</span>
        </button>
        <div class="usage-card usage-stats-card" id="usage-stats-card" role="dialog" aria-label="会话统计" ${openAttr('stats')}>
          <div class="usage-card-head"><span>${icon('gauge')} 会话统计</span><strong>${turns} 轮 ${steps} 步</strong></div>
          <div class="usage-card-row"><span>模型用时</span><strong>${esc(fmtUsageDuration(timing.model_ms))}</strong></div>
          <div class="usage-card-row"><span>工具调用用时</span><strong>${esc(fmtUsageDuration(timing.tool_ms))}</strong></div>
          <div class="usage-card-row"><span>首 token 平均 (TTFT)</span><strong>${esc(fmtUsageTtft(timing.ttft_ms))}</strong></div>
          <div class="usage-card-row"><span>输出速度 (TPS)</span><strong>${esc(fmtUsageTps(timing.tps))}</strong></div>
        </div>
      </div>
      <div class="usage-control usage-control-tokens">
        <button class="usage-pill usage-tokens-btn" type="button" data-action="toggle-session-tokens" aria-haspopup="dialog" aria-expanded="${expanded('tokens')}" title="累计缓存命中 ${cacheHit}%（含首轮无缓存）${lastCacheHit !== null ? `；最近一次请求命中 ${lastCacheHit}%` : ''}">
          ${icon('database')}<span>${esc(fmtUsageTokens(totalTokens))} tok · 缓存命中 ${cacheHit}%</span>
        </button>
        <div class="usage-card usage-tokens-card" id="usage-tokens-card" role="dialog" aria-label="Token 用量" ${openAttr('tokens')}>
          <div class="usage-card-head"><span>${icon('database')} Token 用量</span><strong>${esc(fmtUsageInt(totalTokens))} tok</strong></div>
          <div class="usage-card-row"><span>缓存命中（累计）</span><strong>${cacheHit}%</strong></div>
          ${lastCacheHit !== null ? `<div class="usage-card-row"><span>最近请求命中</span><strong>${lastCacheHit}%</strong></div>` : ''}
          <div class="usage-card-row"><span>未缓存输入</span><strong>${esc(fmtUsageInt(inputTokens))} tok</strong></div>
          <div class="usage-card-row"><span>缓存读取</span><strong>${esc(fmtUsageInt(cacheRead))} tok</strong></div>
          ${cacheWrite > 0 ? `<div class="usage-card-row"><span>缓存写入</span><strong>${esc(fmtUsageInt(cacheWrite))} tok</strong></div>` : ''}
          <div class="usage-card-row"><span>输出</span><strong>${esc(fmtUsageInt(outputTotal))} tok</strong></div>
        </div>
      </div>
      <div class="usage-control usage-control-context">
        <button class="usage-pill usage-context-btn" type="button" data-action="toggle-session-context" aria-haspopup="dialog" aria-expanded="${expanded('context')}" title="上下文占用：${esc(fmtUsageTokens(measured))} / ${limit > 0 ? esc(fmtUsageTokens(limit)) : '—'}">
          <span class="usage-ctx-ring ${ringClass}" style="--usage-pct: ${contextRounded}"></span>
          <span class="usage-context-value">${contextRounded}%</span>
        </button>
        <div class="usage-card usage-context-card" id="usage-context-card" role="dialog" aria-label="上下文用量" ${openAttr('context')}>
          <div class="usage-context-head"><span>上下文已用 <strong>${contextRounded}%</strong></span><strong>~${esc(fmtUsageTokens(measured))} / ${limit > 0 ? esc(fmtUsageTokens(limit)) : '—'}</strong></div>
          <div class="usage-context-progress"><span style="width: ${contextPercent.toFixed(1)}%"></span></div>
          <div class="usage-breakdown-row"><i class="usage-dot system"></i><span>系统提示词</span><strong>~${esc(fmtUsageTokens(systemTokens))}</strong></div>
          <div class="usage-breakdown-row"><i class="usage-dot tools"></i><span>工具定义</span><strong>~${esc(fmtUsageTokens(toolsTokens))}</strong></div>
          <div class="usage-breakdown-row"><i class="usage-dot conversation"></i><span>对话消息</span><strong>~${esc(fmtUsageTokens(conversationTokens))}</strong></div>
        </div>
      </div>
    </div>`;
}

async function loadSessionStats(sessionId) {
  const sid = String(sessionId || '');
  if (!sid) return null;
  if (S.sessionStatsSessionId !== sid) {
    S.sessionStats = null;
    S.sessionStatsSessionId = sid;
  }
  S.sessionStatsLoading = true;
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(sid)}/stats`);
    const stats = data?.stats || null;
    if (S.currentSessionId === sid) {
      S.sessionStats = stats && stats.available ? stats : null;
      S.sessionStatsSessionId = sid;
      if (S.view === 'chat') renderChatUsageBar();
    }
    return stats;
  } catch {
    if (S.currentSessionId === sid) {
      S.sessionStats = null;
      if (S.view === 'chat') renderChatUsageBar();
    }
    return null;
  } finally {
    if (S.currentSessionId === sid && S.sessionStatsSessionId === sid) {
      S.sessionStatsLoading = false;
    }
  }
}

function renderChat(options = {}) {
  destroyWordmark();
  S.chat.popup = null;
  renderSidebarSessions();
  const messages = Array.isArray(S.session?.messages) ? S.session.messages : [];
  const title = S.session?.title || '新会话';
  const titleNode = $('#topbar-title');
  if (titleNode) titleNode.textContent = title;
  document.title = `${translateUiText(title)} · MGI Audit`;
  const run = currentChatRun();
  const running = !!run;
  const welcome = !S.currentSessionId && !messages.length && !running;
  if (welcome) {
    $('#view').innerHTML = chatWelcomeHtml();
    const canvas = $('#particle-board');
    if (canvas && window.MGIWordmark) {
      wordmarkController = window.MGIWordmark.mount(canvas, {
        theme: currentTheme(),
        anchor: $('#wordmark-anchor'),
      });
    }
    wireChatComposer();
    return;
  }

  const messageHtml = messages.length
    ? messages.map((message, index) => renderMessage(message, index)).join('')
    : (running ? '' : `<div class="chat-empty">开始提问，或上传文件让 Agent 分析。</div>`);
  const pending = running
    ? `<div class="msg msg-user">
        <div class="msg-user-bubble"><div class="msg-content">${esc(run.question)}</div></div>
      </div>
      ${pendingAssistantHtml(run)}`
    : '';

  $('#view').innerHTML = `<div class="chat-main">
    <div class="transcript" id="transcript">
      <div class="transcript-inner">${messageHtml}${pending}</div>
    </div>
    <div class="chat-composer-wrap">${chatComposerHtml()}<div id="chat-usage-bar" class="chat-usage-bar" hidden></div></div>
  </div>`;
  wireChatComposer();
  renderChatUsageBar();
  const transcript = $('#transcript');
  if (transcript) {
    const answers = options.anchorLastAnswer ? transcript.querySelectorAll('.msg-assistant') : [];
    const lastAnswer = answers[answers.length - 1];
    if (lastAnswer) {
      const top = lastAnswer.getBoundingClientRect().top
        - transcript.getBoundingClientRect().top
        + transcript.scrollTop
        - 8;
      transcript.scrollTop = Math.max(0, top);
    } else {
      transcript.scrollTop = transcript.scrollHeight;
    }
  }
}

function maskingReceiptHtml(files) {
  const entries = (Array.isArray(files) ? files : []).filter(
    (item) => item && item.masking && (
      Array.isArray(item.masking.selected_sheets)
      || item.masking.kind === 'doc'
      || String(item.masking.file_kind || '') === 'word'
      || String(item.masking.file_kind || '') === 'pdf'
    ),
  );
  if (!entries.length) return '';
  let totalSheets = 0;
  let totalDocs = 0;
  let totalSeals = 0;
  let totalMasked = 0;
  let totalKept = 0;
  const sections = entries
    .map((item) => {
      const masking = item.masking;
      if (!Array.isArray(masking.selected_sheets)) {
        totalDocs += 1;
        const masked = Number(masking.masked_fields || 0);
        const kept = Number(masking.kept_fields || 0);
        totalMasked += masked;
        totalKept += kept;
        if (masking.redact_seals) totalSeals += 1;
        const details = [
          '文档',
          `${masked} 个字段脱敏`,
          ...(kept ? [`${kept} 个字段保留原文`] : []),
          ...(masking.redact_seals ? ['清除印章'] : []),
        ].join(' · ');
        return `<div class="mask-receipt-file">
          <div class="mask-receipt-file-name">${esc(item.name || item.path || '附件')}</div>
          <div class="mask-receipt-doc-line">${esc(details)}</div>
        </div>`;
      }
      const rows = [];
      for (const sheet of masking.selected_sheets) {
        totalSheets += 1;
        const columns = masking.states?.[sheet] || {};
        for (const [column, state] of Object.entries(columns)) {
          const kind = String(state?.kind || 'keep');
          if (kind === 'keep') totalKept += 1;
          else totalMasked += 1;
          const kindHtml = kind === 'keep'
            ? '<span class="mask-kind keep">保留原文</span>'
            : `<span class="mask-kind">${esc(kindLabel(kind))}</span>`;
          rows.push(`<tr><td>${esc(sheet)}</td><td>${esc(column)}</td><td>${kindHtml}</td></tr>`);
        }
      }
      return `<div class="mask-receipt-file">
        <div class="mask-receipt-file-name">${esc(item.name || item.path || '附件')}</div>
        <table class="mask-receipt-table">
          <thead><tr><th>工作表</th><th>字段</th><th>脱敏方式</th></tr></thead>
          <tbody>${rows.join('')}</tbody>
        </table>
      </div>`;
    })
    .join('');
  const summaryParts = [];
  if (totalSheets) summaryParts.push(`${totalSheets} 个工作表`);
  if (totalDocs) summaryParts.push(`${totalDocs} 个文档`);
  summaryParts.push(`${totalMasked} 个字段脱敏`);
  if (totalKept) summaryParts.push(`${totalKept} 个字段保留原文`);
  if (totalSeals) summaryParts.push(`${totalSeals} 个文档清除印章`);
  const summary = summaryParts.join(' · ');
  const showKeptWarning = totalKept > 0 || (totalDocs > 0 && totalMasked === 0);
  return `<details class="mask-receipt">
    <summary>
      <span class="mask-receipt-arrow" aria-hidden="true"></span>
      <span class="mask-receipt-title">${icon('shield')} 本轮脱敏策略</span>
      <span class="mask-receipt-counts">${esc(summary)}</span>
    </summary>
    <div class="mask-receipt-body">
      ${sections}
      ${showKeptWarning ? '<div class="mask-receipt-warning">保留原文字段已进入模型上下文，请确认不含敏感信息。</div>' : ''}
    </div>
  </details>`;
}

function renderMessage(message, index) {
  const role = message.role === 'user' ? 'user' : 'assistant';
  if (role === 'user') {
    const files = Array.isArray(message.files) && message.files.length
      ? `<div class="msg-meta">${message.files.map((item) => `<span class="chip">${esc(item.name || item.path || '')}</span>`).join('')}</div>`
      : '';
    const receipt = maskingReceiptHtml(message.files);
    return `<div class="msg msg-user">
      <div class="msg-user-bubble">
        <div class="msg-content">${esc(message.content || '')}</div>
        ${files}
        ${receipt}
      </div>
    </div>`;
  }
  const analysis = message.analysis;
  let analysisHtml = '';
  if (analysis && typeof analysis === 'object') {
    const preview = analysis.result_preview ? tableHtml(analysis.result_preview, '本地还原结果') : '';
    const errors = Array.isArray(analysis.errors) && analysis.errors.length
      ? `<div class="alert">${analysis.errors.map((item) => esc(item)).join('<br>')}</div>`
      : '';
    const narrative = !message.content && analysis.narratives && typeof analysis.narratives === 'object'
      ? Object.entries(analysis.narratives).map(([sheet, text]) => `<div class="msg-content markdown">${markdownHtml(text)}</div>`).join('')
      : '';
    analysisHtml = `${narrative}${preview}${errors}`;
  }
  const masked = message.masked && message.masked.download_url
    ? `<div class="msg-meta"><a class="chip ok" href="${esc(message.masked.download_url)}">下载脱敏副本：${esc(message.masked.output_name || '')}</a></div>`
    : '';
  const exported = exportedFilesFromMessage(message);
  const exportsHtml = exported.length
    ? `<div class="msg-meta">${exported
        .map((name) => {
          const query = new URLSearchParams({ path: name, download: '1' }).toString();
          return `<a class="chip ok" href="/api/workspace/file?${query}">下载生成文件：${esc(name)}</a>`;
        })
        .join('')}</div>`
    : '';
  const kindChip = message.kind === 'analysis'
    ? `<span class="chip seal">已脱敏分析</span>`
    : `<span class="chip">问答</span>`;
  const activityHtml = renderActivityTrace(message.trace);
  return `<div class="msg msg-assistant">
    <span class="msg-avatar" aria-hidden="true">M</span>
    <div class="msg-body">
      ${activityHtml}
      <div class="msg-content markdown">${markdownHtml(message.content || '')}</div>
      ${analysisHtml}
      ${masked}
      ${exportsHtml}
      <div class="msg-footer">
        ${kindChip}
        <button class="msg-copy" type="button" data-action="copy-message" data-index="${index}" title="复制回答" aria-label="复制回答">${icon('copy')}</button>
        ${messageUsageHtml(message)}
        <span class="msg-time">${esc(fmtMessageTime(message.created_at))}</span>
      </div>
    </div>
  </div>`;
}

async function newSession() {
  saveChatDraft();
  closeMobileSidebar();
  S.currentSessionId = null;
  S.session = { id: null, title: '新会话', messages: [] };
  S.sessionStats = null;
  S.sessionStatsSessionId = '';
  S.chat.usagePopover = null;
  delete S.drafts.__new__;
  delete S.sessionErrors.__new__;
  S.chat.draft = '';
  S.chat.attachments = [];
  S.chat.error = '';
  S.chat.popup = null;
  renderSidebarSessions();
  if (S.view !== 'chat') location.hash = '#/chat';
  else renderChat();
  setTimeout(() => focusChatInput(), 40);
}

async function selectSession(id) {
  saveChatDraft();
  closeMobileSidebar();
  const item = (S.sessions || []).find((entry) => entry.id === id);
  const targetWorkspace = String(item?.workspace_dir || '').trim();
  const currentWorkspace = activeWorkspaceRoot();
  let switchedWorkspace = false;
  if (
    targetWorkspace
    && currentWorkspace
    && !workspacePathsMatch(targetWorkspace, currentWorkspace)
  ) {
    try {
      await switchWorkspaceRoot(targetWorkspace, {
        resetChat: false,
        clearDrafts: false,
      });
      switchedWorkspace = true;
    } catch (err) {
      toast(err.message, 'error');
      return;
    }
  }
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(id)}`);
    S.session = data.session;
    S.currentSessionId = data.session.id;
    S.sessionStats = null;
    S.sessionStatsSessionId = data.session.id;
    S.chat.usagePopover = null;
    restoreChatDraft(id);
    S.view = 'chat';
    if (location.hash !== '#/chat') location.hash = '#/chat';
    renderSidebarSessions();
    renderChat();
    loadSessionStats(data.session.id);
  } catch (err) {
    toast(err.message, 'error');
    if (switchedWorkspace) {
      S.currentSessionId = null;
      S.session = { id: null, title: '新会话', messages: [] };
      S.sessionStats = null;
      S.sessionStatsSessionId = '';
      S.chat.popup = null;
      S.chat.attachments = [];
      S.chat.usagePopover = null;
      if (S.view === 'chat') renderChat();
      else renderSidebarSessions();
    }
  }
}

async function renameSession(id) {
  const item = (S.sessions || []).find((entry) => entry.id === id);
  if (!item) return;
  openModal({
    title: '重命名会话',
    bodyHtml: `<label class="field"><span>会话名称</span><input id="session-rename-input" type="text" maxlength="60" value="${esc(item.title || '')}" autocomplete="off"></label>`,
    actions: [
      { label: '取消' },
      {
        label: '保存',
        className: 'btn-primary',
        onClick: async () => {
          const input = $('#session-rename-input');
          const value = String(input?.value || '').trim();
          if (!value) {
            input?.focus();
            throw new Error('请输入会话名称。');
          }
          const data = await api('/api/sessions/rename', {
            method: 'POST',
            json: { id, title: value },
          });
          S.sessions = data.sessions || [];
          if (S.currentSessionId === id) {
            if (S.session) S.session = { ...S.session, title: data.session?.title || value };
            const titleNode = $('#topbar-title');
            if (titleNode) titleNode.textContent = data.session?.title || value;
            document.title = `${data.session?.title || value} · MGI Audit`;
          }
          renderSidebarSessions();
          toast('会话已重命名。');
        },
      },
    ],
  });
  setTimeout(() => {
    const input = $('#session-rename-input');
    input?.focus();
    input?.select();
  }, 0);
}

async function pinSession(id) {
  const current = (S.sessions || []).find((item) => item.id === id);
  const pinned = !(current && current.pinned);
  try {
    const data = await api('/api/sessions/pin', {
      method: 'POST',
      json: { id, pinned },
    });
    S.sessions = data.sessions || [];
    renderSidebarSessions();
    toast(pinned ? '会话已置顶。' : '已取消置顶。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

function archivedSessions() {
  return (S.sessions || [])
    .filter((item) => !!item.archived_at)
    .sort((a, b) => String(b.archived_at || b.updated_at || '').localeCompare(String(a.archived_at || a.updated_at || '')));
}

function archivedHtml() {
  const archived = archivedSessions();
  const limit = Math.max(5, Number(S.archivedLimit) || 5);
  const visible = archived.slice(0, limit);
  const rows = visible
    .map((item) => `<div class="archived-row">
      <span class="archived-row-icon" aria-hidden="true">${icon('chat')}</span>
      <div class="archived-row-copy">
        <strong>${esc(item.title || '新会话')}</strong>
        <span>${esc(fmtArchivedTime(item.archived_at || item.updated_at || item.created_at))}</span>
      </div>
      <div class="archived-row-actions">
        <button class="btn btn-small" type="button" data-action="restore-archived-session" data-id="${esc(item.id)}">恢复</button>
        <button class="btn btn-small btn-danger" type="button" data-action="delete-archived-session" data-id="${esc(item.id)}">永久删除</button>
      </div>
    </div>`)
    .join('');
  const more = archived.length > visible.length
    ? `<div class="archived-more"><button class="btn btn-small" type="button" data-action="archived-show-more">显示更多</button></div>`
    : '';
  return `<section class="archived-page">
    <div class="archived-page-head">
      <div>
        <h2>已归档</h2>
        <p>查看、恢复或永久删除已归档任务</p>
      </div>
      ${archived.length ? '<button class="btn btn-danger archived-clear" type="button" data-action="delete-all-archived">全部删除</button>' : ''}
    </div>
    ${archived.length
      ? `<div class="archived-list-card">${rows}${more}</div>`
      : '<div class="archived-list-card archived-empty">暂无已归档会话</div>'}
  </section>`;
}

async function restoreArchivedSession(id) {
  try {
    const data = await api('/api/sessions/archive', {
      method: 'POST',
      json: { id, archived: false },
    });
    S.sessions = data.sessions || [];
    renderSidebarSessions();
    if (S.settingsOpen && S.settingsTab === 'archived') renderSettings();
    toast('会话已恢复。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function deleteArchivedSession(id) {
  const item = archivedSessions().find((entry) => entry.id === id);
  const ok = await confirmModal(
    '永久删除会话',
    `将永久删除「${item?.title || '已归档会话'}」，会话、沙盒和本地还原映射将一并清理，且不可恢复。`,
    '永久删除',
    true,
  );
  if (!ok) return;
  try {
    const data = await api('/api/sessions/delete', { method: 'POST', json: { id } });
    S.sessions = data.sessions || [];
    delete S.drafts[id];
    delete S.sessionErrors[id];
    renderSidebarSessions();
    if (S.settingsOpen && S.settingsTab === 'archived') renderSettings();
    toast('已永久删除会话。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function deleteAllArchivedSessions() {
  const archived = archivedSessions();
  if (!archived.length) return;
  const ok = await confirmModal(
    '永久删除全部已归档会话',
    `将永久删除 ${archived.length} 个已归档会话，无法恢复。`,
    '全部删除',
    true,
  );
  if (!ok) return;
  try {
    for (const item of archived) {
      const data = await api('/api/sessions/delete', { method: 'POST', json: { id: item.id } });
      S.sessions = data.sessions || S.sessions;
      delete S.drafts[item.id];
      delete S.sessionErrors[item.id];
    }
    S.archivedLimit = 5;
    renderSidebarSessions();
    if (S.settingsOpen && S.settingsTab === 'archived') renderSettings();
    toast('已删除全部归档会话。');
  } catch (err) {
    renderSidebarSessions();
    if (S.settingsOpen && S.settingsTab === 'archived') renderSettings();
    toast(err.message, 'error');
  }
}

async function archiveSession(id) {
  const current = S.sessions.find((item) => item.id === id);
  const archived = !(current && current.archived_at);
  try {
    const data = await api('/api/sessions/archive', {
      method: 'POST',
      json: { id, archived },
    });
    S.sessions = data.sessions || [];
    if (S.currentSessionId === id && archived) {
      saveChatDraft();
      S.currentSessionId = null;
      S.session = null;
      restoreChatDraft('__new__');
    }
    renderSidebarSessions();
    if (S.view === 'chat') renderChat();
    toast(archived ? '会话已归档，可在设置「已归档」中恢复。' : '会话已恢复。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function deleteSession(id) {
  const ok = await confirmModal('删除会话', '会话、沙盒和本地还原映射将一并清理，且不可恢复。', '删除', true);
  if (!ok) return;
  const run = S.activeRuns[id];
  if (run) {
    run.cancelled = true;
    clearInterval(run.timer);
    try {
      await api('/api/job/control', { method: 'POST', json: { job_id: run.jobId, action: 'cancel' } });
    } catch {
      /* best effort: delete still removes the session */
    }
    delete S.activeRuns[id];
  }
  try {
    const data = await api('/api/sessions/delete', { method: 'POST', json: { id } });
    S.sessions = data.sessions || [];
    if (S.currentSessionId === id) {
      S.currentSessionId = null;
      S.session = null;
      delete S.drafts[id];
      delete S.sessionErrors[id];
      restoreChatDraft('__new__');
    }
    renderSidebarSessions();
    if (S.view === 'chat') renderChat();
    toast('会话已删除。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function chatPickWorkspace() {
  await openWorkspacePicker({
    title: '选择附件',
    extensions: ['.xlsx', '.xls', '.csv', '.txt', '.md', '.docx', '.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'],
    onPick: async (path) => {
      const name = path.split('/').pop() || path;
      try {
        await attachWorkspaceChatPath(path, name);
      } catch (err) {
        toast(err.message, 'error');
      }
    },
  });
}

function removeComposerMention(name) {
  const raw = String(name || '');
  const input = $('#chat-input');
  const draft = String(input?.value ?? S.chat.draft ?? '');
  if (!raw) return;
  const escaped = raw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(`([ \\t]?)@${escaped}(?=\\s|$|[，,。.；;：:！!？?])([ \\t]?)`, 'g');
  const next = draft.replace(pattern, (match, before, _after, offset, source) => {
    const nextChar = source[offset + match.length] || '';
    return before && /[，,。.；;：:！!？?]/.test(nextChar) ? '' : before;
  });
  S.chat.draft = next;
  if (input) {
    input.value = next;
    resizeChatInput(input);
  }
}

function removeAttachment(path) {
  const item = S.chat.attachments.find((entry) => entry.path === path);
  S.chat.attachments = S.chat.attachments.filter((entry) => entry.path !== path);
  if (item) removeComposerMention(item.name);
  renderChat();
  focusChatInput();
}

async function ensureChatSession() {
  if (S.currentSessionId) return S.currentSessionId;
  const data = await api('/api/sessions/new', { method: 'POST', json: {} });
  S.session = data.session || { id: null, title: '新会话', messages: [] };
  S.sessions = data.sessions || S.sessions;
  S.currentSessionId = data.session?.id || null;
  S.sessionStats = null;
  S.sessionStatsSessionId = S.currentSessionId || '';
  S.chat.usagePopover = null;
  delete S.drafts.__new__;
  delete S.sessionErrors.__new__;
  return S.currentSessionId;
}

async function handleSlashText(text) {
  const match = String(text || '').match(/^\/([A-Za-z][A-Za-z0-9_-]*)(?:\s+([\s\S]*))?$/);
  if (!match) return { send: true, question: text };
  const name = match[1].toLowerCase();
  const arg = String(match[2] || '').trim();
  if (name === 'analyze' || name === 'ask') {
    if (!arg) {
      toast('请在 /analyze 后面输入问题。', 'error');
      return { send: false };
    }
    return { send: true, question: arg };
  }
  if (name === 'skill') {
    if (!arg) {
      toast('用法：/skill <技能> <问题>', 'error');
      return { send: false };
    }
    return { send: true, question: text };
  }
  const command = composerBaseCommands().find((item) => item.name === name);
  if (!command) {
    toast(`未知命令：/${name}，输入 /help 查看可用命令。`, 'error');
    return { send: false };
  }
  await runSlashAction(command.action, name, arg);
  return { send: false };
}

function startRunPolling(run) {
  const tick = async () => {
    if (S.activeRuns[run.sessionId] !== run) return;
    try {
      const status = await api(`/api/job/status?job_id=${encodeURIComponent(run.jobId)}`);
      if (S.activeRuns[run.sessionId] !== run) return;
      const job = status?.job || status;
      if (job && job.stage) {
        run.stage = job.stage;
        updateRunStageDom(run);
      }
      if (job && Array.isArray(job.trace)) {
        const traceKey = JSON.stringify(job.trace);
        if (traceKey !== run.traceKey) {
          run.trace = job.trace;
          run.traceKey = traceKey;
          updatePendingAssistantTraceDom(run);
        }
      }
    } catch {
      /* polling is best effort */
    }
    if (S.activeRuns[run.sessionId] === run) pollApprovals();
  };
  run.timer = setInterval(tick, 700);
  tick();
}

function clearRun(run) {
  if (run?.timer) clearInterval(run.timer);
  if (run && S.activeRuns[run.sessionId] === run) delete S.activeRuns[run.sessionId];
}

async function stopCurrentChat() {
  const run = currentChatRun();
  if (!run) return;
  run.cancelled = true;
  try {
    await api('/api/job/control', { method: 'POST', json: { job_id: run.jobId, action: 'cancel' } });
    toast('已请求停止当前会话。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function finishRunSuccess(run, result) {
  clearRun(run);
  delete S.sessionErrors[run.sessionId];
  const stillCurrent = S.currentSessionId === run.sessionId;
  if (stillCurrent && result.session) {
    S.session = result.session;
    S.currentSessionId = result.session.id;
  }
  await loadSessions();
  await loadRuns();
  if (stillCurrent) {
    S.sessionStats = null;
    S.sessionStatsSessionId = run.sessionId;
    if (S.view === 'chat') renderChat({ anchorLastAnswer: true });
    else renderSidebarSessions();
    loadSessionStats(run.sessionId);
    if (window.innerWidth > 860) focusChatInput();
  } else {
    renderSidebarSessions();
    const title = result.session?.title || '会话';
    toast(`“${title}”已完成，可在侧边栏查看。`);
  }
}

async function finishRunError(run, err) {
  clearRun(run);
  if (run.cancelled || err?.status === 409) {
    if (S.currentSessionId === run.sessionId) {
      if (!S.chat.draft) {
        S.chat.draft = run.question;
        S.chat.attachments = (run.attachments || []).slice();
      }
      S.drafts[run.sessionId] = { draft: S.chat.draft, attachments: (S.chat.attachments || []).slice() };
      renderChat();
    }
    renderSidebarSessions();
    toast('已停止生成。');
    return;
  }
  const message = err?.message || 'Agent 执行失败。';
  S.sessionErrors[run.sessionId] = message;
  const saved = S.drafts[run.sessionId] || {};
  if (!saved.draft) {
    S.drafts[run.sessionId] = { draft: run.question, attachments: (run.attachments || []).slice() };
  }
  const stillCurrent = S.currentSessionId === run.sessionId;
  if (stillCurrent) {
    if (!S.chat.draft) {
      S.chat.draft = run.question;
      S.chat.attachments = (run.attachments || []).slice();
    }
    S.chat.error = message;
    toast(message, 'error');
    if (S.view === 'chat') renderChat();
    if (window.innerWidth > 860) focusChatInput();
  } else {
    toast(`会话执行失败：${message}`, 'error');
  }
  renderSidebarSessions();
}

async function sendChat(explicitQuestion = null) {
  const input = $('#chat-input');
  const rawQuestion = String(explicitQuestion ?? input?.value ?? S.chat.draft ?? '').trim();
  if (!rawQuestion) {
    toast('请输入问题或分析需求。', 'error');
    return;
  }
  const slash = await handleSlashText(rawQuestion);
  if (!slash.send) {
    S.chat.draft = '';
    if (input) input.value = '';
    closeComposerPopup();
    return;
  }
  const question = String(slash.question || '').trim();
  if (!question) {
    toast('请输入问题或分析需求。', 'error');
    return;
  }
  if (S.currentSessionId && S.activeRuns[S.currentSessionId]) {
    toast('当前会话正在运行；请停止后再发送，或切换到其他会话。', 'error');
    return;
  }
  const attachments = (S.chat.attachments || []).slice();
  const missingMasking = attachments.find((item) => isMaskableChatFile(item.name) && !item.masking);
  if (missingMasking) {
    toast(`附件「${missingMasking.name}」尚未确认脱敏范围，请点击附件名称完成设置。`, 'error');
    return;
  }
  const masking = {};
  for (const item of attachments) {
    if (!item.masking) continue;
    masking[item.path] = isDocumentChatFile(item.name)
      ? item.masking
      : {
        selected_sheets: item.masking.selected_sheets,
        states: item.masking.states,
      };
  }
  const maskFirst = !!$('#chat-mask-first')?.checked;
  const effort = selectedChatEffort();
  const approvalMode = selectedChatApproval();
  S.chat.maskFirst = maskFirst;
  S.chat.effort = effort;
  try {
    await ensureChatSession();
  } catch (err) {
    S.chat.error = err.message || '创建会话失败。';
    toast(S.chat.error, 'error');
    renderChat();
    return;
  }
  if (!S.currentSessionId) {
    toast('创建会话失败。', 'error');
    return;
  }
  const sessionId = S.currentSessionId;
  const run = {
    sessionId,
    jobId: newJobId(),
    question,
    stage: '',
    trace: [],
    traceKey: '[]',
    startedAt: Date.now(),
    cancelled: false,
    timer: null,
    attachments: attachments.slice(),
  };
  S.activeRuns[sessionId] = run;
  delete S.sessionErrors[sessionId];
  S.chat.draft = '';
  S.chat.attachments = [];
  S.chat.error = '';
  S.chat.popup = null;
  saveChatDraft();
  renderSidebarSessions();
  renderChat();
  focusChatInput();
  startRunPolling(run);
  try {
    const result = await api('/api/agent/run', {
      method: 'POST',
      headers: { 'X-Job-Id': run.jobId },
      json: {
        question,
        paths: attachments.map((item) => item.path),
        masking,
        session_id: sessionId,
        mask_first: maskFirst,
        reasoning_effort: effort,
        approval_mode: approvalMode,
        tools_enabled: S.settings?.preferences?.tools_enabled !== false,
        thinking_enabled: S.settings?.preferences?.thinking_enabled !== false,
      },
    });
    await finishRunSuccess(run, result);
  } catch (err) {
    await finishRunError(run, err);
  }
}

/* ------------------------------------------------------------------ */
/* Mask (spreadsheet)                                                  */
/* ------------------------------------------------------------------ */

function kindLabel(kind) {
  const options = S.boot?.kind_options || [];
  const found = options.find((item) => item.value === kind);
  return found ? found.label : kind;
}

function renderMask() {
  const inspected = S.mask.inspected;
  const result = S.mask.result;
  const tabs = `<div class="segmented" role="tablist" aria-label="脱敏类型">
    <a class="${S.view === 'mask' ? 'active' : ''}" href="#/mask">${icon('table')}表格</a>
    <a class="${S.view === 'doc' ? 'active' : ''}" href="#/doc">${icon('doc')}文档</a>
  </div>`;
  const head = `${tabs}`;
  let body = '';
  if (!inspected) {
    body = `<div class="upload-zone" id="mask-dropzone">
      <div class="upload-icon">${icon('table')}</div>
      <strong>把工作簿拖到这里，或点击选择</strong>
      <p>支持 .xlsx / .xls；解析在本机完成，样例不会离开当前工作区。</p>
      <div class="row">
        <label class="btn btn-primary">${icon('upload')}选择工作簿<input type="file" accept=".xlsx,.xls" data-file-role="mask-inspect" hidden></label>
        <button class="btn" type="button" data-action="mask-pick-workspace">${icon('folder')}从工作区选择</button>
      </div>
    </div>`;
  } else if (!result) {
    const sheets = (inspected.sheets || []).map((sheet) => {
      const sheetName = sheet.sheet;
      const selected = S.mask.selectedSheets[sheetName] !== false;
      const columns = (sheet.columns || []).map((col) => {
        const state = S.mask.states?.[sheetName]?.[col.name] || { kind: col.kind || 'keep' };
        const allowed = Array.isArray(col.allowed) && col.allowed.length
          ? col.allowed
          : (S.boot?.kind_options || []).map((item) => item.value);
        const options = allowed
          .map((kind) => `<option value="${esc(kind)}" ${kind === state.kind ? 'selected' : ''}>${esc(kindLabel(kind))}</option>`)
          .join('');
        const preview = col.masked_samples?.[state.kind] ?? col.sample ?? '';
        return `<tr>
          <td><strong>${esc(col.name)}</strong></td>
          <td class="sample-cell">${esc(col.sample || '')}</td>
          <td class="sample-cell masked-sample-cell" data-mask-preview="${esc(sheetName)}" data-mask-preview-col="${esc(col.name)}">${esc(preview)}</td>
          <td class="mono muted">${esc(col.family || col.dtype || '')}</td>
          <td class="mono muted">${Number(col.non_null || 0)} / ${Number(col.unique || 0)}</td>
          <td><select data-mask-sheet="${esc(sheetName)}" data-mask-col="${esc(col.name)}">${options}</select></td>
        </tr>`;
      }).join('');
      return `<div class="sheet-block">
        <div class="sheet-head">
          <h3>${esc(sheetName)} <span class="muted">· ${Number(sheet.rows || 0)} 行 × ${Number(sheet.cols || 0)} 列</span></h3>
          <label class="check-row"><input type="checkbox" data-mask-sheet-toggle="${esc(sheetName)}" ${selected ? 'checked' : ''}> 包含本表</label>
        </div>
        <div style="overflow-x:auto">
          <table class="policy-table">
            <thead><tr><th>列名</th><th>原始数据</th><th>脱敏数据</th><th>类型</th><th>非空 / 唯一</th><th>脱敏策略</th></tr></thead>
            <tbody>${columns || '<tr><td colspan="6" class="muted">没有可处理的列</td></tr>'}</tbody>
          </table>
        </div>
      </div>`;
    }).join('');
    const columnCount = (inspected.sheets || []).reduce((n, sheet) => n + (sheet.columns || []).length, 0);
    body = `<div class="workbench">
      <div class="panel">
        <div class="panel-head">
          <div>
            <h2>${esc(inspected.filename)}</h2>
            <p>共 ${(inspected.sheets || []).length} 个工作表 · ${columnCount} 列。策略会随脱敏记录一起保存。</p>
          </div>
          <button class="link-btn" type="button" data-action="mask-reset">${icon('x')} 换一份文件</button>
        </div>
        ${S.mask.error ? `<div class="alert error">${esc(S.mask.error)}</div>` : ''}
        ${sheets || '<div class="empty">没有可处理的工作表</div>'}
      </div>
      <aside class="workbench-side">
        <div class="summary-card">
          <h3>生成设置</h3>
          <p>副本写入工作区，原始值由 vault 保存。</p>
          <label class="field"><span>输出文件名</span>
            <input type="text" data-model="mask.outputName" value="${esc(S.mask.outputName || inspected.output_name || '')}">
          </label>
          <ul class="summary-list">
            <li><span>工作表</span><strong>${(inspected.sheets || []).length}</strong></li>
            <li><span>列数</span><strong>${columnCount}</strong></li>
            <li><span>还原能力</span><strong>加密 Vault</strong></li>
          </ul>
          <button class="btn btn-primary btn-block" type="button" data-action="mask-submit">${icon('shield')}生成脱敏副本</button>
          <p class="hint">同值映射为同一 Token；数值缩放/仿射与日期平移可通过本记录还原。</p>
        </div>
      </aside>
    </div>`;
  } else {
    const previews = Object.entries(result.previews || {}).map(([sheet, preview]) => tableHtml(preview, `工作表 ${sheet}`)).join('');
    const stats = result.summary || {};
    const maskedCols = Object.entries(stats).reduce((total, [key, value]) => total + (key === 'keep' ? 0 : Number(value || 0)), 0);
    const maskedRows = Object.values(result.sheet_rows || {}).reduce((total, value) => total + Number(value || 0), 0);
    body = `<div class="panel">
      <div class="panel-head">
        <div class="success-head">
          <span class="success-icon">${icon('check')}</span>
          <div>
            <h2>${esc(result.saved_name || result.output_name || '')}</h2>
            <p>脱敏副本已写入工作区 · 记录 <span class="mono">${esc(result.run_id || '')}</span></p>
          </div>
        </div>
        <div class="row">
          <a class="btn btn-primary" href="${esc(result.download_url)}">${icon('download')}下载脱敏副本</a>
          <button class="btn" type="button" data-action="mask-reset">继续脱敏</button>
        </div>
      </div>
      <div class="stats-grid">
        <div class="stat-cell"><strong>${esc(maskedRows)}</strong><span>处理行数</span></div>
        <div class="stat-cell"><strong>${esc(maskedCols)}</strong><span>脱敏列</span></div>
        <div class="stat-cell"><strong>${esc((result.kept_columns || []).length)}</strong><span>保留列</span></div>
        <div class="stat-cell"><strong>${esc(result.restore_available ? '可还原' : '不可还原')}</strong><span>还原状态</span></div>
      </div>
      ${previews}
      ${result.policy_rows && result.policy_rows.length ? `<details class="trace"><summary>查看脱敏策略明细</summary><pre class="json-block">${esc(JSON.stringify(result.policy_rows, null, 2))}</pre></details>` : ''}
    </div>`;
  }
  $('#view').innerHTML = head + body;
  enhanceCardSelects($('#view'));
  wireMaskDropzone();
}

function wireMaskDropzone() {
  const zone = $('#mask-dropzone');
  if (!zone) return;
  zone.addEventListener('dragover', (event) => {
    event.preventDefault();
    zone.classList.add('dragover');
  });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
  zone.addEventListener('drop', async (event) => {
    event.preventDefault();
    zone.classList.remove('dragover');
    const file = event.dataTransfer?.files?.[0];
    if (file) await handleMaskFile(file);
  });
}

async function maskChoose() {
  const file = await pickLocalFile('.xlsx,.xls');
  if (file) await handleMaskFile(file);
}

async function maskPickWorkspace() {
  await openWorkspacePicker({
    title: '选择工作簿',
    extensions: ['.xlsx', '.xls'],
    onPick: async (path) => {
      try {
        const file = await fetchWorkspaceFile(path);
        await handleMaskFile(file);
      } catch (err) {
        toast(err.message, 'error');
      }
    },
  });
}

async function handleMaskFile(file) {
  if (!file) return;
  S.mask.error = '';
  try {
    const inspected = await runWithJob('正在读取工作簿（解析工作表与列信息）…', (jobId) =>
      apiBinary('/api/inspect', file, file.name, { 'X-Job-Id': jobId }),
    );
    S.mask.inspected = inspected;
    S.mask.states = clone(inspected.states || {});
    S.mask.selectedSheets = {};
    (inspected.sheets || []).forEach((sheet) => {
      S.mask.selectedSheets[sheet.sheet] = true;
    });
    S.mask.outputName = inspected.output_name || '';
    S.mask.result = null;
    S.view = 'mask';
    if (location.hash !== '#/mask') location.hash = '#/mask';
    else renderMask();
  } catch (err) {
    S.mask.error = err.message;
    toast(err.message, 'error');
    renderMask();
  }
}

function resetMask() {
  S.mask = {
    inspected: null,
    states: {},
    selectedSheets: {},
    outputName: '',
    result: null,
    error: '',
  };
  renderMask();
}

async function submitMask() {
  const inspected = S.mask.inspected;
  if (!inspected) return;
  const selected = Object.entries(S.mask.selectedSheets)
    .filter(([, value]) => value)
    .map(([name]) => name);
  if (!selected.length) {
    S.mask.error = '请至少选择一个工作表。';
    renderMask();
    return;
  }
  const states = {};
  for (const sheet of selected) {
    states[sheet] = {};
    for (const col of inspected.sheets.find((item) => item.sheet === sheet)?.columns || []) {
      const current = S.mask.states?.[sheet]?.[col.name] || { kind: col.kind || 'keep', note: '' };
      states[sheet][col.name] = { kind: current.kind, type: 'generic', note: current.note || '' };
    }
  }
  const outputName = $('#view input[data-model="mask.outputName"]')?.value.trim() || inspected.output_name;
  S.mask.outputName = outputName;
  S.mask.error = '';
  try {
    const result = await runWithJob('正在应用脱敏策略并生成副本…', (jobId) =>
      api('/api/mask', {
        method: 'POST',
        headers: { 'X-Job-Id': jobId },
        json: {
          file_id: inspected.file_id,
          selected_sheets: selected,
          states,
          output_name: outputName,
        },
      }),
    );
    S.mask.result = result;
    await loadRuns();
    renderMask();
    toast(`已生成脱敏副本：${result.saved_name || result.output_name}`);
  } catch (err) {
    S.mask.error = err.message;
    toast(err.message, 'error');
    renderMask();
  }
}

/* ------------------------------------------------------------------ */
/* Document masking                                                    */
/* ------------------------------------------------------------------ */

function docProcessingHtml(processing) {
  const mode = processing?.mode === 'mask' ? 'mask' : 'inspect';
  const eyebrow = translateUiText(mode === 'mask' ? '正在生成脱敏副本' : '已添加文档');
  const hint = translateUiText(
    mode === 'mask'
      ? '正在应用脱敏策略并写入加密 vault，请稍候…'
      : '文档已添加，正在后台解析（扫描版 PDF 会自动 OCR），请稍候…',
  );
  const stage = processing?.stage || translateUiText('正在处理…');
  return `<div class="upload-zone doc-processing-card" aria-busy="true">
    <div class="upload-icon doc-processing-icon">${icon(mode === 'mask' ? 'shield' : 'doc')}</div>
    <span class="doc-processing-eyebrow">${esc(eyebrow)}</span>
    <strong>${esc(processing?.filename || '')}</strong>
    <p class="doc-processing-stage" data-doc-processing-stage role="status" aria-live="polite">${esc(stage)}</p>
    <div class="doc-progress-bar" role="progressbar" aria-label="${esc(translateUiText('处理进度'))}"><span></span></div>
    <p class="hint">${esc(hint)}</p>
  </div>`;
}

function updateDocProcessingStage(mode, stage) {
  const processing = S.doc.processing;
  if (!processing || processing.mode !== mode || !stage) return;
  processing.stage = String(stage);
  const node = document.querySelector('[data-doc-processing-stage]');
  if (node) node.textContent = processing.stage;
}

function renderDoc() {
  const inspected = S.doc.inspected;
  const result = S.doc.result;
  const info = inspected?.info || {};
  const tabs = `<div class="segmented" role="tablist" aria-label="脱敏类型">
    <a class="${S.view === 'mask' ? 'active' : ''}" href="#/mask">${icon('table')}表格</a>
    <a class="${S.view === 'doc' ? 'active' : ''}" href="#/doc">${icon('doc')}文档</a>
  </div>`;
  const head = `${tabs}`;
  let body = '';
  if (S.doc.processing) {
    body = docProcessingHtml(S.doc.processing);
  } else if (!inspected) {
    body = `<div class="upload-zone" id="doc-dropzone">
      <div class="upload-icon">${icon('doc')}</div>
      <strong>把 Word / PDF 拖到这里，或点击选择</strong>
      <p>支持 .docx / .pdf；扫描页按服务器 OCR 能力识别，PDF 可清除红色印章。</p>
      <div class="row">
        <label class="btn btn-primary">${icon('upload')}选择文档<input type="file" accept=".docx,.pdf" data-file-role="doc-inspect" hidden></label>
        <button class="btn" type="button" data-action="doc-pick-workspace">${icon('folder')}从工作区选择</button>
      </div>
    </div>${S.doc.error ? `<div class="alert error" style="margin-top:12px">${esc(S.doc.error)}</div>` : ''}`;
  } else if (!result) {
    const fields = S.doc.fields
      .map((field, index) => `<div class="field-row">
        <input type="checkbox" data-doc-field-check="${index}" ${field.checked !== false ? 'checked' : ''} aria-label="启用字段">
        <input class="field-value" type="text" data-doc-field-value="${index}" value="${esc(field.value)}" aria-label="字段原文">
        <select data-doc-field-kind="${index}">
          <option value="token" ${field.kind !== 'mask' ? 'selected' : ''}>Token 可还原</option>
          <option value="mask" ${field.kind === 'mask' ? 'selected' : ''}>▇ 打码不可还原</option>
        </select>
        <button class="btn btn-small btn-danger field-remove" type="button" data-action="doc-remove-field" data-index="${index}">移除</button>
      </div>`)
      .join('');
    const seals = inspected.file_kind === 'pdf'
      ? `<label class="check-row" style="margin-top:12px"><input type="checkbox" data-model="doc.redactSeals" ${S.doc.redactSeals ? 'checked' : ''}>
          <span><strong>清除红色印章 / 签章</strong><br><small>检测到 ${Number(info.seal_count || 0)} 处候选印章${Array.isArray(info.seal_pages) && info.seal_pages.length ? `（第 ${info.seal_pages.join('、')} 页）` : ''}；此操作不可逆。</small></span>
        </label>`
      : '';
    const previewText = info.text || '';
    body = `<div class="workbench">
      <div class="panel">
        <div class="panel-head">
          <div>
            <h2>${esc(inspected.filename)}</h2>
            <p>${inspected.file_kind === 'word' ? 'Word 文档' : 'PDF 文档'} · 自动识别候选字段 ${(info.candidates || []).length} 个${info.ocr_used ? ' · 已使用 OCR' : ''}</p>
          </div>
          <button class="link-btn" type="button" data-action="doc-reset">${icon('x')} 换一份文档</button>
        </div>
        ${info.ocr_error ? `<div class="alert">${esc(info.ocr_error)}</div>` : ''}
        ${S.doc.added ? `<div class="alert info doc-added-banner">${esc(translateUiText(`已添加文档：${S.doc.added}。自动识别 ${(info.candidates || []).length} 个候选字段，默认未勾选；请勾选或手动添加要脱敏的字段。`))}</div>` : ''}
        <div class="panel-head" style="margin-bottom:10px">
          <div><h3 style="font-size:13px">处理字段</h3><p>自动识别的候选字段默认未勾选；勾选或手动添加的字段才会脱敏，Token 可在本地按 vault 还原。</p></div>
        </div>
        <div class="field-list" id="doc-fields">${fields || '<div class="empty" style="border:0">未自动识别到字段，可在右侧手动添加。</div>'}</div>
        <div class="row" style="margin-top:12px">
          <input type="text" data-model="doc.customValue" placeholder="手动添加字段原文" value="${esc(S.doc.customValue || '')}" style="max-width:240px">
          <select data-model="doc.customKind" style="max-width:150px">
            <option value="token" ${S.doc.customKind !== 'mask' ? 'selected' : ''}>Token 可还原</option>
            <option value="mask" ${S.doc.customKind === 'mask' ? 'selected' : ''}>▇ 打码</option>
          </select>
          <button class="btn btn-small" type="button" data-action="doc-add-field">${icon('plus')}添加</button>
        </div>
        ${previewText ? `<details class="trace" style="margin-top:16px"><summary>查看文档文本预览（${previewText.length} 字）</summary><div class="doc-preview">${esc(previewText)}</div></details>` : ''}
      </div>
      <aside class="workbench-side">
        <div class="summary-card">
          <h3>生成设置</h3>
          <p>${esc(inspected.filename)}</p>
          <label class="field"><span>输出文件名</span>
            <input type="text" data-model="doc.outputName" value="${esc(S.doc.outputName || inspected.output_name || '')}">
          </label>
          <ul class="summary-list">
            <li><span>字段</span><strong>${S.doc.fields.filter((f) => f.checked !== false).length}</strong></li>
            <li><span>文档类型</span><strong>${inspected.file_kind === 'word' ? 'Word' : 'PDF'}</strong></li>
            <li><span>Vault</span><strong>加密保存</strong></li>
          </ul>
          ${seals}
          ${S.doc.error ? `<div class="alert error">${esc(S.doc.error)}</div>` : ''}
          <button class="btn btn-primary btn-block" type="button" data-action="doc-submit" style="margin-top:10px">${icon('shield')}生成脱敏文档</button>
        </div>
      </aside>
    </div>`;
  } else {
    body = `<div class="panel">
      <div class="panel-head">
        <div class="success-head">
          <span class="success-icon">${icon('check')}</span>
          <div>
            <h2>${esc(result.saved_name || result.output_name || '')}</h2>
            <p>脱敏文档已写入工作区 · 记录 <span class="mono">${esc(result.run_id || '')}</span></p>
          </div>
        </div>
        <div class="row">
          <a class="btn btn-primary" href="${esc(result.download_url)}">${icon('download')}下载脱敏文档</a>
          <button class="btn" type="button" data-action="doc-reset">继续处理</button>
        </div>
      </div>
      <div class="stats-grid">
        <div class="stat-cell"><strong>${Number(result.total_replacements || 0)}</strong><span>字段替换</span></div>
        <div class="stat-cell"><strong>${Number(result.token_count || 0)}</strong><span>Token</span></div>
        <div class="stat-cell"><strong>${Number(result.seals_removed || 0)}</strong><span>清除印章</span></div>
        <div class="stat-cell"><strong>${result.restore_available ? '可还原' : '不可还原'}</strong><span>还原状态</span></div>
      </div>
    </div>`;
  }
  $('#view').innerHTML = head + body;
  enhanceCardSelects($('#view'));
  wireDocDropzone();
}

function wireDocDropzone() {
  const zone = $('#doc-dropzone');
  if (!zone) return;
  zone.addEventListener('dragover', (event) => {
    event.preventDefault();
    zone.classList.add('dragover');
  });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
  zone.addEventListener('drop', async (event) => {
    event.preventDefault();
    zone.classList.remove('dragover');
    const file = event.dataTransfer?.files?.[0];
    if (file) await handleDocFile(file);
  });
}

async function docChoose() {
  const file = await pickLocalFile('.docx,.pdf');
  if (file) await handleDocFile(file);
}

async function docPickWorkspace() {
  await openWorkspacePicker({
    title: '选择文档',
    extensions: ['.docx', '.pdf'],
    onPick: async (path) => {
      try {
        const file = await fetchWorkspaceFile(path);
        await handleDocFile(file);
      } catch (err) {
        toast(err.message, 'error');
      }
    },
  });
}

async function handleDocFile(file) {
  if (!file) return;
  const filename = file.name || '文档';
  const inspectLabel = '正在读取文档（扫描版 PDF 会自动 OCR）…';
  S.doc.error = '';
  S.doc.result = null;
  S.doc.inspected = null;
  S.doc.fields = [];
  S.doc.added = '';
  S.doc.processing = { mode: 'inspect', filename, stage: inspectLabel };
  S.view = 'doc';
  if (location.hash !== '#/doc') location.hash = '#/doc';
  else renderDoc();
  toast(`已添加文档：${filename}`);
  try {
    const inspected = await runWithJob(
      inspectLabel,
      (jobId) => apiBinary('/api/doc/inspect', file, filename, { 'X-Job-Id': jobId }),
      { onStage: (stage) => updateDocProcessingStage('inspect', stage) },
    );
    const candidates = inspected.info?.candidates || [];
    S.doc.inspected = inspected;
    S.doc.fields = candidates
      .filter((item) => String(item.value || '').trim())
      .map((item) => ({
        value: String(item.value || ''),
        kind: item.kind === 'mask' ? 'mask' : 'token',
        checked: false,
        count: Number(item.count || 0),
      }));
    S.doc.redactSeals = false;
    S.doc.outputName = inspected.output_name || '';
    S.doc.customValue = '';
    S.doc.customKind = 'token';
    S.doc.result = null;
    S.doc.added = filename;
    S.doc.processing = null;
    if (location.hash !== '#/doc') location.hash = '#/doc';
    else renderDoc();
    toast(
      candidates.length
        ? `已读取文档：${filename}（自动识别 ${candidates.length} 个候选字段，默认未勾选）`
        : `已读取文档：${filename}`,
    );
  } catch (err) {
    S.doc.processing = null;
    S.doc.error = err.message;
    toast(err.message, 'error');
    renderDoc();
  }
}

function resetDoc() {
  S.doc = {
    inspected: null,
    fields: [],
    redactSeals: false,
    outputName: '',
    customValue: '',
    customKind: 'token',
    result: null,
    processing: null,
    added: '',
    error: '',
  };
  renderDoc();
}

function addDocField() {
  const value = String(S.doc.customValue || '').trim();
  if (!value) {
    toast('请输入要脱敏的字段原文。', 'error');
    return;
  }
  if (S.doc.fields.some((field) => field.value === value)) {
    toast('该字段已在列表中。', 'error');
    return;
  }
  S.doc.fields.push({
    value,
    kind: S.doc.customKind === 'mask' ? 'mask' : 'token',
    checked: true,
    count: 0,
  });
  S.doc.customValue = '';
  renderDoc();
}

async function submitDoc() {
  const inspected = S.doc.inspected;
  if (!inspected) return;
  const fields = S.doc.fields
    .filter((field) => field.checked !== false && String(field.value || '').trim())
    .map((field) => ({
      value: String(field.value),
      kind: field.kind === 'mask' ? 'mask' : 'token',
    }));
  if (!fields.length && !S.doc.redactSeals) {
    S.doc.error = '请至少勾选或添加一个要脱敏的字段，或选择清除 PDF 印章。';
    renderDoc();
    return;
  }
  const outputName = $('#view input[data-model="doc.outputName"]')?.value.trim() || inspected.output_name;
  const maskLabel = '正在生成脱敏文档并写入 vault…';
  S.doc.outputName = outputName;
  S.doc.error = '';
  S.doc.processing = { mode: 'mask', filename: inspected.filename || '', stage: maskLabel };
  renderDoc();
  try {
    const result = await runWithJob(
      maskLabel,
      (jobId) =>
        api('/api/doc/mask', {
          method: 'POST',
          headers: { 'X-Job-Id': jobId },
          json: {
            file_id: inspected.file_id,
            fields,
            output_name: outputName,
            redact_seals: !!S.doc.redactSeals,
          },
        }),
      { onStage: (stage) => updateDocProcessingStage('mask', stage) },
    );
    S.doc.processing = null;
    S.doc.result = result;
    await loadRuns();
    renderDoc();
    toast(`已生成脱敏文档：${result.saved_name || result.output_name}`);
  } catch (err) {
    S.doc.processing = null;
    S.doc.error = err.message;
    toast(err.message, 'error');
    renderDoc();
  }
}

/* ------------------------------------------------------------------ */
/* Restore                                                             */
/* ------------------------------------------------------------------ */

function renderRestore() {
  const runs = S.runs || [];
  const runRows = runs.length
    ? runs
        .map(
          (run) => `<div class="run-row">
        <div>
          <div class="run-name">${esc(run.source_filename || '未命名文件')}</div>
          <div class="run-meta">${esc(fmtTime(run.created_at))} · ${esc(run.file_type || 'excel')} · ${esc(run.id)}</div>
        </div>
        <span class="kind-tag">${esc(run.masked_filename || '')}</span>
        <div class="row">
          <a class="btn btn-small" href="${esc(run.download_url)}">${icon('download')}下载副本</a>
          <button class="btn btn-small btn-primary" type="button" data-action="restore-run" data-id="${esc(run.id)}">${icon('restore')}一键还原</button>
        </div>
      </div>`,
        )
        .join('')
    : `<div class="empty"><strong>还没有脱敏记录</strong>先完成一次表格或文档脱敏，再回到这里还原。</div>`;

  const result = S.restore.result;
  const resultHtml = result
    ? `<div class="panel" style="margin-top:16px">
        <div class="panel-head">
          <div class="success-head">
            <span class="success-icon">${icon('check')}</span>
            <div>
              <h2>${esc(result.output_name || '')}</h2>
              <p>来源：${esc(result.source_filename || '')} · 还原 ${Number(result.total_restored_cells ?? result.replaced_tokens ?? 0)} 处${result.unresolved_tokens ? ` · 未解析 ${Number(result.unresolved_tokens)}` : ''}</p>
            </div>
          </div>
          <a class="btn btn-primary" href="${esc(result.download_url)}">${icon('download')}下载还原文件</a>
        </div>
        ${previewHtml(result.preview, '还原结果预览')}
      </div>`
    : '';

  const processedResult = S.restore.processedResult;
  const processedResultHtml = processedResult
    ? `<div class="panel" style="margin-top:14px">
        <div class="panel-head">
          <div class="success-head">
            <span class="success-icon">${icon('check')}</span>
            <div><h2>${esc(processedResult.output_name || '')}</h2><p>${processedResult.masked_filename ? `按所选脱敏文件「${esc(processedResult.masked_filename)}」还原 · ` : ''}替换 ${Number(processedResult.replaced_tokens || 0)} 个 Token · 修改 ${Number(processedResult.changed_cells || 0)} 个单元格</p></div>
          </div>
          <a class="btn btn-primary" href="${esc(processedResult.download_url)}">${icon('download')}下载还原文件</a>
        </div>
        ${previewHtml(processedResult.preview, '还原结果预览')}
      </div>`
    : '';

  const docResult = S.restore.docResult;
  const docHtml = `<div class="restore-card">
    <h2>还原文档</h2>
    <p>分别选择修改后的文档和它对应的脱敏文件，系统按所选脱敏文件的本地记录还原。</p>
    <div class="form-grid">
      <div class="field"><span>修改后的文件</span>
        <div class="row">
          <label class="btn btn-small">选择文件<input type="file" accept=".docx,.pdf" data-file-role="doc-c" hidden></label>
          <span class="hint">${esc(S.restore.docCName || '尚未选择')}</span>
        </div>
      </div>
      <div class="field"><span>对应的脱敏文件</span>
        <div class="row">
          <label class="btn btn-small">选择文件<input type="file" accept=".docx,.pdf" data-file-role="doc-b" hidden></label>
          <span class="hint">${esc(S.restore.docBName || '尚未选择')}</span>
        </div>
      </div>
    </div>
    <label class="field" style="margin-top:12px"><span>输出文件名（可选）</span>
      <input type="text" data-model="restore.docOutput" value="${esc(S.restore.docOutput || '')}" placeholder="留空则自动命名（默认：原文件名_restored，如 合同_restored.docx）">
    </label>
    ${S.restore.docError ? `<div class="alert error">${esc(S.restore.docError)}</div>` : ''}
    <div class="row" style="margin-top:12px">
      <button class="btn btn-primary" type="button" data-action="doc-apply-restore" ${S.restore.docBFile && S.restore.docCFile ? '' : 'disabled'}>还原文档中的脱敏字段</button>
    </div>
    ${docResult ? `<div class="alert ok">${docResult.masked_filename ? `已按所选脱敏文件「${esc(docResult.masked_filename)}」还原：` : '已还原：'}${esc(docResult.output_name || '')} · 替换 ${Number(docResult.replaced_tokens || 0)} 处<a class="btn btn-small" href="${esc(docResult.download_url)}" style="margin-left:10px">下载</a></div>` : ''}
  </div>`;

  $('#view').innerHTML = `
    <div class="view-head" style="justify-content: flex-end; margin-bottom: 14px">
      <div class="head-actions">
        <button class="btn" type="button" data-action="refresh-runs">${icon('refresh')}刷新记录</button>
      </div>
    </div>
    ${S.restore.error ? `<div class="alert error">${esc(S.restore.error)}</div>` : ''}
    ${resultHtml}
    <div class="two-col" style="margin-top:16px">
      <div class="restore-card">
        <h2>还原表格</h2>
        <p>分别选择修改后的工作簿和它对应的脱敏文件，系统按所选脱敏文件的本地记录还原。</p>
        <div class="form-grid">
          <div class="field"><span>修改后的 .xlsx 文件</span>
            <div class="row">
              <label class="btn btn-small">选择文件<input type="file" accept=".xlsx" data-file-role="restore-processed" hidden></label>
              <span class="hint">${esc(S.restore.processedFile?.name || '尚未选择')}</span>
            </div>
          </div>
          <div class="field"><span>对应的脱敏文件</span>
            <div class="row">
              <label class="btn btn-small">选择文件<input type="file" accept=".xlsx" data-file-role="restore-masked" hidden></label>
              <span class="hint">${esc(S.restore.processedMaskedName || '尚未选择')}</span>
            </div>
          </div>
        </div>
        <label class="field" style="margin-top:12px"><span>输出文件名（可选）</span>
          <input type="text" data-model="restore.processedOutput" value="${esc(S.restore.processedOutput || '')}" placeholder="留空则自动命名（默认：原文件名_restored，如 数据_restored.xlsx）">
        </label>
        <div class="row" style="margin-top:12px">
          <button class="btn btn-primary" type="button" data-action="restore-processed-apply" ${S.restore.processedFile && S.restore.processedMaskedFile ? '' : 'disabled'}>还原表格中的脱敏字段</button>
          ${S.restore.processedFile || S.restore.processedMaskedFile ? '<button class="link-btn" type="button" data-action="restore-processed-reset">清除</button>' : ''}
        </div>
      </div>
      ${docHtml}
    </div>
    <div class="panel" style="margin-top:16px">
      <div class="panel-head">
        <div><h2>历史脱敏记录</h2></div>
      </div>
      <div class="run-list" tabindex="0" aria-label="历史脱敏记录">${runRows}</div>
    </div>
    ${processedResultHtml}
  `;
}

async function restoreRun(runId) {
  S.restore.error = '';
  try {
    const result = await runWithJob('正在还原数据…', (jobId) =>
      api('/api/restore/run', {
        method: 'POST',
        headers: { 'X-Job-Id': jobId },
        json: { run_id: runId },
      }),
    );
    S.restore.result = result;
    await loadRuns();
    toast(`已还原：${result.output_name}`);
  } catch (err) {
    S.restore.error = err.message;
    toast(err.message, 'error');
  }
  S.view = 'restore';
  if (location.hash !== '#/restore') location.hash = '#/restore';
  else renderRestore();
}

function handleProcessedFile(file) {
  if (!file) return;
  S.restore.processedFile = file;
  S.restore.processedOutput = '';
  S.restore.processedResult = null;
  S.restore.error = '';
  renderRestore();
}

async function applyProcessedRestore() {
  const processedFile = S.restore.processedFile;
  const maskedFile = S.restore.processedMaskedFile;
  if (!processedFile) {
    toast('请选择修改后的 .xlsx 文件。', 'error');
    return;
  }
  if (!maskedFile) {
    toast('请选择对应的脱敏文件。', 'error');
    return;
  }
  const outputName = $('#view input[data-model="restore.processedOutput"]')?.value.trim() || '';
  S.restore.processedOutput = outputName;
  S.restore.error = '';
  try {
    const resolved = await apiBinary(
      '/api/restore/processed/resolve-masked',
      maskedFile,
      maskedFile.name,
    );
    if (!resolved || !resolved.run_id) {
      throw new ApiError('所选脱敏文件未匹配到本机脱敏记录。');
    }
    const inspected = await apiBinary(
      '/api/restore/processed/inspect',
      processedFile,
      processedFile.name,
    );
    if (Number(inspected?.tokens_found || 0) <= 0) {
      throw new ApiError('所选修改后的文件未发现脱敏 Token；请确认选中的是脱敏后修改得到的文件。');
    }
    const matched = (inspected.runs || []).find((run) => run.id === resolved.run_id);
    if (matched && Number(matched.token_hits || 0) <= 0) {
      throw new ApiError('所选脱敏文件对应的脱敏记录与修改后的文件中的 Token 不匹配，请确认脱敏文件是该文件所基于的副本。');
    }
    const result = await api('/api/restore/processed/apply', {
      method: 'POST',
      json: {
        file_id: inspected.file_id,
        run_id: resolved.run_id,
        output_name: outputName,
      },
    });
    S.restore.processedResult = {
      ...result,
      masked_filename: resolved.masked_filename || maskedFile.name,
    };
    await loadRuns();
    renderRestore();
    toast(`已还原：${result.output_name}`);
  } catch (err) {
    S.restore.error = err.message;
    toast(err.message, 'error');
    renderRestore();
  }
}

async function resolveDocMaskedRun() {
  const file = S.restore.docBFile;
  if (!file) throw new ApiError('请选择对应的脱敏文件。');
  const result = await apiBinary('/api/doc/resolve-masked', file, file.name);
  if (!result || !result.run_id) {
    throw new ApiError('所选脱敏文件未匹配到本机脱敏记录。');
  }
  S.restore.docRun = result;
  S.restore.docBName = file.name;
  return result;
}

async function applyDocRestore() {
  const file = S.restore.docCFile;
  if (!file) {
    toast('请选择修改后的文档。', 'error');
    return;
  }
  if (!S.restore.docBFile) {
    toast('请选择对应的脱敏文件。', 'error');
    return;
  }
  const outputName = $('#view input[data-model="restore.docOutput"]')?.value.trim() || '';
  S.restore.docOutput = outputName;
  S.restore.docError = '';
  try {
    const run = S.restore.docRun || await resolveDocMaskedRun();
    const query = new URLSearchParams({ run_id: run.run_id });
    if (outputName) query.set('output_name', outputName);
    const result = await apiBinary(
      `/api/doc/restore/apply?${query.toString()}`,
      file,
      file.name,
    );
    S.restore.docResult = result;
    await loadRuns();
    renderRestore();
    toast(`已还原：${result.output_name}`);
  } catch (err) {
    S.restore.docError = err.message;
    toast(err.message, 'error');
    renderRestore();
  }
}

/* ------------------------------------------------------------------ */
/* Files                                                               */
/* ------------------------------------------------------------------ */

function renderFiles() {
  const items = S.files.items || [];
  const selected = S.files.selected instanceof Set ? S.files.selected : new Set();
  const selectedCount = selected.size;
  const allSelected = items.length > 0 && items.every((item) => selected.has(item.path));
  const someSelected = selectedCount > 0 && !allSelected;
  const rows = items.length
    ? items
        .map(
          (item) => `<tr>
        <td class="check-col"><input type="checkbox" data-file-select data-path="${esc(item.path)}" ${selected.has(item.path) ? 'checked' : ''} aria-label="选择 ${esc(item.name)}"></td>
        <td><div class="file-name">${esc(item.name)}</div>${item.path && item.path !== item.name ? `<div class="file-sub">${esc(item.path)}</div>` : ''}</td>
        <td><span class="kind-tag">${esc(item.kind_label || item.kind || '')}</span></td>
        <td class="hide-sm mono">${fmtSize(item.size)}</td>
        <td class="hide-sm mono">${esc(fmtTime(item.modified_at))}</td>
        <td class="actions">
          <button class="btn btn-small" type="button" data-action="file-preview" data-path="${esc(item.path)}">预览</button>
          <a class="btn btn-small" href="${esc(item.download_url)}">下载</a>
          <button class="btn btn-small" type="button" data-action="file-rename" data-path="${esc(item.path)}" data-name="${esc(item.name)}">重命名</button>
          <button class="btn btn-small btn-danger" type="button" data-action="file-delete" data-path="${esc(item.path)}">删除</button>
        </td>
      </tr>`,
        )
        .join('')
    : `<tr><td colspan="6"><div class="empty"><strong>工作区是空的</strong>上传文件或在脱敏 / 分析流程中生成结果。</div></td></tr>`;

  $('#view').innerHTML = `
    <div class="view-head">
      <div>
        <p class="lede">工作区目录：<span class="mono">${esc(S.settings?.workspace?.root || '')}</span>。隐藏目录与系统文件不会显示。</p>
      </div>
      <div class="head-actions">
        <label class="btn btn-primary">上传文件<input type="file" data-file-role="files-upload" hidden></label>
        <button class="btn" type="button" data-action="files-refresh">刷新</button>
      </div>
    </div>
    ${S.files.error ? `<div class="alert error">${esc(S.files.error)}</div>` : ''}
    <div class="panel">
      <div class="toolbar">
        <input type="text" id="files-search" placeholder="按文件名或路径筛选…" value="${esc(S.files.query || '')}">
        <button class="btn btn-small" type="button" data-action="files-search">搜索</button>
        <span class="hint">共 ${items.length} 个文件</span>
      </div>
      ${selectedCount ? `<div class="file-bulk-bar">
        <span>已选择 <strong>${selectedCount}</strong> 个文件</span>
        <button class="btn btn-small" type="button" data-action="files-clear-selection">取消选择</button>
        <button class="btn btn-small btn-danger" type="button" data-action="files-delete-selected">${icon('trash')}删除所选</button>
      </div>` : ''}
      <div style="overflow-x:auto">
        <table class="file-table">
          <thead><tr>
            <th class="check-col"><input type="checkbox" id="files-select-all" data-files-select-all ${allSelected ? 'checked' : ''} ${items.length ? '' : 'disabled'} aria-label="选择全部文件"></th>
            <th>文件</th><th>类型</th><th class="hide-sm">大小</th><th class="hide-sm">修改时间</th><th></th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  `;
  const selectAll = $('#files-select-all');
  if (selectAll) selectAll.indeterminate = someSelected;
}

async function filesUpload() {
  const file = await pickLocalFile();
  if (!file) return;
  try {
    const uploaded = await uploadWorkspaceFile(file);
    toast(`已上传：${uploaded.name}`);
    await loadFiles();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function previewFile(path) {
  try {
    const preview = await api(`/api/workspace/file/preview?path=${encodeURIComponent(path)}`);
    let body = '';
    if (preview.kind === 'xlsx' && Array.isArray(preview.sheets)) {
      body = preview.sheets
        .map((sheet) => tableHtml(sheet, `工作表 ${sheet.sheet || ''}`))
        .join('') || '<div class="empty">没有可预览的工作表</div>';
    } else if (preview.text) {
      body = `<div class="doc-preview">${esc(preview.text)}</div>`;
    } else {
      body = `<p class="muted">${esc(preview.note || '该文件暂不支持页面内预览，请下载查看。')}</p>`;
    }
    openModal({
      title: preview.name || path,
      bodyHtml: `${body}<p class="hint">大小：${fmtSize(preview.size)}</p>`,
      actions: [{ label: '关闭' }],
    });
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function renameFile(path, currentName) {
  openModal({
    title: '重命名文件',
    bodyHtml: `<label class="field"><span>新文件名</span><input id="rename-input" type="text" value="${esc(currentName)}"></label>`,
    actions: [
      { label: '取消' },
      {
        label: '重命名',
        className: 'btn-primary',
        onClick: async () => {
          const value = $('#rename-input')?.value.trim();
          if (!value) throw new ApiError('请输入新文件名。');
          await api('/api/workspace/rename', { method: 'POST', json: { path, new_name: value } });
          S.files.selected?.delete(path);
          invalidateMentionFiles();
          await loadFiles();
          toast('已重命名。');
        },
      },
    ],
  });
}

 async function deleteFile(path) {
  const ok = await confirmModal('删除文件', '文件会从工作区移除，无法在页面中撤销。', '删除', true);
  if (!ok) return;
  try {
    await api('/api/workspace/delete', { method: 'POST', json: { path } });
    S.files.selected?.delete(path);
    invalidateMentionFiles();
    await loadFiles();
    toast('文件已删除。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function deleteSelectedFiles() {
  const paths = Array.from(S.files.selected || []);
  if (!paths.length) return;
  const ok = await confirmModal(
    '删除所选文件',
    `将删除 ${paths.length} 个文件，移除后无法在页面中撤销。`,
    '删除',
    true,
  );
  if (!ok) return;
  const results = await Promise.allSettled(
    paths.map((path) => api('/api/workspace/delete', { method: 'POST', json: { path } })),
  );
  let deleted = 0;
  let failed = 0;
  results.forEach((result, index) => {
    if (result.status === 'fulfilled') {
      deleted += 1;
      S.files.selected?.delete(paths[index]);
    } else {
      failed += 1;
    }
  });
  if (deleted) invalidateMentionFiles();
  await loadFiles();
  if (!failed) toast(`已删除 ${deleted} 个文件。`);
  else if (deleted) toast(`已删除 ${deleted} 个文件，${failed} 个删除失败。`, 'error');
  else toast('所选文件删除失败。', 'error');
}

/* ------------------------------------------------------------------ */
/* Policy                                                              */
/* ------------------------------------------------------------------ */

async function loadPolicy() {
  if (S.policy.loading) return;
  S.policy.loading = true;
  try {
    const data = await api('/api/policy');
    S.policy.data = data;
    S.policy.yaml = data.yaml || '';
    S.policy.error = '';
  } catch (err) {
    S.policy.error = err.message;
  } finally {
    S.policy.loading = false;
  }
  renderPolicy();
}

function policyHtml() {
  const data = S.policy.data;
  if (!data) {
    return `
      <div class="view-head"><div><p class="lede">配置默认脱敏策略，供新上传的工作簿使用。</p></div></div>
      ${S.policy.error ? `<div class="alert error">${esc(S.policy.error)}</div>` : '<div class="panel">正在读取策略…</div>'}
    `;
  }
  const policy = data.policy || {};
  const defaults = policy.dtype_defaults || {};
  const labels = data.dtype_labels || { datetime: '日期', numeric: '数值', text: '文本' };
  const allowed = data.dtype_allowed || {};
  const kindOptions = data.kind_options || [];
  const rows = Object.entries(labels)
    .map(([dtype, label]) => {
      const values = allowed[dtype] || kindOptions.map((item) => item.value);
      const current = defaults[dtype] || 'keep';
      const options = values
        .map((kind) => `<option value="${esc(kind)}" ${kind === current ? 'selected' : ''}>${esc(kindLabel(kind))}</option>`)
        .join('');
      return `<label class="field"><span>${esc(label)}</span><select data-policy-dtype="${esc(dtype)}">${options}</select></label>`;
    })
    .join('');
  return `
    <div class="view-head">
      <div>
        <p class="lede">按数据类型设置默认策略，或直接导入完整 YAML。保存位置：<span class="mono">${esc(data.saved_path || '')}</span></p>
      </div>
      <div class="head-actions">
        <a class="btn" href="/api/policy/export">导出 YAML</a>
        <button class="btn" type="button" data-action="policy-reset">恢复默认</button>
      </div>
    </div>
    ${S.policy.error ? `<div class="alert error">${esc(S.policy.error)}</div>` : ''}
    <div class="panel">
      <div class="panel-head"><div><h2>按数据类型默认</h2><p>新工作簿读取时会优先使用列名 / 工作表规则，其次使用这里的默认值；修改后立即生效。</p></div></div>
      <div class="form-grid">${rows}</div>
    </div>
    <div class="panel">
      <div class="panel-head"><div><h2>策略 YAML</h2><p>可编辑后直接导入；格式不合法时不会部分生效。</p></div></div>
      <textarea id="policy-yaml" rows="14">${esc(S.policy.yaml || '')}</textarea>
      <div class="row" style="margin-top:12px">
        <button class="btn btn-primary" type="button" data-action="policy-import">导入 YAML</button>
      </div>
    </div>
  `;
}

function renderPolicy() {
  if (S.settingsOpen && S.settingsTab === 'policy') {
    renderSettings();
    return;
  }
  if (S.view !== 'policy') return;
  const view = $('#view');
  if (view) view.innerHTML = policyHtml();
}

async function savePolicy({ auto = false } = {}) {
  if (!S.policy.data) return;
  const policy = clone(S.policy.data.policy || {});
  const scope = S.settingsOpen ? ($('#settings-overlay') || document) : ($('#view') || document);
  $$('select[data-policy-dtype]', scope).forEach((select) => {
    policy.dtype_defaults = policy.dtype_defaults || {};
    policy.dtype_defaults[select.dataset.policyDtype] = select.value;
  });
  try {
    const data = await api('/api/policy', { method: 'PUT', json: { policy } });
    S.policy.data = data;
    S.policy.yaml = data.yaml || '';
    S.policy.error = '';
    if (!auto) renderPolicy();
    toast('默认策略已保存。');
  } catch (err) {
    S.policy.error = err.message;
    toast(err.message, 'error');
    renderPolicy();
  }
}

async function importPolicy() {
  const yamlText = $('#policy-yaml')?.value || '';
  S.policy.yaml = yamlText;
  try {
    const data = await api('/api/policy/import', {
      method: 'POST',
      body: yamlText,
      headers: { 'Content-Type': 'application/x-yaml' },
    });
    S.policy.data = data;
    S.policy.yaml = data.yaml || yamlText;
    S.policy.error = '';
    renderPolicy();
    toast('策略 YAML 已导入。');
  } catch (err) {
    S.policy.error = err.message;
    toast(err.message, 'error');
    renderPolicy();
  }
}

async function resetPolicy() {
  const ok = await confirmModal('恢复默认策略', '当前的默认策略与列/表规则会被重置。', '恢复默认', true);
  if (!ok) return;
  try {
    const data = await api('/api/policy/reset', { method: 'POST', json: {} });
    S.policy.data = data;
    S.policy.yaml = data.yaml || '';
    S.policy.error = '';
    renderPolicy();
    toast('已恢复默认策略。');
  } catch (err) {
    S.policy.error = err.message;
    toast(err.message, 'error');
    renderPolicy();
  }
}

/* ------------------------------------------------------------------ */
/* Audit                                                               */
/* ------------------------------------------------------------------ */

async function loadAudit() {
  if (S.audit.loading) return;
  S.audit.loading = true;
  try {
    const data = await api('/api/audit?limit=300');
    S.audit.events = data.events || [];
    S.audit.loaded = true;
    S.audit.error = '';
  } catch (err) {
    S.audit.error = err.message;
    S.audit.loaded = true;
  } finally {
    S.audit.loading = false;
  }
  renderAudit();
}

function auditHtml() {
  if (!S.audit.loaded) {
    return `
      <div class="view-head"><div><p class="lede">仅展示脱敏、还原与受控导出的元数据，不包含原始单元格内容。</p></div></div>
      ${S.audit.error ? `<div class="alert error">${esc(S.audit.error)}</div>` : '<div class="panel">正在读取审计日志…</div>'}
    `;
  }
  const events = S.audit.events || [];
  const rows = events.length
    ? events
        .map((event) => {
          const time = event.timestamp || event.created_at || event.time || '';
          const file = event.source_filename || event.input_filename || event.output_name || event.file || '';
          const details = Object.entries(event)
            .filter(([key]) => !['event', 'timestamp', 'created_at', 'time', 'source', 'user', 'source_filename', 'input_filename', 'output_name', 'file'].includes(key))
            .map(([key, value]) => `${key}=${fmtValue(value)}`)
            .join(' · ');
          return `<tr>
            <td class="mono hide-sm">${esc(fmtTime(time))}</td>
            <td><span class="kind-tag">${esc(event.event || '')}</span></td>
            <td>${esc(file)}</td>
            <td class="mono" style="font-size:11.5px">${esc(details)}</td>
          </tr>`;
        })
        .join('')
    : `<tr><td colspan="4"><div class="empty"><strong>暂无审计事件</strong>脱敏、还原和沙盒导出会记录在这里，只保存元数据。</div></td></tr>`;
  return `
    <div class="view-head">
      <div>
        <p class="lede">仅展示脱敏、还原与受控导出的元数据，不包含原始单元格内容。</p>
      </div>
      <div class="head-actions">
        <a class="btn" href="/api/audit/download">下载 JSONL</a>
        <button class="btn" type="button" data-action="audit-refresh">刷新</button>
      </div>
    </div>
    ${S.audit.error ? `<div class="alert error">${esc(S.audit.error)}</div>` : ''}
    <div class="panel" style="overflow-x:auto">
      <table class="file-table">
        <thead><tr><th class="hide-sm">时间</th><th>事件</th><th>文件</th><th>元数据</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
}

function renderAudit() {
  if (S.settingsOpen && S.settingsTab === 'audit') {
    renderSettings();
    return;
  }
  if (S.view !== 'audit') return;
  const view = $('#view');
  if (view) view.innerHTML = auditHtml();
}

/* ------------------------------------------------------------------ */
/* Settings                                                            */
/* ------------------------------------------------------------------ */

function optionList(values, current, labels = {}) {
  return (values || [])
    .map((value) => `<option value="${esc(value)}" ${String(value) === String(current) ? 'selected' : ''}>${esc(labels[value] || value)}</option>`)
    .join('');
}

function llmProviderName(llm) {
  const base = String(llm?.base_url || '').toLowerCase();
  if (base.includes('opencode.ai')) return 'OpenCode Go';
  if (base.includes('deepseek')) return 'DeepSeek';
  try {
    return new URL(llm?.base_url || '').hostname || '自定义模型服务';
  } catch {
    return '自定义模型服务';
  }
}

function openSettingsConfigModal() {
  const snapshot = clone(S.settings || {});
  if (snapshot.llm) {
    delete snapshot.llm.api_key;
    snapshot.llm.has_api_key = !!S.settings?.llm?.has_api_key;
  }
  openModal({
    title: '配置文件',
    bodyHtml: `<p class="hint">当前生效配置（敏感字段已隐藏）。</p><pre class="settings-config-json">${esc(JSON.stringify(snapshot, null, 2))}</pre>`,
    actions: [{ label: '关闭' }],
  });
}

function openSettingsOverlay(tab = '') {
  const requested = String(tab || '');
  if (requested && SETTINGS_TAB_IDS.has(requested)) S.settingsTab = requested;
  if (!SETTINGS_TAB_IDS.has(S.settingsTab)) S.settingsTab = 'general';
  S.settingsOpen = true;
  const overlay = $('#settings-overlay');
  if (!overlay) return;
  overlay.hidden = false;
  $('#app-shell')?.setAttribute('inert', '');
  $$('.nav-link[data-route]').forEach((link) => link.classList.remove('active'));
  $('#settings-nav-link')?.classList.add('active');
  renderSettings();
  overlay.querySelector('.settings-shell')?.focus({ preventScroll: true });
}

function closeSettingsOverlay({ keepHash = false } = {}) {
  if (!S.settingsOpen) return;
  flushAgentAutoSave();
  S.settingsOpen = false;
  const overlay = $('#settings-overlay');
  if (overlay) {
    overlay.hidden = true;
    overlay.innerHTML = '';
  }
  $('#app-shell')?.removeAttribute('inert');
  closeCardSelectMenu();
  $('#settings-nav-link')?.classList.remove('active');
  const navRoute = S.view === 'doc' ? 'mask' : S.view;
  $$('.nav-link[data-route]').forEach((link) => {
    link.classList.toggle('active', link.dataset.route === navRoute);
  });
  if (!keepHash && location.hash === '#/settings') {
    const fallback = S.view && S.view !== 'settings' ? S.view : 'chat';
    history.replaceState(null, '', `#/${fallback === 'doc' ? 'mask' : fallback}`);
  }
}

function renderSettings() {
  if (!S.settingsOpen) return;
  const overlay = $('#settings-overlay');
  if (!overlay) return;
  const settings = S.settings || {};
  const llm = S.llmForm || {
    base_url: settings.llm?.base_url || '',
    model: settings.llm?.model || '',
    api_key: '',
    timeout: settings.llm?.timeout || 120,
    reasoning_effort: settings.llm?.reasoning_effort || 'off',
    context_window: Number(settings.llm?.context_window || 0),
    mode: settings.llm?.mode || 'code',
    mock: !!settings.llm?.mock,
    clear_api_key: false,
    has_api_key: !!settings.llm?.has_api_key,
  };
  const preferences = settings.preferences || {};
  const schema = settings.harness_schema || {};
  const harness = settings.harness_effective?.harness || settings.harness || {};
  const presets = schema.presets || [{ id: 'balanced', label_zh: '标准' }];
  const presetLabels = Object.fromEntries(presets.map((item) => [item.id, item.label_zh || item.id]));
  const options = schema.options || {};
  const languageLabels = { zh: '中文', en: 'English', auto: '自动（跟随界面）' };
  const languages = Object.fromEntries((options.language || ['zh', 'en']).map((value) => [value, languageLabels[value] || value]));
  const styles = { standard: '标准', concise: '简洁', detailed: '详细' };
  const filePolicies = { optional: '可选', preferred: '优先', required: '必需' };
  const efforts = Object.fromEntries(CHAT_EFFORT_OPTIONS);
  const workspace = settings.workspace?.root || settings.workspace_dir || '';

  const tabs = [
    { id: 'general', label: '通用设置', icon: 'sliders' },
    { id: 'models', label: '模型', icon: 'spark' },
    { id: 'plugins', label: '内置插件', icon: 'lock' },
    { id: 'agent', label: 'Agent 预设', icon: 'shield' },
    { id: 'policy', label: '脱敏策略', icon: 'sliders' },
    { id: 'audit', label: '审计日志', icon: 'list' },
    { id: 'archived', label: '已归档', icon: 'archive' },
    { id: 'about', label: '关于 MGI AUDIT', icon: 'list' },
  ];
  const allowedTabs = new Set(tabs.map((item) => item.id));
  const activeTab = allowedTabs.has(S.settingsTab) ? S.settingsTab : 'general';
  S.settingsTab = activeTab;

  const providerName = llmProviderName(llm);
  const connected = !llm.mock && !!llm.has_api_key && !!String(llm.model || '').trim();
  const statusLabel = llm.mock ? '离线 Mock 模式' : connected ? '已连接' : '未配置 API 密钥';
  const theme = themeMode();
  const fontSize = Math.round(Number(settings.ui?.font_size) || 16);
  const fontChoices = Array.from(new Set([12, 13, 14, 15, 16, 18, 20, fontSize])).sort((a, b) => a - b);
  const workStepsMode = preferences.show_tools === false
    ? 'hidden'
    : (preferences.show_thinking === false ? 'tools' : 'standard');
  const collapseMode = localStorage.getItem('mgiaudit_work_steps_collapse') || 'after_answer';
  const approvalOptions = [
    ['readonly', '仅可查看'],
    ['ask', '每次询问'],
    ['auto', '工作区内修改'],
    ['full', '完全权限'],
  ];
  const approvalLabels = Object.fromEntries(approvalOptions);
  const approvalValue = ['readonly', 'ask', 'auto', 'full'].includes(settings.approval_mode)
    ? settings.approval_mode
    : 'auto';

  let content = '';
  if (activeTab === 'general') {
    content = `
      <section class="settings-card">
        <div class="settings-row settings-workspace-row">
          <div class="settings-row-copy">
            <h3>工作区目录</h3>
            <p>${settings.web_mode ? '路径为服务器/容器内目录，请选择已持久化的挂载目录。' : '上传、生成与引用文件都保存在此目录。'}</p>
          </div>
          <div class="settings-control settings-workspace-control">
            <input id="settings-workspace-dir" type="text" value="${esc(workspace)}" spellcheck="false" autocomplete="off" placeholder="/path/to/workspace">
            <button class="btn" type="button" data-action="workspace-browse-open" title="浏览并选择目录">${icon('folder')}浏览</button>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>权限</h3><p>选择新会话的默认权限模式</p></div>
          <div class="settings-control">
            <select id="pref-approval-mode">${optionList(approvalOptions.map(([value]) => value), approvalValue, approvalLabels)}</select>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>语言</h3><p>选择界面与回复的默认语言</p></div>
          <div class="settings-control">
            <select id="pref-language">${optionList(['zh', 'en'], preferences.language || 'zh', { zh: '中文', en: 'English' })}</select>
          </div>
        </div>
        <div class="settings-block">
          <div class="settings-row-copy"><h3>外观</h3><p>选择界面主题</p></div>
          <div class="appearance-grid" role="group" aria-label="外观">
            <button class="appearance-card ${theme === 'light' ? 'active' : ''}" type="button" data-action="set-theme-mode" data-theme-mode="light">${icon('sun')}<span>浅色</span></button>
            <button class="appearance-card ${theme === 'dark' ? 'active' : ''}" type="button" data-action="set-theme-mode" data-theme-mode="dark">${icon('moon')}<span>深色</span></button>
            <button class="appearance-card ${theme === 'system' ? 'active' : ''}" type="button" data-action="set-theme-mode" data-theme-mode="system">${icon('monitor')}<span>跟随系统</span></button>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>字号大小</h3><p>仅影响会话内容的字号</p></div>
          <div class="settings-control">
            <select id="pref-font-size">${fontChoices.map((value) => `<option value="${value}" ${value === fontSize ? 'selected' : ''}>${value}</option>`).join('')}</select>
            <span class="settings-unit">px</span>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>工作步骤展示</h3><p>选择希望看到多少工具调用细节</p></div>
          <div class="settings-control">
            <select id="pref-work-steps-mode">
              <option value="standard" ${workStepsMode === 'standard' ? 'selected' : ''}>标准</option>
              <option value="tools" ${workStepsMode === 'tools' ? 'selected' : ''}>仅工具调用</option>
              <option value="hidden" ${workStepsMode === 'hidden' ? 'selected' : ''}>隐藏</option>
            </select>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>工作步骤收起时机</h3><p>选择何时自动收起工作步骤</p></div>
          <div class="settings-control">
            <select id="pref-work-steps-collapse">
              <option value="after_answer" ${collapseMode !== 'never' ? 'selected' : ''}>回答结束后</option>
              <option value="never" ${collapseMode === 'never' ? 'selected' : ''}>不自动收起</option>
            </select>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>发送快捷键</h3><p>选择发送消息的键盘操作</p></div>
          <div class="settings-control">
            <select id="pref-send-shortcut">
              <option value="enter" ${(preferences.send_shortcut || 'enter') === 'enter' ? 'selected' : ''}>Enter 发送</option>
              <option value="ctrl_enter" ${preferences.send_shortcut === 'ctrl_enter' ? 'selected' : ''}>Ctrl / ⌘ + Enter 发送</option>
            </select>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>输入框最大行数</h3><p>输入框自动增高的最大行数</p></div>
          <div class="settings-control">
            <input id="pref-composer-lines" type="number" min="2" max="16" value="${esc(preferences.composer_max_lines || 8)}">
          </div>
        </div>
      </section>
    `;
  } else if (activeTab === 'models') {
    let modelsHtml = '';
    if (S.modelsLoading) {
      modelsHtml = '<div class="settings-empty">正在获取模型列表…</div>';
    } else if (!S.models.length) {
      modelsHtml = `<div class="settings-empty">${esc(S.modelsMessage || '保存 API 连接后即可加载可用模型列表。')}</div>`;
    } else {
      modelsHtml = `<div class="model-list">${S.models
        .map((model) => {
          const active = model === llm.model;
          return `<button class="model-option ${active ? 'active' : ''}" type="button" data-action="settings-select-model" data-model="${esc(model)}"><span>${esc(model)}</span>${active ? icon('check') : ''}</button>`;
        })
        .join('')}</div>`;
    }
    content = `
      <section class="settings-card provider-card" id="settings-llm">
        <div class="provider-head">
          <div>
            <div class="provider-title"><span>${esc(providerName)}</span><span class="provider-dot ${connected ? 'ok' : ''}" title="${esc(statusLabel)}"></span></div>
            <div class="provider-sub">${esc(statusLabel)}${llm.model ? ` · ${esc(llm.model)}` : ''}</div>
          </div>
          <span class="provider-model-chip">${esc(llm.model || '未选择模型')}</span>
        </div>
        <div class="form-grid" style="margin-top:14px">
          <label class="field span-2"><span>API 密钥</span>
            <input id="llm-key" type="password" value="" placeholder="${llm.has_api_key ? '••••••••••••••••••••••••' : '输入 API 密钥'}" autocomplete="new-password">
          </label>
          <div class="field span-2">
            <p class="provider-key-hint ${llm.has_api_key ? '' : 'muted'}">${llm.has_api_key ? '使用已保存的 API key。' : '尚未保存 API key。'}</p>
          </div>
        </div>
        <details class="provider-advanced">
          <summary>自定义设置</summary>
          <div class="form-grid">
            <label class="field span-2"><span>Base URL</span>
              <input id="llm-base" type="url" value="${esc(llm.base_url || '')}" placeholder="https://opencode.ai/inference/go/openai/v1">
            </label>
            <label class="field"><span>模型</span>
              <input id="llm-model" type="text" value="${esc(llm.model || '')}" list="model-list" placeholder="deepseek-v4.1-flash">
              <datalist id="model-list">${(S.models || []).map((model) => `<option value="${esc(model)}"></option>`).join('')}</datalist>
            </label>
            <label class="field"><span>超时（秒）</span><input id="llm-timeout" type="number" min="3" value="${esc(llm.timeout || 120)}"></label>
            <label class="field"><span>上下文窗口</span><input id="llm-context-window" type="number" min="1024" step="1024" value="${llm.context_window ? esc(llm.context_window) : ''}" placeholder="自动识别"></label>
            <label class="field"><span>思考强度</span><select id="llm-effort">${optionList(CHAT_EFFORT_OPTIONS.map(([value]) => value), llm.reasoning_effort || 'off', efforts)}</select></label>
            <label class="field"><span>分析模式</span><select id="llm-mode">
              <option value="code" ${llm.mode !== 'direct' ? 'selected' : ''}>代码计算（推荐）</option>
              <option value="direct" ${llm.mode === 'direct' ? 'selected' : ''}>直接分析</option>
            </select></label>
            <div class="field span-2">
              <label class="check-row"><input id="llm-mock" type="checkbox" ${llm.mock ? 'checked' : ''}> <span>离线 Mock 模式（不调用外部模型，用于演示与测试）</span></label>
              <label class="check-row"><input id="llm-clear-key" type="checkbox"> <span>清除已保存的 API Key</span></label>
            </div>
          </div>
        </details>
        <div class="settings-card-actions">
          <button class="btn" type="button" data-action="settings-test-llm">测试连接</button>
          <button class="btn btn-primary" type="button" data-action="settings-save-llm">保存</button>
        </div>
        <p id="llm-test-result" class="form-error" style="color:${S.llmTestOk === false ? 'var(--danger)' : S.llmTestOk ? 'var(--accent)' : 'var(--muted)'}">${esc(S.llmTestMessage || '')}</p>
      </section>
      <section class="settings-card" id="settings-models-list">
        <div class="settings-card-head" style="display:flex;align-items:center;justify-content:space-between;gap:12px">
          <div><h2>可用模型</h2><p>从当前 API 连接获取，点击即可切换默认模型。</p></div>
          <button class="btn btn-small" type="button" data-action="settings-models">刷新</button>
        </div>
        ${modelsHtml}
      </section>
    `;
    if (!llm.mock && llm.has_api_key && !S.modelsLoaded && !S.modelsLoading) {
      setTimeout(() => {
        if (S.settingsOpen && S.settingsTab === 'models') loadAvailableModels();
      }, 0);
    }
  } else if (activeTab === 'agent') {
    content = `
      <section class="settings-card">
        <div class="settings-card-head">
          <h2>Agent 行为</h2>
          <p>控制新会话默认的工具调用与思考过程。</p>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>允许工具调用</h3><p>关闭后 Agent 只根据对话上下文回答，不读取附件或工作区。</p></div>
          <div class="settings-control">
            <label class="settings-switch"><input id="pref-tools-enabled" type="checkbox" ${preferences.tools_enabled !== false ? 'checked' : ''}><span></span></label>
          </div>
        </div>
        <div class="settings-row">
          <div class="settings-row-copy"><h3>启用思考过程</h3><p>关闭后以“关闭思考”强度请求模型。</p></div>
          <div class="settings-control">
            <label class="settings-switch"><input id="pref-thinking-enabled" type="checkbox" ${preferences.thinking_enabled !== false ? 'checked' : ''}><span></span></label>
          </div>
        </div>
      </section>
      <section class="settings-card">
        <div class="settings-card-head">
          <h2>Agent 预设</h2>
          <p>控制回答风格、语言与依据要求；工作区中的 .mgiaudit/ 可覆盖全局设置。</p>
        </div>
        <div class="form-grid">
          <label class="field"><span>预设</span>
            <select id="harness-preset">${optionList(presets.map((item) => item.id), harness.preset || 'balanced', presetLabels)}</select>
          </label>
          <label class="field"><span>语言</span><select id="harness-language">${optionList(options.language || ['zh', 'en'], harness.language || 'zh', languages)}</select></label>
          <label class="field"><span>风格</span><select id="harness-style">${optionList(options.style || ['standard', 'concise', 'detailed'], harness.style || 'standard', styles)}</select></label>
          <label class="field"><span>文件策略</span><select id="harness-file-policy">${optionList(options.file_policy || ['optional', 'preferred', 'required'], harness.file_policy || 'optional', filePolicies)}</select></label>
          <label class="field span-2"><span>自定义指令</span>
            <textarea id="harness-custom" rows="3" placeholder="例如：先列证据，再列限制。">${esc(harness.custom_instructions || '')}</textarea>
          </label>
        </div>
      </section>
    `;
  } else if (activeTab === 'plugins') {
    const skills = Array.isArray(settings.skills) ? settings.skills : [];
    const pluginRows = skills.length
      ? skills
          .map(
            (skill) => `<div class="plugin-row">
              <div class="settings-row-copy">
                <h3>${esc(skill.name || skill.id || '插件')}<span class="plugin-tag">${skill.source === 'workspace' ? '工作区' : '内置'}</span></h3>
                <p>${esc(skill.description || '')}</p>
              </div>
              <span class="provider-model-chip">${esc(skill.id || '')}</span>
            </div>`,
          )
          .join('')
      : '<div class="settings-empty">暂无内置插件。</div>';
    content = `
      <section class="settings-card">
        <div class="settings-card-head">
          <h2>内置插件</h2>
          <p>内置技能会按触发词或 /skill 命令由 Agent 自动加载；工作区 .mgiaudit/skills 中的技能也会显示在这里。</p>
        </div>
        ${pluginRows}
      </section>
    `;
  } else if (activeTab === 'policy') {
    content = policyHtml();
  } else if (activeTab === 'audit') {
    content = auditHtml();
  } else if (activeTab === 'archived') {
    content = archivedHtml();
  } else {
    content = `
      <section class="settings-card">
        <div class="settings-card-head">
          <h2>关于 MGI AUDIT</h2>
          <p>当前服务的运行环境与隐私边界。</p>
        </div>
        <dl class="kv">
          <dt>版本</dt><dd>${esc(S.boot?.app?.version || '')}</dd>
          <dt>工作区目录</dt><dd>${esc(workspace)}</dd>
          <dt>部署模式</dt><dd>${settings.web_mode ? 'Web 服务（Docker / 反向代理）' : '本地守护进程'}</dd>
          <dt>访问认证</dt><dd>${settings.auth_required ? '密码 / Token' : '未启用（请用反代或内网保护）'}</dd>
          <dt>沙盒</dt><dd>${settings.web_mode ? '独立容器 runner（无网络）' : 'bubblewrap / AppContainer / 子进程限制'}</dd>
          <dt>会话与密钥</dt><dd>工作区数据目录的加密 vault 与服务端数据卷</dd>
        </dl>
      </section>
    `;
  }

  closeCardSelectMenu();
  overlay.innerHTML = `
    <div class="settings-backdrop" data-action="settings-close" aria-hidden="true"></div>
    <div class="settings-shell" role="dialog" aria-modal="true" aria-labelledby="settings-title" tabindex="-1">
      <header class="settings-header">
        <h1 id="settings-title">设置</h1>
        <div class="settings-header-actions">
          <button class="btn settings-config-button" type="button" data-action="settings-open-config">打开配置文件</button>
          <button class="icon-btn settings-close-button" type="button" data-action="settings-close" title="关闭设置" aria-label="关闭设置">${icon('x')}</button>
        </div>
      </header>
      <div class="settings-body">
        <nav class="settings-nav" aria-label="设置导航">
          ${tabs
            .map(
              (tab) => `<button class="settings-nav-item ${activeTab === tab.id ? 'active' : ''}" type="button" data-action="settings-tab" data-tab="${tab.id}">${icon(tab.icon)}<span>${esc(tab.label)}</span></button>`,
            )
            .join('')}
        </nav>
        <div class="settings-content" id="settings-content">${content}</div>
      </div>
    </div>
  `;
  S.llmForm = llm;
  enhanceCardSelects(overlay);
  if (activeTab === 'policy' && !S.policy.data && !S.policy.loading && !S.policy.error) {
    loadPolicy();
  }
  if (activeTab === 'audit' && !S.audit.loaded && !S.audit.loading) {
    loadAudit();
  }
}

function readLlmForm() {
  return {
    base_url: $('#llm-base')?.value.trim() || '',
    model: $('#llm-model')?.value.trim() || '',
    api_key: $('#llm-key')?.value.trim() || '',
    timeout: Number($('#llm-timeout')?.value || 120),
    reasoning_effort: $('#llm-effort')?.value || 'off',
    context_window: Number($('#llm-context-window')?.value || 0) || 0,
    mode: $('#llm-mode')?.value || 'code',
    mock: !!$('#llm-mock')?.checked,
    clear_api_key: !!$('#llm-clear-key')?.checked,
  };
}

async function testLlm() {
  const form = readLlmForm();
  const payload = { ...form };
  if (!payload.api_key) delete payload.api_key;
  try {
    const result = await api('/api/llm/test', { method: 'POST', json: payload });
    S.llmTestOk = !!result.ok;
    S.llmTestMessage = result.message || (result.ok ? '连接成功。' : '连接失败。');
    const node = $('#llm-test-result');
    if (node) {
      node.textContent = S.llmTestMessage;
      node.style.color = result.ok ? 'var(--accent)' : 'var(--danger)';
    }
  } catch (err) {
    S.llmTestOk = false;
    S.llmTestMessage = err.message;
    const node = $('#llm-test-result');
    if (node) {
      node.textContent = err.message;
      node.style.color = 'var(--danger)';
    }
    toast(err.message, 'error');
  }
}

async function fetchModels() {
  const ok = await loadAvailableModels({ force: true });
  if (ok) toast(`已获取 ${S.models.length} 个模型。`);
  else if (S.modelsMessage) toast(S.modelsMessage, 'error');
}

async function saveLlm() {
  const form = readLlmForm();
  if (!form.api_key) delete form.api_key;
  try {
    const data = await api('/api/settings', { method: 'PUT', json: { llm: form } });
    S.settings = data.settings;
    S.chat.effort = null;
    localStorage.removeItem('mgiaudit_chat_effort');
    S.models = [];
    S.modelsLoaded = false;
    S.modelsLoading = false;
    S.modelsMessage = '';
    S.llmForm = {
      ...form,
      api_key: '',
      has_api_key: !!data.settings?.llm?.has_api_key,
      clear_api_key: false,
    };
    updateShell();
    renderSettings();
    toast('模型设置已保存。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function saveGeneralSettings({ auto = false } = {}) {
  if (!$('#pref-language')) return;
  const stepMode = $('#pref-work-steps-mode')?.value || 'standard';
  const showTools = stepMode !== 'hidden';
  const showThinking = stepMode === 'standard';
  localStorage.setItem('mgiaudit_work_steps_collapse', $('#pref-work-steps-collapse')?.value || 'after_answer');
  const preferences = {
    language: $('#pref-language')?.value || 'zh',
    send_shortcut: $('#pref-send-shortcut')?.value || 'enter',
    composer_max_lines: Number($('#pref-composer-lines')?.value || 8),
    show_tools: showTools,
    show_thinking: showThinking,
  };
  const ui = { font_size: Number($('#pref-font-size')?.value || 16) };
  const approval_mode = $('#pref-approval-mode')?.value || 'auto';
  const previousLanguage = currentUiLanguage();
  try {
    const data = await api('/api/settings', { method: 'PUT', json: { preferences, ui, approval_mode } });
    S.settings = data.settings || S.settings;
    if (currentUiLanguage() !== previousLanguage) {
      window.location.reload();
      return;
    }
    updateShell();
    toast(auto ? '设置已更新。' : '通用设置已保存。');
  } catch (err) {
    toast(err.message, 'error');
    if (S.settingsOpen) renderSettings();
  }
}

function scheduleAgentAutoSave() {
  if (agentAutoSaveTimer) clearTimeout(agentAutoSaveTimer);
  agentAutoSaveTimer = setTimeout(() => {
    agentAutoSaveTimer = null;
    if (S.settingsOpen && $('#harness-custom')) saveAgentSettings({ auto: true });
  }, 650);
}

function flushAgentAutoSave() {
  if (!agentAutoSaveTimer) return;
  clearTimeout(agentAutoSaveTimer);
  agentAutoSaveTimer = null;
  if (S.settingsOpen && $('#harness-custom')) saveAgentSettings({ auto: true });
}

async function saveAgentSettings({ auto = false } = {}) {
  if (agentAutoSaveTimer) {
    clearTimeout(agentAutoSaveTimer);
    agentAutoSaveTimer = null;
  }
  if (!$('#harness-preset')) return;
  const preferences = {
    tools_enabled: !!$('#pref-tools-enabled')?.checked,
    thinking_enabled: !!$('#pref-thinking-enabled')?.checked,
  };
  const harness = {
    preset: $('#harness-preset')?.value || 'balanced',
    language: $('#harness-language')?.value || 'auto',
    style: $('#harness-style')?.value || 'standard',
    file_policy: $('#harness-file-policy')?.value || 'optional',
    custom_instructions: $('#harness-custom')?.value || '',
  };
  try {
    const data = await api('/api/settings', { method: 'PUT', json: { preferences, harness } });
    S.settings = data.settings || S.settings;
    updateShell();
    toast(auto ? '设置已更新。' : 'Agent 预设已保存。');
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ------------------------------------------------------------------ */
/* Event delegation                                                    */
/* ------------------------------------------------------------------ */

function setModelValue(path, value) {
  if (path === 'mask.outputName') S.mask.outputName = value;
  else if (path === 'doc.outputName') S.doc.outputName = value;
  else if (path === 'doc.customValue') S.doc.customValue = value;
  else if (path === 'doc.customKind') S.doc.customKind = value;
  else if (path === 'doc.redactSeals') S.doc.redactSeals = !!value;
  else if (path === 'restore.processedOutput') S.restore.processedOutput = value;
  else if (path === 'restore.docOutput') S.restore.docOutput = value;
  else if (path === 'files.query') S.files.query = value;
}

document.addEventListener('input', (event) => {
  const target = event.target;
  if (!(target instanceof HTMLElement)) return;
  if (target.id === 'chat-input') {
    S.chat.draft = target.value;
    resizeChatInput(target);
    return;
  }
   if (target.id === 'chat-mask-first') {
     S.chat.maskFirst = target.checked;
     return;
   }
  if (target.dataset.model) {
    setModelValue(target.dataset.model, target.type === 'checkbox' ? target.checked : target.value);
  }
  if (target.dataset.policyDtype) {
    if (S.policy.data?.policy) {
      S.policy.data.policy.dtype_defaults = S.policy.data.policy.dtype_defaults || {};
      S.policy.data.policy.dtype_defaults[target.dataset.policyDtype] = target.value;
    }
    return;
  }
  if (target.dataset.docFieldValue !== undefined) {
    const index = Number(target.dataset.docFieldValue);
    if (S.doc.fields[index]) S.doc.fields[index].value = target.value;
  }
  if (target.id === 'harness-custom') {
    scheduleAgentAutoSave();
    return;
  }
  if (target.id === 'files-search') S.files.query = target.value;
});

document.addEventListener('change', async (event) => {
  const target = event.target;
  if (!(target instanceof HTMLElement)) return;

  if (target.id === 'settings-workspace-dir') {
    await applyWorkspaceDirectoryInput();
    return;
  }
  if (GENERAL_AUTOSAVE_IDS.has(target.id)) {
    await saveGeneralSettings({ auto: true });
    return;
  }
  if (AGENT_AUTOSAVE_IDS.has(target.id)) {
    await saveAgentSettings({ auto: true });
    return;
  }
  if (target.dataset.model) {
    setModelValue(target.dataset.model, target.type === 'checkbox' ? target.checked : target.value);
  }
  if (target.id === 'files-select-all') {
    if (!(S.files.selected instanceof Set)) S.files.selected = new Set();
    (S.files.items || []).forEach((item) => {
      if (target.checked) S.files.selected.add(item.path);
      else S.files.selected.delete(item.path);
    });
    renderFiles();
    return;
  }
  if ('fileSelect' in target.dataset) {
    if (!(S.files.selected instanceof Set)) S.files.selected = new Set();
    const path = target.dataset.path || '';
    if (target.checked) S.files.selected.add(path);
    else S.files.selected.delete(path);
    renderFiles();
    return;
  }
  if (target.dataset.maskSheet !== undefined && target.dataset.maskCol !== undefined) {
    const sheet = target.dataset.maskSheet;
    const col = target.dataset.maskCol;
    S.mask.states[sheet] = S.mask.states[sheet] || {};
    const current = S.mask.states[sheet][col] || { note: '' };
    S.mask.states[sheet][col] = { ...current, kind: target.value };
    const inspectedCol = (S.mask.inspected?.sheets || [])
      .find((item) => item.sheet === sheet)
      ?.columns?.find((item) => item.name === col);
    const previewCell = target.closest('tr')?.querySelector('[data-mask-preview]');
    if (previewCell) {
      previewCell.textContent = inspectedCol?.masked_samples?.[target.value] ?? inspectedCol?.sample ?? '';
    }
    return;
  }
  if (target.dataset.maskSheetToggle !== undefined) {
    S.mask.selectedSheets[target.dataset.maskSheetToggle] = target.checked;
    return;
  }
  if (target.dataset.docFieldCheck !== undefined) {
    const index = Number(target.dataset.docFieldCheck);
    if (S.doc.fields[index]) S.doc.fields[index].checked = target.checked;
    return;
  }
  if (target.dataset.docFieldKind !== undefined) {
    const index = Number(target.dataset.docFieldKind);
    if (S.doc.fields[index]) S.doc.fields[index].kind = target.value === 'mask' ? 'mask' : 'token';
    return;
  }
  if (target.dataset.policyDtype !== undefined) {
    if (S.policy.data?.policy) {
      S.policy.data.policy.dtype_defaults = S.policy.data.policy.dtype_defaults || {};
      S.policy.data.policy.dtype_defaults[target.dataset.policyDtype] = target.value;
    }
    await savePolicy({ auto: true });
    return;
  }
  if (target.id === 'policy-yaml') {
    S.policy.yaml = target.value;
    return;
  }
  const role = target.dataset.fileRole;
  if (role) {
    const file = target.files && target.files[0] ? target.files[0] : null;
    if (role === 'mask-inspect' && file) await handleMaskFile(file);
    else if (role === 'doc-inspect' && file) await handleDocFile(file);
    else if (role === 'chat-upload' && file) await attachChatFile(file);
    else if (role === 'files-upload' && file) {
      try {
        await uploadWorkspaceFile(file);
        await loadFiles();
        toast(`已上传：${file.name}`);
      } catch (err) {
        toast(err.message, 'error');
      }
    } else if (role === 'restore-processed' && file) {
      await handleProcessedFile(file);
    } else if (role === 'restore-masked' && file) {
      S.restore.processedMaskedFile = file;
      S.restore.processedMaskedName = file.name;
      S.restore.processedResult = null;
      S.restore.error = '';
      renderRestore();
    } else if (role === 'doc-b' && file) {
      S.restore.docBFile = file;
      S.restore.docBName = file.name;
      S.restore.docRun = null;
      S.restore.docResult = null;
      S.restore.docError = '';
      renderRestore();
    } else if (role === 'doc-c' && file) {
      S.restore.docCFile = file;
      S.restore.docCName = file.name;
      S.restore.docOutput = '';
      S.restore.docResult = null;
      S.restore.docError = '';
      renderRestore();
    }
    target.value = '';
  }
});

document.addEventListener('click', async (event) => {
  const target = event.target instanceof Element ? event.target.closest('[data-action]') : null;
  if (!target) return;
  const action = target.dataset.action;
  if (!action) return;
  if (target.tagName === 'A') return;

  try {
    switch (action) {
      case 'toggle-card-select': {
        const wrapper = target.closest('.card-select');
        const select = wrapper?.querySelector('select.card-select-native');
        if (!select || select.disabled) break;
        const menu = $('#card-select-menu');
        if (menu && !menu.hidden && menu._select === select) {
          closeCardSelectMenu();
          break;
        }
        closeCardSelectMenu();
        closeSessionMenu();
        closeApprovalMenu();
        closeComposerPickerMenus();
        closeComposerPopup();
        openCardSelectMenu(select, target);
        break;
      }
      case 'pick-card-select-option': {
        const menu = $('#card-select-menu');
        const select = menu?._select;
        if (!select) break;
        const value = String(target.dataset.value ?? '');
        closeCardSelectMenu();
        if (select.value !== value) {
          select.value = value;
          syncCardSelect(select);
          select.dispatchEvent(new Event('change', { bubbles: true }));
        } else {
          syncCardSelect(select);
        }
        break;
      }
      case 'toggle-session-stats':
      case 'toggle-session-tokens':
      case 'toggle-session-context': {
        if (!S.sessionStats) break;
        const name = action === 'toggle-session-tokens'
          ? 'tokens'
          : (action === 'toggle-session-context' ? 'context' : 'stats');
        S.chat.usagePopover = S.chat.usagePopover === name ? null : name;
        renderChatUsageBar();
        break;
      }
      case 'refresh-runs':
        await loadRuns();
        renderView();
        break;
      case 'refresh-sessions':
        await loadSessions();
        if (S.view === 'chat') renderChat();
        break;
      case 'new-session':
        await newSession();
        break;
      case 'copy-message': {
        const index = Number(target.dataset.index);
        const content = S.session?.messages?.[index]?.content || '';
        try {
          await copyTextToClipboard(content);
          toast('已复制回答。');
        } catch {
          toast('复制失败。', 'error');
        }
        break;
      }
      case 'copy-table': {
        const table = target.closest('.md-table-block, .result-block')?.querySelector('table');
        const content = markdownTableText(table);
        if (!content) break;
        try {
          await copyTextToClipboard(content);
          const previous = target.innerHTML;
          target.innerHTML = icon('check');
          toast('已复制表格。');
          setTimeout(() => {
            if (target.isConnected) target.innerHTML = previous;
          }, 1400);
        } catch {
          toast('复制失败。', 'error');
        }
        break;
      }
      case 'stop-chat':
        await stopCurrentChat();
        break;
      case 'send-chat':
        await sendChat();
        break;
      case 'pick-composer-item':
        await pickComposerItem(Number(target.dataset.index));
        break;
      case 'select-session':
        await selectSession(target.dataset.id);
        break;
      case 'toggle-session-menu': {
        const menu = $('#session-menu');
        if (menu && !menu.hidden && menu.dataset.id === target.dataset.id) {
          closeSessionMenu();
        } else {
          openSessionMenu(target, target.dataset.id);
        }
        break;
      }
      case 'session-menu-archive':
        closeSessionMenu();
        await archiveSession(target.dataset.id);
        break;
      case 'restore-archived-session':
        await restoreArchivedSession(target.dataset.id);
        break;
      case 'delete-archived-session':
        await deleteArchivedSession(target.dataset.id);
        break;
      case 'delete-all-archived':
        await deleteAllArchivedSessions();
        break;
      case 'archived-show-more':
        S.archivedLimit = Math.max(5, Number(S.archivedLimit) || 5) + 5;
        renderSettings();
        break;
      case 'session-menu-rename':
        closeSessionMenu();
        await renameSession(target.dataset.id);
        break;
      case 'session-menu-pin':
        closeSessionMenu();
        await pinSession(target.dataset.id);
        break;
      case 'session-menu-delete':
        closeSessionMenu();
        await deleteSession(target.dataset.id);
        break;
      case 'chat-pick-workspace':
        await chatPickWorkspace();
        break;
      case 'toggle-approval-menu': {
        const menu = $('#approval-menu');
        if (!menu) break;
        const open = menu.hidden;
        closeComposerPickerMenus();
        menu.hidden = !open;
        target.setAttribute('aria-expanded', String(open));
        break;
      }
      case 'toggle-effort-menu': {
        const menu = $('#effort-menu');
        const trigger = $('#chat-effort-trigger');
        if (!menu) break;
        const open = menu.hidden;
        closeApprovalMenu();
        closeModelMenu();
        menu.hidden = !open;
        trigger?.setAttribute('aria-expanded', String(open));
        break;
      }
      case 'set-chat-effort': {
        const value = String(target.dataset.effort || '');
        S.chat.effort = value;
        localStorage.setItem('mgiaudit_chat_effort', value);
        syncEffortControl();
        closeEffortMenu();
        break;
      }
      case 'toggle-model-menu': {
        const menu = $('#model-menu');
        const trigger = $('#chat-model-trigger');
        if (!menu) break;
        const open = menu.hidden;
        closeApprovalMenu();
        closeEffortMenu();
        menu.hidden = !open;
        trigger?.setAttribute('aria-expanded', String(open));
        if (open) {
          if (S.settings?.llm?.mock) {
            S.models = [];
            S.modelsLoaded = true;
            S.modelsMessage = '当前为 Mock 离线模式，无远程模型。';
            renderChatModelMenu();
          } else {
            renderChatModelMenu();
            if (!S.modelsLoaded && !S.modelsLoading) loadAvailableModels();
          }
        }
        break;
      }
      case 'refresh-chat-models':
        await loadAvailableModels({ force: true });
        break;
      case 'set-chat-model':
        await selectChatModel(target.dataset.model || '');
        break;
      case 'set-approval-mode': {
        const mode = String(target.dataset.mode || 'auto');
        if (!CHAT_APPROVAL_OPTIONS.some(([value]) => value === mode)) break;
        S.chat.approval = mode;
        localStorage.setItem('mgiaudit_chat_approval', mode);
        syncApprovalControl();
        closeApprovalMenu();
        break;
      }
      case 'remove-attachment':
        removeAttachment(target.dataset.path);
        break;
      case 'edit-attachment-mask':
        await editAttachmentMask(target.dataset.path);
        break;
      case 'mask-choose':
        await maskChoose();
        break;
      case 'mask-pick-workspace':
        await maskPickWorkspace();
        break;
      case 'mask-reset':
        resetMask();
        break;
      case 'mask-submit':
        await submitMask();
        break;
      case 'doc-choose':
        await docChoose();
        break;
      case 'doc-pick-workspace':
        await docPickWorkspace();
        break;
      case 'doc-reset':
        resetDoc();
        break;
      case 'doc-add-field':
        addDocField();
        break;
      case 'doc-remove-field': {
        const index = Number(target.dataset.index);
        S.doc.fields.splice(index, 1);
        renderDoc();
        break;
      }
      case 'doc-submit':
        await submitDoc();
        break;
      case 'restore-run':
        await restoreRun(target.dataset.id);
        break;
      case 'restore-processed-apply':
        await applyProcessedRestore();
        break;
      case 'restore-processed-reset':
        S.restore.processedFile = null;
        S.restore.processedMaskedFile = null;
        S.restore.processedMaskedName = '';
        S.restore.processedOutput = '';
        S.restore.processedResult = null;
        S.restore.error = '';
        renderRestore();
        break;
      case 'doc-apply-restore':
        await applyDocRestore();
        break;
      case 'files-upload':
        await filesUpload();
        break;
      case 'files-refresh':
        await loadFiles();
        break;
      case 'files-search':
        S.files.query = $('#files-search')?.value.trim() || '';
        await loadFiles();
        break;
      case 'files-clear-selection':
        S.files.selected?.clear();
        renderFiles();
        break;
      case 'files-delete-selected':
        await deleteSelectedFiles();
        break;
      case 'file-preview':
        await previewFile(target.dataset.path);
        break;
      case 'file-rename':
        await renameFile(target.dataset.path, target.dataset.name || '');
        break;
      case 'file-delete':
        await deleteFile(target.dataset.path);
        break;
      case 'policy-import':
        await importPolicy();
        break;
      case 'policy-reset':
        await resetPolicy();
        break;
      case 'audit-refresh':
        S.audit.loaded = false;
        await loadAudit();
        break;
      case 'settings-test-llm':
        await testLlm();
        break;
      case 'settings-models':
        await fetchModels();
        break;
      case 'settings-save-llm':
        await saveLlm();
        break;
      case 'workspace-browse-open':
        await browseWorkspaceDirectory();
        break;
      case 'workspace-browse-enter':
        await loadWorkspaceBrowse(target.dataset.path || '');
        break;
      case 'workspace-browse-go':
        await loadWorkspaceBrowse($('#workspace-browse-path')?.value || '');
        break;
      case 'open-settings':
        openSettingsOverlay(target.dataset.tab || 'general');
        break;
      case 'open-workspace-settings':
        openSettingsOverlay('general');
        $('#settings-workspace-dir')?.focus();
        break;
      case 'settings-tab': {
        const tab = String(target.dataset.tab || 'general');
        if (!SETTINGS_TAB_IDS.has(tab)) break;
        S.settingsTab = tab;
        renderSettings();
        break;
      }
      case 'set-theme-mode': {
        const mode = String(target.dataset.themeMode || '');
        if (!['light', 'dark', 'system'].includes(mode)) break;
        localStorage.setItem('mgiaudit_web_theme', mode);
        applyTheme();
        if (S.settingsOpen) renderSettings();
        break;
      }
      case 'settings-open-config':
        openSettingsConfigModal();
        break;
      case 'settings-close':
        closeSettingsOverlay();
        break;
      case 'settings-select-model':
        await selectChatModel(target.dataset.model || '');
        break;
      default:
        break;
    }
  } catch (err) {
    toast(err.message || String(err), 'error');
  }
});

/* ------------------------------------------------------------------ */
/* Static controls + boot                                              */
/* ------------------------------------------------------------------ */

$('#theme-toggle')?.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  localStorage.setItem('mgiaudit_web_theme', next);
  applyTheme();
  if (S.settingsOpen) renderSettings();
});
window.matchMedia?.('(prefers-color-scheme: light)').addEventListener?.('change', () => {
  if (themeMode() === 'system') {
    applyTheme();
    if (S.settingsOpen) renderSettings();
  }
});
$('#sidebar-toggle')?.addEventListener('click', toggleSidebar);
$('#sidebar-close')?.addEventListener('click', closeMobileSidebar);
$('#sidebar-backdrop')?.addEventListener('click', closeMobileSidebar);
window.addEventListener('resize', applySidebarState);
window.addEventListener('resize', () => {
  closeSessionMenu();
  closeCardSelectMenu();
});
window.addEventListener('scroll', (event) => {
  closeSessionMenu();
  if (!(event.target instanceof Element) || !event.target.closest('#card-select-menu')) {
    closeCardSelectMenu();
  }
}, true);
$('#modal-close')?.addEventListener('click', closeModal);
$('#modal')?.addEventListener('close', cleanupModal);
$('#modal')?.addEventListener('close', closeCardSelectMenu);
$('#modal')?.addEventListener('cancel', (event) => {
  event.preventDefault();
  closeModal();
});
window.addEventListener('hashchange', route);
document.addEventListener('click', (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) return;
  if (!target.closest('#session-menu') && !target.closest('.sb-session-more')) {
    closeSessionMenu();
  }
  if (!target.closest('.composer-permission')) {
    closeApprovalMenu();
  }
  const eventPath = typeof event.composedPath === 'function' ? event.composedPath() : [];
  const insidePicker = eventPath.some((node) => node instanceof Element && node.matches?.('.composer-picker'));
  if (!insidePicker && !target.closest('.composer-picker')) {
    closeComposerPickerMenus();
  }
  if (!target.closest('.agent-composer') && !target.closest('#composer-popup')) {
    closeComposerPopup();
  }
  if (!target.closest('#card-select-menu') && !target.closest('.card-select')) {
    closeCardSelectMenu();
  }
  if (S.chat.usagePopover && !target.closest('.usage-control')) {
    S.chat.usagePopover = null;
    renderChatUsageBar();
  }
});
window.addEventListener('keydown', (event) => {
  if (
    event.key === 'Enter'
    && !event.isComposing
    && event.target instanceof HTMLElement
    && event.target.id === 'settings-workspace-dir'
  ) {
    event.preventDefault();
    event.target.blur();
    return;
  }
  if (event.key === 'Escape' && $('#rail').classList.contains('open')) {
    closeMobileSidebar();
  }
  if (event.key === 'Escape') {
    if ($('#modal')?.open) return;
    if (S.settingsOpen) {
      closeSettingsOverlay();
      return;
    }
    closeSessionMenu();
    closeApprovalMenu();
    closeComposerPickerMenus();
    closeCardSelectMenu();
    if (S.chat.usagePopover) {
      S.chat.usagePopover = null;
      renderChatUsageBar();
    }
  }
});

bootApp();
