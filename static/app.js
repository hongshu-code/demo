// 小智 × WorkBuddy 现代工作台前端 V5.0：三方角色、说话编号、实时阶段进度条、编辑重造、主题与热更新设置。
(function () {
  const TOKEN = window.XZ_TOKEN;
  const esc = window.escapeHtml;
  const $ = (id) => document.getElementById(id);
  const chat = $('chatScroll');
  const state = { msgs: new Map(), order: [], version: 0, meta: {}, modelsLoaded: false, galleryItems: [] };
  const openState = {};
  let userScrolledUp = false;
  let editingMsgId = null;
  let pinnedStageKey = '';
  let lastNewestMsgKey = '';
  let stageLiveSig = '';
  let stageBodySig = '';
  let stageStripSig = '';

  // ------------------------------------------------------------------ 主题、成果舞台与演讲大屏
  function applyTheme(t) {
    const theme = t === 'dark' ? 'dark' : 'light';
    document.body.dataset.theme = theme;
    localStorage.setItem('xzTheme', theme);
    const tb = $('themeBtn');
    if (tb) tb.textContent = theme === 'dark' ? '☀️' : '🌙';
    const tl = $('thLight'), td = $('thDark');
    if (tl && td) { tl.classList.toggle('on', theme === 'light'); td.classList.toggle('on', theme === 'dark'); }
  }
  applyTheme(localStorage.getItem('xzTheme') || 'light');
  window.setTheme = applyTheme;
  window.toggleTheme = () => applyTheme(document.body.dataset.theme === 'dark' ? 'light' : 'dark');

  function applyShowcase(on, persist) {
    document.body.classList.toggle('show-showcase', !!on);
    if (persist !== false) localStorage.setItem('xzShowcase', on ? '1' : '0');
    const sb = $('showcaseBtn');
    if (sb) sb.classList.toggle('on', !!on);
  }
  const savedShowcase = localStorage.getItem('xzShowcase');
  applyShowcase(savedShowcase === null ? (window.innerWidth >= 1180) : savedShowcase === '1', false);
  window.toggleShowcase = (force) => {
    const next = typeof force === 'boolean' ? force : !document.body.classList.contains('show-showcase');
    applyShowcase(next, true);
    updateStagePane();
  };

  function applyStageMode(on) {
    document.body.classList.toggle('stage-mode', !!on);
    localStorage.setItem('xzStageMode', on ? '1' : '0');
    const b = $('stageModeBtn');
    if (b) b.classList.toggle('on', !!on);
    if (on) applyShowcase(true, false);
  }
  applyStageMode(localStorage.getItem('xzStageMode') === '1');
  window.toggleStageMode = () => {
    applyStageMode(!document.body.classList.contains('stage-mode'));
    updateStagePane();
  };

  // ------------------------------------------------------------------ 通用请求
  function reloadForNewToken() {
    const last = Number(sessionStorage.getItem('xzReloadTs') || 0);
    if (Date.now() - last < 10000) return;
    sessionStorage.setItem('xzReloadTs', String(Date.now()));
    location.replace(location.pathname);
  }
  function api(path, body) {
    return fetch(path, {
      method: body !== undefined ? 'POST' : 'GET',
      headers: { 'Content-Type': 'application/json', 'X-XZ-Token': TOKEN },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }).then((r) => {
      if (r.status === 403) reloadForNewToken();
      return r.json();
    }).catch(() => ({ ok: false }));
  }
  const tool = (name, args) => api('/api/tool/' + name, { args, source: 'web' });
  function toast(t) {
    const el = $('toast');
    el.textContent = t;
    el.classList.add('show');
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove('show'), 2400);
  }
  const baseName = (p) => String(p || '').split(/[\\/]/).pop();
  const isImg = (n) => /\.(png|jpe?g|gif|webp|bmp)$/i.test(n || '');
  const fileUrl = (p, v) => '/api/file?path=' + encodeURIComponent(p) + '&token=' + encodeURIComponent(TOKEN) + '&v=' + encodeURIComponent(v || '');
  function fmtSize(n) {
    if (!n && n !== 0) return '';
    if (n < 1024) return n + 'B';
    if (n < 1048576) return (n / 1024).toFixed(0) + 'KB';
    return (n / 1048576).toFixed(1) + 'MB';
  }

  // ------------------------------------------------------------------ 滚动
  chat.addEventListener('scroll', () => {
    const gap = chat.scrollHeight - chat.scrollTop - chat.clientHeight;
    userScrolledUp = gap > 100;
    $('scrollDownBtn').style.display = userScrolledUp ? 'block' : 'none';
  });
  function scrollToBottom(force) {
    if (force || !userScrolledUp) {
      chat.scrollTop = chat.scrollHeight;
      if (force) { userScrolledUp = false; $('scrollDownBtn').style.display = 'none'; }
    }
  }
  window.scrollToBottom = scrollToBottom;

  // ------------------------------------------------------------------ 渲染：三方角色与进度条
  const STATUS_TEXT = { running: '⏳ 执行中', queued: '🕒 排队中', done: '✅ 完成', error: '⚠️ 异常', stopped: '⏹️ 已停止', info: '❔ 需要确认' };
  const STAGES = [
    { key: 'queued', label: '调度' },
    { key: 'boot', label: '启动' },
    { key: 'thinking', label: '思考' },
    { key: 'tool', label: '执行' },
    { key: 'writing', label: '交付' },
  ];
  function stageIndex(st) {
    if (st === 'done' || st === 'finalizing') return 5;
    if (st === 'writing') return 4;
    if (st === 'tool') return 3;
    if (st === 'thinking') return 2;
    if (st === 'boot') return 1;
    return 0;
  }
  function statusBadge(m) {
    return m.status ? `<span class="badge ${esc(m.status)}">${STATUS_TEXT[m.status] || esc(m.status)}</span>` : '';
  }
  function tierOf(m) {
    if (m.actor_tier) return m.actor_tier;
    if (m.role === 'user') return 'user';
    if ((m.kind === 'job' || m.kind === 'doc') && m.source !== 'xiaozhi') return 'model';
    return 'xiaozhi';
  }
  function metaRow(m, extraBadges) {
    const ex = m.extra || {};
    const tier = tierOf(m);
    if (tier === 'user') {
      const sp = esc(ex.speaker_name || '队员1');
      const seq = ex.speaker_seq ? `<span class="badge seq">#${String(ex.speaker_seq).padStart(2, '0')}</span>` : '';
      const vtag = ex.voice_tag ? `<span class="badge">${esc(ex.voice_tag)}</span>` : '';
      const via = `<span class="badge">${m.source === 'web' ? '⌨️ 网页' : '🎙️ 硬件语音'}</span>`;
      return `<div class="msg-meta"><span class="badge">👤 ${sp}</span>${seq}${vtag}${via}<span class="time">${esc(m.created_at)}</span></div>`;
    }
    const isModel = tier === 'model';
    const actorBadge = isModel
      ? `<span class="badge tier-md">⚡ ${esc(m.model || 'WorkBuddy 大模型')}</span>`
      : `<span class="badge tier-xz">🧠 小智总控</span>`;
    const taskLabel = ex.label ? `<span class="badge">${esc(ex.label)}</span>` : '';
    const dur = ex.duration !== undefined && m.kind !== 'job' ? `<span class="time">${ex.duration}s</span>` : '';
    return `<div class="msg-meta">${actorBadge}${taskLabel}${m.route_reason ? `<span class="badge">${esc(m.route_reason)}</span>` : ''}${extraBadges || ''}${statusBadge(m)}<span class="time">${esc(m.created_at)}</span>${dur}</div>`;
  }

  function progressBlock(m) {
    if (m.status !== 'running' && m.status !== 'queued') return '';
    const ex = m.extra || {};
    const pct = Math.max(5, Math.min(99, Number(ex.progress || (m.status === 'running' ? 18 : 6))));
    const idx = stageIndex(ex.stage || m.status);
    const elapsed = m.started_ts ? Math.max(0, Math.floor(Date.now() / 1000 - m.started_ts)) : 0;
    const stagesHtml = STAGES.map((s, i) => `<span class="${i < idx ? 'done' : i === idx ? 'cur' : ''}">${i < idx ? '✓ ' : ''}${s.label}</span>`).join('');
    const liveHtml = ex.live_text ? `<div class="jp-live">${esc(ex.live_text)}</div>` : '';
    return `<div class="job-progress" data-started="${m.started_ts || 0}">
      <div class="jp-top"><span class="jp-lbl">${esc(ex.stage_label || '正在处理中…')}</span><span class="jp-meta"><b class="jp-pct">${pct}%</b> · <span class="jp-sec">${elapsed}s</span></span></div>
      <div class="jp-bar"><div class="jp-fill" style="width:${pct}%"></div></div>
      <div class="jp-stages">${stagesHtml}</div>
      ${liveHtml}
    </div>`;
  }

  function contactSelect() {
    const cs = state.meta.contacts || [];
    if (!cs.length) return `<select disabled title="请先在左下角设置中心填写通讯录"><option>未配置邮箱</option></select>`;
    return `<select data-role="contact">${cs.map((c) => `<option>${esc(c)}</option>`).join('')}</select>`;
  }
  function openFileBtn(p) {
    const low = String(p || '').toLowerCase();
    if (low.endsWith('.py')) return `<button class="file-btn run-py" data-act="open" data-path="${esc(p)}">▶ 运行程序：${esc(baseName(p))}</button>`;
    if (low.endsWith('.html') || low.endsWith('.htm')) return `<button class="file-btn" data-act="open" data-path="${esc(p)}">🌐 打开网页：${esc(baseName(p))}</button>`;
    return `<button class="file-btn" data-act="open" data-path="${esc(p)}">💻 打开：${esc(baseName(p))}</button>`;
  }
  function filesBlock(m, withPin) {
    const files = m.files || [];
    if (!files.length) return '';
    const imgs = files.filter(isImg).map((p) => `<img class="preview-img" src="${fileUrl(p, m.id)}" data-act="zoom" data-path="${esc(p)}" data-msg-id="${esc(m.id)}" title="点击放大">`).join('');
    const btns = files.map(openFileBtn).join('');
    const pin = withPin === false ? '' : `<button class="file-btn" data-act="pin-stage" data-msg-id="${esc(m.id)}" title="固定到右侧成果舞台放大查看">📌 固定到舞台</button>`;
    return `<div class="files-area">${imgs}<div class="chips">${btns}${pin}</div></div>`;
  }
  function qualityBlock(list) {
    if (!Array.isArray(list) || !list.length) return '';
    return `<div class="quality-row">${list.map((q) => `<span class="quality-badge ${q.ok ? 'ok' : 'warn'}">${esc(q.badge || '')}${q.file ? ' · ' + esc(q.file) : ''}</span>`).join('')}</div>`;
  }
  function codeDiffBlock(diffText, fullHeight) {
    if (!diffText) return '';
    const lines = String(diffText).split(/\r?\n/).map((ln) => {
      let cls = 'diff-ctx';
      if (ln.startsWith('+++') || ln.startsWith('---')) cls = 'diff-file';
      else if (ln.startsWith('@@')) cls = 'diff-hunk';
      else if (ln.startsWith('+')) cls = 'diff-add';
      else if (ln.startsWith('-')) cls = 'diff-del';
      return `<div class="${cls}">${esc(ln) || ' '}</div>`;
    }).join('');
    return `<div class="code-diff-box"><div class="code-diff-head"><span>🔍 代码排错前后红绿 Diff 对比</span><span>Python AST 质检通过</span></div><pre class="code-diff${fullHeight ? ' full' : ''}">${lines}</pre></div>`;
  }
  function battleReportBlock(br) {
    if (!br || typeof br !== 'object') return '';
    const share = (br.model_share || []).map((m) => `<span class="battle-tag">⚡ ${esc(m.id)}：${m.count} 次 (${m.pct}%)</span>`).join('');
    const delivs = (br.deliverables || []).slice(0, 6).map((d) => `<span class="battle-tag">📦 ${esc(d.name)}</span>`).join('');
    const studs = (br.top_students || []).slice(0, 5).map((s) => `<span class="battle-tag">⭐ ${esc(s.name)} ${s.score}分 (+${s.bonus})</span>`).join('');
    return `<div class="battle-card">
      <div class="battle-kpis">
        <div class="battle-kpi"><b>${Number(br.calls || 0)}</b><span>总调度次数</span></div>
        <div class="battle-kpi"><b>${Number(br.files || 0)}</b><span>产出成果数</span></div>
        <div class="battle-kpi"><b>${Math.round(Number(br.minutes || 0))}</b><span>估算提效(分钟)</span></div>
        <div class="battle-kpi"><b>${(br.model_share || []).length}</b><span>协同模型数</span></div>
      </div>
      ${share ? `<div class="battle-sec"><h5>多模型加权路由分布</h5><div class="battle-tags">${share}</div></div>` : ''}
      ${delivs ? `<div class="battle-sec"><h5>最新交付成果清单</h5><div class="battle-tags">${delivs}</div></div>` : ''}
      ${studs ? `<div class="battle-sec"><h5>互动考核加分回写（Excel）</h5><div class="battle-tags">${studs}</div></div>` : ''}
    </div>`;
  }
  function stepsBlock(m) {
    if (!m.steps || !m.steps.length) return '';
    const key = 'steps-' + m.id;
    const open = key in openState ? openState[key] : m.status === 'running';
    const lis = m.steps.map((s) => `<li><span class="step-time">${esc(s.time)}</span><span>${esc(s.text)}</span></li>`).join('');
    return `<details class="steps-box" data-key="${key}" ${open ? 'open' : ''}><summary>执行过程记录（共 ${m.steps.length} 步）</summary><ul class="step-list">${lis}</ul></details>`;
  }

  function msgActionsBar(m) {
    const tier = tierOf(m);
    if (tier === 'user') {
      return `<div class="msg-actions">
        <button class="msg-act-btn" data-act="copy">📋 复制</button>
        <button class="msg-act-btn" data-act="quote">↩️ 引用</button>
        <button class="msg-act-btn" data-act="edit-regen">✏️ 编辑重造</button>
        <button class="msg-act-btn" data-act="switch-regen">🔄 换模型重跑</button>
      </div>`;
    }
    const regenTarget = m.parent_id || (m.kind === 'job' || m.kind === 'doc' ? m.id : '');
    const speakBtn = m.text ? `<button class="msg-act-btn" data-act="speak">🔊 朗读</button>` : '';
    const retryBtn = regenTarget ? `<button class="msg-act-btn" data-act="retry-turn" data-target="${esc(regenTarget)}">🔄 重跑此轮</button>` : '';
    return `<div class="msg-actions"><button class="msg-act-btn" data-act="copy">📋 复制</button>${speakBtn}${retryBtn}</div>`;
  }

  function regenEditorHtml(m) {
    if (editingMsgId !== m.id) return '';
    const models = state.meta.models || [];
    const opts = [`<option value="">保持当前策略</option>`, `<option value="自动匹配">自动匹配（智能路由）</option>`]
      .concat(models.map((x) => `<option value="${esc(x.id)}">${esc(x.display || x.id)}</option>`)).join('');
    return `<div class="regen-box">
      <textarea id="regenInput-${esc(m.id)}">${esc(m.text || '')}</textarea>
      <div class="regen-foot">
        <select id="regenModel-${esc(m.id)}">${opts}</select>
        <button class="act-btn primary" data-act="confirm-regen">🚀 确认重造（旧分支自动存档）</button>
        <button class="act-btn" data-act="cancel-regen">取消</button>
      </div>
    </div>`;
  }

  const ARG_NAMES = { task: '任务', filename: '文件名', content: '内容', location: '位置', action: '操作', keyword: '关键词', file_keyword: '文件',
    target: '目标', query: '搜索', to_alias: '收件人', subject: '主题', attachment: '附件', doc_type: '类型', topic: '主题', requirements: '要求',
    length: '篇幅', mode: '方式', text: '原文', source: '来源', prompt: '画面', style: '风格', size: '尺寸', model_name: '模型', preferred_model: '指定模型' };
  function argsLine(args) {
    const parts = Object.entries(args || {}).filter(([k, v]) => v !== '' && v !== false && v !== null && k !== 'polished' && k !== 'open_ui')
      .map(([k, v]) => `${ARG_NAMES[k] || k}：${String(v).length > 60 ? String(v).slice(0, 58) + '…' : v}`);
    return parts.length ? `<div class="args">${esc(parts.join('  ·  '))}</div>` : '';
  }

  function renderChat(m) {
    const cls = m.role === 'user' ? 'user' : 'left';
    const tierCls = tierOf(m) === 'xiaozhi' ? 'tier-xiaozhi' : (tierOf(m) === 'model' ? 'tier-model' : '');
    return { cls, html: `<div class="bubble ${tierCls}">${metaRow(m)}<div class="msg-text">${esc(m.text)}</div></div>${msgActionsBar(m)}${regenEditorHtml(m)}` };
  }
  function renderTool(m) {
    const ex = m.extra || {};
    let body = argsLine(ex.args);
    body += `<div class="msg-text">${esc(m.text || (m.status === 'running' ? '执行中…' : ''))}</div>`;
    if (ex.candidates && ex.candidates.length) {
      body += `<table class="results">${ex.candidates.map((c, i) => `<tr><td class="idx">${i + 1}</td><td>${esc(c.name)}</td>
        <td class="ops"><button class="act-btn" data-act="open" data-path="${esc(c.path)}">打开</button>
        <button class="act-btn primary" data-act="pdf" data-path="${esc(c.path)}">转这个</button></td></tr>`).join('')}</table>`;
    }
    if (ex.results) {
      const rows = ex.results.map((r, i) => `<tr><td class="idx">${i + 1}</td><td>${esc(r.name)}<div class="path" style="color:var(--muted);font-size:11px">${esc(r.path)}</div></td>
        <td class="time">${esc(r.mtime || '')} ${fmtSize(r.size)}</td>
        <td class="ops"><button class="act-btn" data-act="open" data-path="${esc(r.path)}">打开</button>
        <button class="act-btn" data-act="pdf" data-path="${esc(r.path)}">转PDF</button>
        <button class="act-btn primary" data-act="mail-file" data-path="${esc(r.path)}">发邮箱</button></td></tr>`).join('');
      body += rows ? `<div style="margin-top:6px">${contactSelect()} <span class="time">← 收件人 · 引擎：${esc(ex.engine || '')}</span></div><table class="results">${rows}</table>` : '';
    }
    if (ex.mail) body += `<div class="args">收件人：${esc(ex.mail.to)} · 主题：${esc(ex.mail.subject)}${ex.mail.attachments && ex.mail.attachments.length ? ' · 附件：' + esc(ex.mail.attachments.join('、')) : ''}</div>`;
    if (ex.preview) body += `<div class="args" style="white-space:pre-wrap">${esc(ex.preview)}</div>`;
    body += qualityBlock(ex.quality) + battleReportBlock(ex.battle_report) + filesBlock(m);
    return { cls: 'left', html: `<div class="bubble tool tier-xiaozhi ${m.status === 'error' ? 'error' : ''}">${metaRow(m)}${body}</div>${msgActionsBar(m)}` };
  }
  function renderJob(m) {
    const ex = m.extra || {};
    const task = ex.task ? `<div class="args">任务：${esc(ex.task)}</div>` : '';
    const body = m.status === 'done' && window.renderMarkdown ? `<div class="md">${window.renderMarkdown(m.text)}</div>` : `<div class="msg-text">${esc(m.text)}</div>`;
    return { cls: 'left', html: `<div class="bubble job tier-model">${metaRow(m)}${task}${progressBlock(m)}${stepsBlock(m)}${qualityBlock(ex.quality)}${codeDiffBlock(ex.code_diff, false)}${body}${filesBlock(m)}</div>${msgActionsBar(m)}` };
  }
  function renderDoc(m) {
    const ex = m.extra || {};
    const running = m.status === 'running' || m.status === 'queued';
    const words = m.text ? `<span class="badge">${m.text.length} 字</span>` : '';
    const tierCls = tierOf(m) === 'xiaozhi' ? 'tier-xiaozhi' : 'tier-model';
    let content;
    if (ex.original) {
      content = `<div class="compare"><div><h4>原文</h4><div class="msg-text">${esc(ex.original)}</div></div>
        <div><h4>${esc(ex.polish_mode || '结果')}${ex.copied ? '（已复制到剪贴板）' : ''}</h4><div class="md ${running ? 'cursor' : ''}">${window.renderMarkdown(m.text)}</div></div></div>`;
    } else {
      content = `<div class="md ${running ? 'cursor' : ''}">${m.text ? window.renderMarkdown(m.text) : '<span class="time">正在构思…</span>'}</div>`;
    }
    let actions = '';
    if (!running && m.text) {
      actions = `<div class="chips" style="margin-top:8px"><button class="act-btn" data-act="copy">📋 复制全文</button>`;
      if (ex.is_mail) actions += `${contactSelect()}<button class="act-btn primary" data-act="send-draft">📧 发送这封邮件</button>`;
      else if ((m.files || []).length) actions += `${contactSelect()}<button class="act-btn" data-act="mail-file" data-path="${esc(pickDocFile(m.files))}">📧 作为附件发送</button>`;
      actions += '</div>';
    }
    return { cls: 'left', html: `<div class="bubble doc ${tierCls}">${metaRow(m, words)}${progressBlock(m)}${stepsBlock(m)}${content}${filesBlock(m)}${actions}</div>${msgActionsBar(m)}` };
  }
  function pickDocFile(files) { return (files || []).find((f) => /\.docx$/i.test(f)) || (files || [])[0] || ''; }
  function renderMsg(m) {
    if (m.kind === 'job') return renderJob(m);
    if (m.kind === 'doc') return renderDoc(m);
    if (m.kind === 'tool' || m.kind === 'search') return renderTool(m);
    return renderChat(m);
  }

  function upsertRow(m) {
    const sig = JSON.stringify(m) + '|' + (state.meta.contacts || []).join(',') + '|' + (editingMsgId === m.id ? 'EDIT' : '');
    let row = document.getElementById('row-' + m.id);
    if (row && row.dataset.sig === sig) return;
    const { cls, html } = renderMsg(m);
    if (!row) {
      row = document.createElement('div');
      row.id = 'row-' + m.id;
      chat.appendChild(row);
    }
    const sel = row.querySelector('select[data-role=contact]');
    const keepContact = sel ? sel.value : null;
    row.className = `msg-row ${cls}${m.parent_id && state.msgs.has(m.parent_id) ? ' child' : ''}`;
    row.innerHTML = html;
    row.dataset.sig = sig;
    if (keepContact) { const s2 = row.querySelector('select[data-role=contact]'); if (s2) s2.value = keepContact; }
    // 自动把执行步骤列表滚到最新一行
    const sl = row.querySelector('.step-list');
    if (sl) sl.scrollTop = sl.scrollHeight;
  }

  function renderMessages(changedIds) {
    const empty = document.getElementById('emptyState');
    if (!state.order.length) {
      chat.innerHTML = `<div class="empty-state" id="emptyState"><h3>🎙️ 欢迎使用小智硬件 × 电脑智能操控台（V5.0）</h3>
        <div>对着 <b>ESP32-S3-BOX</b> 说：“诊断并修复五子棋代码的斜线不判胜Bug”“分析Python实训考核表并画达标率诊断图”“把五子棋操作手册转成PDF”“给陈思语平时分加5分”“汇总生成今天的任务执行战报”…<br>
        所有硬件语音、<b>小智总控调度</b>、<b>多模型实时阶段进度</b>与交付成果都会在左右双栏同步呈现。</div></div>`;
      return;
    }
    if (empty) empty.remove();
    const ids = changedIds || state.order;
    for (const id of ids) {
      const m = state.msgs.get(id);
      if (m) upsertRow(m);
    }
    scrollToBottom(false);
  }

  // 每秒局部更新运行中卡片的耗时跳动
  setInterval(() => {
    const now = Math.floor(Date.now() / 1000);
    document.querySelectorAll('.job-progress[data-started]').forEach((el) => {
      const st = Number(el.dataset.started || 0);
      if (st > 0) {
        const secEl = el.querySelector('.jp-sec');
        if (secEl) secEl.textContent = Math.max(0, now - st) + 's';
      }
    });
  }, 1000);

  // ------------------------------------------------------------------ 状态栏 & 演讲灯带
  const DEVICE_STATE = { listening: '👂 正在听', speaking: '🗣️ 正在说', idle: '💤 待机', connecting: '🔄 连接中', starting: '启动中', configuring: '配网中', activating: '激活中', unknown: '—' };
  function setLight(id, cls, text) {
    const el = $(id);
    if (!el) return;
    el.className = 'light ' + (cls || '');
    el.querySelector('span').textContent = text;
  }
  function renderMeta() {
    const meta = state.meta || {};
    const sel = $('modelSelect');
    if (!state.modelsLoaded && Array.isArray(meta.models)) {
      state.modelsLoaded = true;
      meta.models.forEach((m) => { const o = document.createElement('option'); o.value = m.id; o.textContent = m.display || m.id; sel.appendChild(o); });
    }
    sel.value = meta.locked_model || '自动匹配';
    setLight('lightMode', meta.locked_model ? 'warn' : 'ok', meta.locked_model ? `锁定：${meta.locked_model}` : '自动匹配模型');

    const ca = meta.catch_all || [];
    setLight('lightCatch', meta.cli_auth === false ? 'bad' : (ca.length ? 'ok' : ''), meta.cli_auth === false ? '万能兜底：WorkBuddy 未登录' : `万能兜底（${meta.catch_all_wait || 6}s）：` + (ca.join(' → ') || '—'));

    const au = meta.active_user || {};
    if ($('userName')) $('userName').textContent = au.name || '队员1（硬件与总控调度）';
    if ($('userVoiceTag')) $('userVoiceTag').textContent = au.voice_tag || '小智默认音色';
    if ($('userAvatar')) {
      $('userAvatar').textContent = (au.id || 'U1').toUpperCase().slice(0, 2);
      $('userAvatar').style.background = au.color || '#2563eb';
    }

    const dev = meta.device || {};
    $('sideFooter').textContent = dev.connected
      ? '✅ USB 串口镜像已连接：语音对话、小智总控调度与后台进度全实时同步。'
      : '⚠️ 未连 USB 串口镜像：工具调用与工作台指令照常实时显示；普通闲聊可用数据线连盒子实现完整镜像。';

    const jobs = meta.jobs || {};
    const lanes = ['agent', 'assist', 'text'].map((k) => jobs[k] || {});
    const cur = lanes.map((l) => l.current).find(Boolean);
    const queued = [].concat(...lanes.map((l) => l.queued || []));
    const last = lanes.map((l) => l.last).filter(Boolean).sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')))[0];

    $('statusDot').className = cur ? 'dot running' : (last && last.status === 'error' ? 'dot error' : 'dot');
    $('stopBtn').style.display = cur ? 'inline-block' : 'none';
    if (cur) {
      const pct = cur.progress || 15;
      $('statusTitle').textContent = `执行中 · ${cur.model_id || cur.kind}`;
      $('statusPct').textContent = `${pct}% (${cur.elapsed || 0}s)`;
      $('statusSub').textContent = cur.title;
      $('statusBarWrap').style.display = 'block';
      $('statusBarFill').style.width = `${pct}%`;
      $('statusStage').textContent = cur.stage_label || '';
    } else if (last) {
      $('statusTitle').textContent = last.status === 'done' ? '最近完成' : '最近状态：' + (STATUS_TEXT[last.status] || last.status);
      $('statusPct').textContent = last.status === 'done' ? '100%' : '';
      $('statusSub').textContent = last.title;
      $('statusBarWrap').style.display = 'none';
      $('statusStage').textContent = '';
    } else {
      $('statusTitle').textContent = '系统待命中';
      $('statusPct').textContent = '';
      $('statusSub').textContent = '等待小智硬件语音或工作台指令…';
      $('statusBarWrap').style.display = 'none';
      $('statusStage').textContent = '';
    }
    $('queueBox').innerHTML = queued.length ? `<div class="panel-title" style="margin-top:6px">排队中 ${queued.length} 个</div>` + queued.slice(0, 4).map((q) => `<div class="queue-item">· ${esc(q.title)}</div>`).join('') : '';

    // 演讲大屏链路灯带动态激活
    if ($('pnBox')) $('pnBox').classList.toggle('active', !!dev.connected);
    if ($('pnMcp')) $('pnMcp').classList.toggle('active', !!(meta.pipe || {}).online);
    if ($('pnXz')) $('pnXz').classList.toggle('active', !!(meta.pipe || {}).online || !!cur);
    if ($('pnModel')) $('pnModel').classList.toggle('active', !!cur);
    if ($('pnModelSub')) $('pnModelSub').textContent = cur ? `${cur.model_id} · ${cur.progress || 15}%` : (meta.locked_model ? `锁定：${meta.locked_model}` : '按任务加权路由');
    if ($('pnOut')) $('pnOut').classList.toggle('active', !!(last && last.status === 'done'));

    const mu = meta.music || {};
    $('musicPanel').style.display = mu.state && mu.state !== 'idle' ? 'block' : 'none';
    $('musicTitle').textContent = (mu.state === 'paused' ? '⏸ ' : '▶ ') + (mu.title || '') + (mu.count > 1 ? `（${mu.index + 1}/${mu.count}）` : '');
  }

  // ------------------------------------------------------------------ 右侧固定成果与进度舞台
  const STAGE_ICONS = { '.py': '🐍', '.pdf': '📕', '.doc': '📘', '.docx': '📘', '.xls': '📗', '.xlsx': '📗', '.ppt': '📙', '.pptx': '📙', '.html': '🌐', '.md': '📝' };
  function extOf(p) {
    const n = baseName(p);
    const idx = n.lastIndexOf('.');
    return idx >= 0 ? n.slice(idx).toLowerCase() : '';
  }
  function collectStageItems() {
    const items = [];
    const seenPaths = new Set();
    for (const id of state.order) {
      const m = state.msgs.get(id);
      if (!m) continue;
      const ex = m.extra || {};
      const files = m.files || [];
      files.forEach((f) => seenPaths.add(String(f).toLowerCase()));
      if (ex.battle_report) {
        items.push({ key: 'msg:' + m.id, kind: 'report', label: '📑 执行战报', title: '任务执行战报汇总', msg: m });
      } else if (ex.code_diff) {
        const pyName = files[0] ? baseName(files[0]) : 'Python 代码修复';
        items.push({ key: 'msg:' + m.id, kind: 'diff', label: '🛠️ ' + pyName, title: '代码排错与 AST 质检：' + pyName, msg: m });
      } else if (files.length) {
        const first = files[0];
        const ico = isImg(first) ? '🖼️ ' : (STAGE_ICONS[extOf(first)] || '📦 ') + ' ';
        items.push({ key: 'msg:' + m.id, kind: 'files', label: ico + baseName(first), title: baseName(first), msg: m });
      } else if (m.kind === 'doc' && m.status === 'done' && m.text) {
        const dt = ex.title || ex.polish_mode || '智能文稿';
        items.push({ key: 'msg:' + m.id, kind: 'doc', label: '📝 ' + dt, title: dt, msg: m });
      }
    }
    const msgItemKeys = items.map((x) => x.key);
    const newestMsgKey = msgItemKeys.length ? msgItemKeys[msgItemKeys.length - 1] : '';
    if (newestMsgKey && newestMsgKey !== lastNewestMsgKey) {
      const newestObj = items[items.length - 1];
      lastNewestMsgKey = newestMsgKey;
      pinnedStageKey = newestMsgKey;
      if (newestObj && (newestObj.kind === 'diff' || newestObj.kind === 'report') && !document.body.classList.contains('show-showcase')) {
        applyShowcase(true, false);
      }
    }
    for (const g of state.galleryItems || []) {
      if (!g || !g.path || seenPaths.has(String(g.path).toLowerCase())) continue;
      const ico = g.image ? '🖼️ ' : (STAGE_ICONS[g.ext] || '📄 ') + ' ';
      items.push({ key: 'gal:' + g.path, kind: 'gallery', label: ico + g.name, title: g.name, file: g });
    }
    return items;
  }

  function renderStageCard(item) {
    if (!item) {
      return `<div class="stage-empty"><h4>🖼️ 成果固定展示窗</h4>
        <p>执行五子棋代码排错、数据分析图表、海报生成、文档转换或一键生成执行战报后，最新成果会自动固定在此处放大呈现，不会被左侧后续语音对话顶走。</p></div>`;
    }
    if (item.kind === 'gallery') {
      const g = item.file;
      const body = g.image
        ? `<div class="stage-img-wrap"><img class="stage-img" src="${fileUrl(g.path, g.mtime)}" data-act="zoom" data-path="${esc(g.path)}" title="点击新窗口放大"></div>`
        : `<div class="stage-hero-file"><div class="stage-hero-icon">${STAGE_ICONS[g.ext] || '📄'}</div><div class="stage-hero-meta"><b>${esc(g.name)}</b><small>${esc(g.mtime || '')} · ${fmtSize(g.size)}</small></div></div>`;
      const pdfBtn = g.ext === '.pdf' || g.ext === '.py' || g.image ? '' : `<button class="act-btn" data-act="pdf" data-path="${esc(g.path)}">📄 转 PDF</button>`;
      return `<div class="stage-card">
        <div class="stage-card-head"><div class="stage-card-title">${esc(g.name)}</div><span class="badge">成品目录</span></div>
        ${body}
        <div class="chips">${openFileBtn(g.path)}${pdfBtn}</div>
      </div>`;
    }
    const m = item.msg;
    const ex = m.extra || {};
    const files = m.files || [];
    const actor = m.model ? `<span class="badge tier-md">⚡ ${esc(m.model)}</span>` : `<span class="badge tier-xz">🧠 小智总控</span>`;
    const reason = m.route_reason ? `<span class="badge">${esc(m.route_reason)}</span>` : '';
    const timeTag = `<span class="time">${esc(m.created_at || '')}</span>`;
    let mainBody = '';
    if (item.kind === 'report') {
      mainBody = battleReportBlock(ex.battle_report) + (m.text ? `<div class="msg-text" style="font-size:12.5px;color:var(--muted)">${esc(m.text)}</div>` : '');
    } else if (item.kind === 'diff') {
      mainBody = qualityBlock(ex.quality) + codeDiffBlock(ex.code_diff, true) +
        (m.text && window.renderMarkdown ? `<div class="md" style="font-size:13px">${window.renderMarkdown(m.text)}</div>` : '');
    } else if (item.kind === 'doc') {
      mainBody = `<div class="md" style="font-size:13.5px">${window.renderMarkdown ? window.renderMarkdown(m.text || '') : esc(m.text || '')}</div>`;
    } else {
      const imgs = files.filter(isImg);
      const nonImgs = files.filter((f) => !isImg(f));
      mainBody += qualityBlock(ex.quality);
      if (imgs.length) {
        mainBody += imgs.map((p) => `<div class="stage-img-wrap"><img class="stage-img" src="${fileUrl(p, m.id)}" data-act="zoom" data-path="${esc(p)}" data-msg-id="${esc(m.id)}" title="点击新窗口查看大图"></div>`).join('');
      }
      if (nonImgs.length) {
        mainBody += nonImgs.map((p) => `<div class="stage-hero-file"><div class="stage-hero-icon">${STAGE_ICONS[extOf(p)] || '📦'}</div><div class="stage-hero-meta"><b>${esc(baseName(p))}</b><small>${esc(p)}</small></div></div>`).join('');
      }
      if (m.text) {
        mainBody += window.renderMarkdown && m.kind === 'job'
          ? `<div class="md" style="font-size:13px">${window.renderMarkdown(m.text)}</div>`
          : `<div class="msg-text" style="font-size:13px">${esc(m.text)}</div>`;
      }
    }
    const fileBtns = files.map(openFileBtn).join('');
    const extraOps = item.kind === 'doc' ? `<button class="act-btn" data-act="copy" data-msg-id="${esc(m.id)}">📋 复制全文</button>` : '';
    return `<div class="stage-card">
      <div class="stage-card-head"><div class="stage-card-title">${esc(item.title)}</div><div class="chips">${actor}${reason}${timeTag}</div></div>
      ${mainBody}
      ${(fileBtns || extraOps) ? `<div class="chips">${fileBtns}${extraOps}</div>` : ''}
    </div>`;
  }

  function updateStagePane() {
    const liveEl = $('stageLiveJob');
    const bodyEl = $('stageShowcase');
    const stripEl = $('stageStrip');
    const hintEl = $('stageCountHint');
    if (!liveEl || !bodyEl || !stripEl) return;

    const jobs = (state.meta || {}).jobs || {};
    const cur = ['agent', 'assist', 'text'].map((k) => (jobs[k] || {}).current).find(Boolean);
    if (cur) {
      const cm = cur.card_id ? state.msgs.get(cur.card_id) : null;
      const pct = Math.max(8, Math.min(99, Number(cur.progress || ((cm && cm.extra && cm.extra.progress) || 18))));
      const stg = (cm && cm.extra && cm.extra.stage) || cur.stage || 'thinking';
      const idx = stageIndex(stg);
      const stagesHtml = STAGES.map((s, i) => `<span class="${i < idx ? 'done' : i === idx ? 'cur' : ''}">${i < idx ? '✓ ' : ''}${s.label}</span>`).join('');
      const steps = ((cm && cm.steps) || []).slice(-3);
      const started = (cm && cm.started_ts) || 0;
      const elapsed = cur.elapsed || (started ? Math.max(0, Math.floor(Date.now() / 1000 - started)) : 0);
      const html = `<div class="stage-live-head"><b>⚡ 正在执行 · ${esc(cur.model_id || cur.kind)}</b><span class="badge running">${pct}%</span></div>
        <div style="font-size:12px;color:var(--muted);margin-bottom:5px">${esc(cur.title || '')}</div>
        <div class="job-progress" data-started="${started}" style="margin:0">
          <div class="jp-top"><span class="jp-lbl">${esc(cur.stage_label || '正在处理中…')}</span><span class="jp-meta"><b class="jp-pct">${pct}%</b> · <span class="jp-sec">${elapsed}s</span></span></div>
          <div class="jp-bar"><div class="jp-fill" style="width:${pct}%"></div></div>
          <div class="jp-stages">${stagesHtml}</div>
        </div>
        ${steps.length ? `<div class="stage-live-steps">${steps.map((s) => `<div><span class="step-time">${esc(s.time)}</span> ${esc(s.text)}</div>`).join('')}</div>` : ''}`;
      if (stageLiveSig !== html) {
        stageLiveSig = html;
        liveEl.innerHTML = html;
        liveEl.style.display = 'block';
      }
    } else if (stageLiveSig !== '') {
      stageLiveSig = '';
      liveEl.innerHTML = '';
      liveEl.style.display = 'none';
    }

    const items = collectStageItems();
    if (hintEl) hintEl.textContent = items.length ? `共 ${items.length} 项成果可切换展示` : '最新交付固定放大展示';
    let active = items.find((x) => x.key === pinnedStageKey);
    if (!active && items.length) {
      const msgItems = items.filter((x) => x.key.startsWith('msg:'));
      active = msgItems.length ? msgItems[msgItems.length - 1] : items[0];
      pinnedStageKey = active.key;
    }
    const cardSig = active ? JSON.stringify([active.key, active.msg || active.file]) : 'EMPTY';
    if (cardSig !== stageBodySig) {
      stageBodySig = cardSig;
      bodyEl.innerHTML = renderStageCard(active);
    }
    const stripHtml = items.slice(-10).reverse().map((x) =>
      `<button class="stage-pill${active && active.key === x.key ? ' on' : ''}" data-act="stage-select" data-stage-key="${esc(x.key)}" title="${esc(x.title)}">${esc(x.label)}</button>`
    ).join('');
    if (stripHtml !== stageStripSig) {
      stageStripSig = stripHtml;
      stripEl.innerHTML = stripHtml;
    }
  }

  // ------------------------------------------------------------------ 同步
  function apply(payload) {
    if (!payload || !payload.type) return;
    if (payload.type === 'full') {
      const incoming = new Set((payload.messages || []).map((m) => m.id));
      if (state.order.some((id) => !incoming.has(id)) || payload.messages.length < state.order.length) {
        state.msgs.clear();
        state.order = [];
        chat.innerHTML = '';
      }
    }
    for (const m of payload.messages || []) {
      if (!state.msgs.has(m.id)) state.order.push(m.id);
      state.msgs.set(m.id, m);
    }
    state.version = payload.version;
    if (payload.meta) {
      const prevModels = state.meta.models;
      const prevDemo = state.meta.demo_script;
      state.meta = payload.meta;
      if (!state.meta.models && prevModels) state.meta.models = prevModels;
      if (!state.meta.demo_script && prevDemo) state.meta.demo_script = prevDemo;
      renderMeta();
    }
    renderMessages(payload.type === 'full' ? null : (payload.messages || []).map((m) => m.id));
    updateStagePane();
    if (window.XZSidebar) { try { window.XZSidebar.update(state, payload); } catch (e) { console.warn(e); } }
  }
  let esRef = null;
  function connectSSE() {
    const es = new EventSource(`/api/events?token=${encodeURIComponent(TOKEN)}&since=${state.version}`);
    esRef = es;
    es.onmessage = (ev) => { try { apply(JSON.parse(ev.data)); } catch (e) { console.warn(e); } };
    es.onerror = () => { es.close(); setTimeout(connectSSE, 2500); };
  }
  async function pollIfNeeded() {
    if (esRef && esRef.readyState === 1) return;
    const st = await api('/api/state');
    if (st && st.type) apply(st);
  }

  // ------------------------------------------------------------------ 消息操作 & 重造
  document.addEventListener('toggle', (e) => {
    const d = e.target;
    if (d && d.dataset && d.dataset.key) openState[d.dataset.key] = d.open;
  }, true);

  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); } catch (_err) {
      const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
    }
    toast('已复制到剪贴板');
  }

  document.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const row = btn.closest('.msg-row');
    const id = row ? row.id.replace('row-', '') : (btn.dataset.msgId || '');
    const m = state.msgs.get(id);
    const path = btn.dataset.path;
    const contactEl = row ? row.querySelector('select[data-role=contact]') : null;
    const contact = contactEl ? contactEl.value : '我的邮箱';
    switch (btn.dataset.act) {
      case 'pin-stage': {
        if (id) {
          pinnedStageKey = 'msg:' + id;
          applyShowcase(true, true);
          updateStagePane();
          toast('已固定到右侧成果舞台');
        }
        break;
      }
      case 'stage-select': {
        pinnedStageKey = btn.dataset.stageKey || '';
        updateStagePane();
        break;
      }
      case 'open': {
        const r = await api('/api/open-file', { target: path });
        if (!r.ok) toast(r.message || '打开失败');
        break;
      }
      case 'zoom': window.open(fileUrl(path, id), '_blank'); break;
      case 'pdf': toast('正在转换为 PDF…'); tool('convert_to_pdf', { file_keyword: path }); break;
      case 'mail-file':
        if (!(state.meta.contacts || []).length) { toast('请先在左下角设置中心填写邮箱通讯录'); break; }
        toast(`正在发送到${contact}…`); tool('send_email', { to_alias: contact, attachment: path }); break;
      case 'copy': copyText(m ? (m.text || '') : ''); break;
      case 'quote': {
        if (!m) break;
        const inp = $('taskInput');
        inp.value = m.text || '';
        inp.focus();
        toast('已填入下方输入框，可修改后重发');
        break;
      }
      case 'speak': {
        if (!m || !m.text) break;
        const r = await api('/api/tts/test', { text: m.text.slice(0, 180) });
        toast(r.ok ? '正在电脑播报…' : (r.message || '语音播报不可用'));
        break;
      }
      case 'edit-regen':
      case 'switch-regen': {
        if (!m) break;
        editingMsgId = m.id;
        upsertRow(m);
        const inp = document.getElementById('regenInput-' + m.id);
        if (inp) inp.focus();
        break;
      }
      case 'cancel-regen': {
        editingMsgId = null;
        if (m) upsertRow(m);
        break;
      }
      case 'confirm-regen': {
        if (!m) break;
        const newText = (document.getElementById('regenInput-' + m.id) || {}).value || '';
        const newModel = (document.getElementById('regenModel-' + m.id) || {}).value || '';
        editingMsgId = null;
        toast('正在保存旧分支并重新生成…');
        const r = await api('/api/chat/regenerate', { id: m.id, text: newText, preferred_model: newModel });
        if (!r.ok) toast(r.message || '重造失败');
        break;
      }
      case 'retry-turn': {
        const targetId = btn.dataset.target || id;
        toast('正在重跑这一轮（旧分支已自动存档）…');
        const r = await api('/api/chat/regenerate', { id: targetId });
        if (!r.ok) toast(r.message || '重跑失败');
        break;
      }
      case 'send-draft': {
        if (!m) break;
        const body = String(m.text || '').replace(/^\s*(?:#+\s*)?(?:\*\*)?(?:邮件)?主题(?:\*\*)?\s*[:：].*\n?/, '').trim();
        toast(`正在发送到${contact}…`);
        tool('send_email', { to_alias: contact, subject: (m.extra || {}).subject || '', body });
        break;
      }
    }
  });

  // ------------------------------------------------------------------ 快捷键与主操作
  document.addEventListener('keydown', (e) => {
    if (e.ctrlKey && e.altKey && e.key === 'F9') {
      e.preventDefault();
      api('/api/emergency', {});
    }
  });

  window.sendTask = async function () {
    const input = $('taskInput');
    const txt = input.value.trim();
    if (!txt) return;
    input.value = '';
    const sel = $('modelSelect').value;
    scrollToBottom(true);
    const r = await api('/api/send', { task: txt, preferred_model: sel === '自动匹配' ? '' : sel });
    if (r && r.message) toast(r.message.slice(0, 60));
  };
  window.onModelSelectChange = (val) => api('/api/switch-model', { model_name: val });
  window.stopTask = () => api('/api/stop', {});
  window.triggerEmergency = () => api('/api/emergency', {});
  window.generateBattleReport = () => {
    applyShowcase(true, false);
    toast('正在汇总生成本次任务执行战报…');
    tool('get_latest_delivery_summary', { generate_report: true });
  };
  window.openTarget = (t) => api('/api/open-file', { target: t });
  window.fillPrompt = (t) => { const i = $('taskInput'); i.value = t; i.focus(); };
  window.musicCmd = (a) => tool('control_music', { action: a });
  window.musicToggle = () => tool('control_music', { action: (state.meta.music || {}).state === 'playing' ? 'pause' : 'resume' });
  window.cycleActiveUser = async () => {
    const users = state.meta.users || [];
    if (users.length < 2) { toast('可在左下角设置中心新增多个用户'); return; }
    const curId = (state.meta.active_user || {}).id;
    const idx = users.findIndex((u) => u.id === curId);
    const next = users[(idx + 1) % users.length];
    const r = await api('/api/users/active', { id: next.id });
    if (r && r.ok) toast(`已切换当前说话人：${next.name}`);
  };
  window.showSerialRaw = async function () {
    $('serialOverlay').classList.add('show');
    const r = await api('/api/serial-raw?n=80');
    const st = r.status || {};
    $('serialSummary').textContent = st.connected
      ? `已连接 ${st.port} · 识别对话 ${st.chat_lines || 0} 句 · 最近一行 ${st.last_line_ago == null ? '—' : st.last_line_ago + ' 秒前'}`
      : `未连接：${st.error || '未检测到盒子'}`;
    $('serialRaw').textContent = (r.lines && r.lines.length) ? r.lines.join('\n') : '（还没有收到任何串口输出）';
    const pre = $('serialRaw'); pre.scrollTop = pre.scrollHeight;
  };
  $('taskInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); window.sendTask(); }
  });

  // ------------------------------------------------------------------ 设置中心逻辑
  let settingsCache = null;
  document.getElementById('setTabs').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-tab]');
    if (!b) return;
    document.querySelectorAll('#setTabs button').forEach((x) => x.classList.toggle('on', x === b));
    document.querySelectorAll('#setBody .set-pane').forEach((x) => x.classList.toggle('on', x.dataset.pane === b.dataset.tab));
  });

  function renderUsersEditor(users) {
    $('usersEditor').innerHTML = (users || []).map((u, idx) => `<div class="dyn-row" data-idx="${idx}">
      <input data-f="id" value="${esc(u.id || '')}" placeholder="ID如user1" style="max-width:86px">
      <input data-f="name" value="${esc(u.name || '')}" placeholder="显示名如 队员1（硬件与总控调度）">
      <input data-f="voice_tag" value="${esc(u.voice_tag || '')}" placeholder="音色备注">
      <button type="button" class="act-btn" onclick="this.parentElement.remove()">删</button>
    </div>`).join('');
  }
  window.addUserRow = () => {
    const div = document.createElement('div');
    div.className = 'dyn-row';
    div.innerHTML = `<input data-f="id" value="user${document.querySelectorAll('#usersEditor .dyn-row').length + 1}" style="max-width:86px">
      <input data-f="name" value="" placeholder="显示名"><input data-f="voice_tag" value="自定义角色" placeholder="音色备注">
      <button type="button" class="act-btn" onclick="this.parentElement.remove()">删</button>`;
    $('usersEditor').appendChild(div);
  };
  function renderContactsEditor(contacts) {
    $('contactsEditor').innerHTML = Object.entries(contacts || {}).map(([k, v]) => `<div class="dyn-row">
      <input data-f="k" value="${esc(k)}" placeholder="称呼（如 我的邮箱）" style="max-width:140px">
      <input data-f="v" value="${esc(v)}" placeholder="邮箱地址">
      <button type="button" class="act-btn" onclick="this.parentElement.remove()">删</button>
    </div>`).join('');
  }
  window.addContactRow = () => {
    const div = document.createElement('div');
    div.className = 'dyn-row';
    div.innerHTML = `<input data-f="k" value="" placeholder="称呼" style="max-width:140px"><input data-f="v" value="" placeholder="邮箱地址"><button type="button" class="act-btn" onclick="this.parentElement.remove()">删</button>`;
    $('contactsEditor').appendChild(div);
  };

  window.openSettings = async () => {
    $('settingsOverlay').classList.add('show');
    const r = await api('/api/settings');
    if (!r || !r.ok) { toast('读取设置失败'); return; }
    settingsCache = r;
    const cfg = r.config || {};
    applyTheme(localStorage.getItem('xzTheme') || 'light');
    renderUsersEditor((cfg.users || {}).list || []);

    const tts = cfg.tts || {};
    $('setTtsOn').checked = tts.enabled !== false && cfg.tts_announce !== false;
    const vs = r.sapi_voices || [];
    $('setTtsVoice').innerHTML = `<option value="">自动匹配中文语音</option>` + vs.map((v) => `<option value="${esc(v.id)}">${esc(v.name)}${v.zh ? ' [中文]' : ''}</option>`).join('');
    $('setTtsVoice').value = tts.voice || '';
    $('setTtsRate').value = String(tts.rate || 0); $('rateVal').textContent = String(tts.rate || 0);
    $('setTtsVol').value = String(tts.volume !== undefined ? tts.volume : 100); $('volVal').textContent = $('setTtsVol').value;

    const models = cfg.models || [];
    $('setLockedModel').innerHTML = `<option value="">自动匹配（按任务加权智能路由）</option>` + models.map((m) => `<option value="${esc(m.id)}">${esc(m.display || m.id)}</option>`).join('');
    $('setLockedModel').value = cfg.locked_startup_model || '';
    const ca = cfg.catch_all || {};
    $('setWaitSec').value = String(ca.wait_seconds || 6);
    $('setTimeoutSec').value = String(ca.timeout_seconds || 300);

    const ser = cfg.serial || {};
    $('setSerialOn').checked = ser.enabled !== false;
    const cp = r.com_ports || { ports: [], espressif: [] };
    const portOpts = [`<option value="auto">自动识别 ESP32-S3（推荐）</option>`].concat((cp.ports || []).map((p) => `<option value="${esc(p)}">${esc(p)}${(cp.espressif || []).includes(p) ? ' (ESP32-S3)' : ''}</option>`));
    $('setSerialPort').innerHTML = portOpts.join('');
    $('setSerialPort').value = ser.port || 'auto';
    $('setUseProxy').checked = !!cfg.use_system_proxy;
    $('setEndpoint').value = cfg.mcp_endpoint || '';

    const em = cfg.email || {};
    $('setSmtpHost').value = em.smtp_host || 'smtp.qq.com';
    $('setSmtpPort').value = String(em.smtp_port || 465);
    $('setMailSender').value = em.sender || '';
    $('setMailCode').value = em.auth_code || '';
    renderContactsEditor(em.contacts || {});

    $('setSitesText').value = (cfg.site_aliases || []).map((s) => `${(s.names || []).join(',')} | ${s.url || ''}${s.search_url ? ' | ' + s.search_url : ''}`).join('\n');
    $('setAppsText').value = (cfg.app_aliases || []).map((a) => `${(a.names || []).join(',')} | ${a.cmd || ''}`).join('\n');
  };
  window.closeSettings = () => $('settingsOverlay').classList.remove('show');

  window.saveSettings = async () => {
    const users = [];
    document.querySelectorAll('#usersEditor .dyn-row').forEach((row) => {
      const id = row.querySelector('[data-f=id]').value.trim();
      const name = row.querySelector('[data-f=name]').value.trim();
      const voice_tag = row.querySelector('[data-f=voice_tag]').value.trim();
      if (id && name) users.push({ id, name, voice_tag: voice_tag || '自定义音色', color: '#2563eb' });
    });
    const contacts = {};
    document.querySelectorAll('#contactsEditor .dyn-row').forEach((row) => {
      const k = row.querySelector('[data-f=k]').value.trim();
      const v = row.querySelector('[data-f=v]').value.trim();
      if (k) contacts[k] = v;
    });
    const site_aliases = $('setSitesText').value.split('\n').map((ln) => ln.trim()).filter(Boolean).map((ln) => {
      const parts = ln.split('|').map((x) => x.trim());
      const obj = { names: parts[0].split(/[,，]/).map((x) => x.trim()).filter(Boolean), url: parts[1] || '' };
      if (parts[2]) obj.search_url = parts[2];
      return obj;
    }).filter((x) => x.names.length && x.url);
    const app_aliases = $('setAppsText').value.split('\n').map((ln) => ln.trim()).filter(Boolean).map((ln) => {
      const parts = ln.split('|').map((x) => x.trim());
      return { names: parts[0].split(/[,，]/).map((x) => x.trim()).filter(Boolean), cmd: parts[1] || '' };
    }).filter((x) => x.names.length && x.cmd);

    const patch = {
      mcp_endpoint: $('setEndpoint').value.trim(),
      use_system_proxy: $('setUseProxy').checked,
      locked_startup_model: $('setLockedModel').value,
      catch_all: { wait_seconds: Number($('setWaitSec').value || 6), timeout_seconds: Number($('setTimeoutSec').value || 300) },
      tts: { enabled: $('setTtsOn').checked, voice: $('setTtsVoice').value, rate: Number($('setTtsRate').value || 0), volume: Number($('setTtsVol').value || 100) },
      serial: { enabled: $('setSerialOn').checked, port: $('setSerialPort').value || 'auto' },
      email: { smtp_host: $('setSmtpHost').value.trim(), smtp_port: Number($('setSmtpPort').value || 465), sender: $('setMailSender').value.trim(), auth_code: $('setMailCode').value.trim(), contacts },
      site_aliases,
      app_aliases,
    };
    if (users.length) patch.users = { list: users, active: (state.meta.active_user || {}).id || users[0].id };
    const r = await api('/api/settings', patch);
    toast(r.ok ? '✅ 设置已保存并立即生效' : (r.message || '保存失败'));
    if (r.ok) window.closeSettings();
  };

  window.testVoice = async () => {
    const r = await api('/api/tts/test', {
      voice: $('setTtsVoice').value,
      rate: Number($('setTtsRate').value || 0),
      volume: Number($('setTtsVol').value || 100),
    });
    toast(r.message || '试听已发送');
  };
  window.reconnectSerial = async () => {
    const r = await api('/api/serial/reconnect', { enabled: $('setSerialOn').checked, port: $('setSerialPort').value });
    toast(r.ok ? '已触发串口重连' : '重连失败');
  };
  window.openXiaozhiConsole = () => window.open(state.meta.xiaozhi_console_url || 'https://xiaozhi.me', '_blank');
  window.copyLatestPrompt = async () => {
    const r = await api('/api/cloud-prompt');
    if (r && r.ok && r.text) await copyText(r.text);
    else toast('读取提示词失败');
  };
  window.doImportRoster = async () => {
    const r = await api('/api/import-roster', { names_text: $('rosterImportText').value });
    toast(r.message || (r.ok ? '已更新花名册' : '导入失败'));
  };
  window.doImportQuiz = async (reset) => {
    const r = await api('/api/import-quiz', reset ? { reset: true } : { quiz: $('quizImportText').value });
    toast(r.message || (r.ok ? '题库已更新' : '导入失败'));
  };
  window.doSanitize = async () => {
    const r = await api('/api/sanitize', {});
    toast(r.message || '已完成脱敏');
    window.closeSettings();
  };

  window.XZ = { state, api, tool, toast, fileUrl, esc, baseName, isImg, fmtSize, DEVICE_STATE, STATUS_TEXT, updateStagePane, pinStagePath: (p) => { pinnedStageKey = 'gal:' + p; applyShowcase(true, true); updateStagePane(); } };
  connectSSE();
  setInterval(pollIfNeeded, 3000);
})();
