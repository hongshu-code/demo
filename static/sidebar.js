// 左侧栏：📡实时在线 / 🖼️成果画廊 / ⏱️演示脚本 / 🎲课堂互动与平时分 / 📊今日战报 / 🗂️会话存档。依赖 app.js 暴露的 window.XZ。
(function () {
  const X = window.XZ;
  if (!X) return;
  const { api, toast, fileUrl, esc } = X;
  const $ = (id) => document.getElementById(id);
  const TOKEN = window.XZ_TOKEN;

  // ------------------------------------------------------------------ 折叠状态记忆
  document.querySelectorAll('details.side-sec').forEach((d) => {
    const k = 'xzSec_' + d.dataset.sec;
    const saved = localStorage.getItem(k);
    if (saved !== null) d.open = saved === '1';
    d.addEventListener('toggle', () => localStorage.setItem(k, d.open ? '1' : '0'));
  });

  // ------------------------------------------------------------------ 📡 实时在线
  function row(id, cls, text, title) {
    const el = $(id);
    if (!el) return;
    el.className = 'live-row ' + (cls || '') + (el.classList.contains('clickable') ? ' clickable' : '');
    el.querySelector('span').textContent = text;
    if (title) el.title = title;
  }
  function renderLive(meta) {
    const dev = meta.device || {};
    if (dev.connected) row('liveMirror', 'ok', `已连接 ${dev.port || ''} · ${dev.chat_lines || 0} 句`, '点击查看串口原始日志');
    else if (dev.enabled) row('liveMirror', 'warn', '未连接盒子（插上 USB 线）');
    else row('liveMirror', '', '已关闭');
    const ds = dev.connected ? (dev.device_state || 'unknown') : 'unknown';
    row('liveDevice', ds === 'listening' || ds === 'speaking' ? 'live' : (dev.connected ? 'ok' : ''), dev.connected ? (X.DEVICE_STATE[ds] || ds) : '—');
    const pipe = meta.pipe || {};
    row('livePipe', pipe.online ? 'ok' : (meta.offline_rehearsal ? 'warn' : 'bad'), pipe.online ? '在线（语音工具可用）' : (meta.offline_rehearsal ? '本地排练模式' : (pipe.detail || '未连接')));
    const jobs = meta.jobs || {};
    const cur = ['agent', 'assist', 'text'].map((k) => (jobs[k] || {}).current).find(Boolean);
    const queued = ['agent', 'assist', 'text'].reduce((n, k) => n + (((jobs[k] || {}).queued) || []).length, 0);
    if (meta.cli_found === false) row('liveWb', 'bad', '未检测到 CLI');
    else if (meta.cli_auth === false) row('liveWb', 'bad', '未登录 → 控制台扫码', 'WorkBuddy 命令行未登录：在小智控制台点“一键唤起扫码登录”');
    else if (cur) row('liveWb', 'live', `执行中 · ${cur.model_id || cur.kind} ${cur.progress || 15}%${queued ? ` · 排队 ${queued}` : ''}`);
    else row('liveWb', 'ok', `就绪 · 兜底 ${(meta.catch_all || []).join('→')}`);
    const net = meta.net || {};
    if (net.online === true) row('liveNet', 'ok', `在线 · ${net.ms} ms`);
    else if (net.online === false) row('liveNet', 'bad', '离线状态（本地工具可用）');
    else row('liveNet', '', '检测中');
    const fw = meta.firmware || {};
    if (fw.version) row('liveFw', 'ok', `v${fw.version}${fw.sku ? ' · ' + fw.sku : ''}`, `ESP-IDF ${fw.idf || '?'} · 编译 ${fw.built || '?'} · 读取于 ${fw.seen || '?'}`);
    else row('liveFw', '', '— 盒子开机时自动读取');
  }

  // ------------------------------------------------------------------ 🖼️ 成果画廊
  const ICONS = { '.py': '🐍', '.pdf': '📕', '.doc': '📘', '.docx': '📘', '.xls': '📗', '.xlsx': '📗', '.csv': '📗', '.ppt': '📙', '.pptx': '📙',
    '.txt': '📝', '.md': '📝', '.html': '🌐', '.mp3': '🎵', '.wav': '🎵', '.mp4': '🎬', '.zip': '🗜️' };
  let gallerySig = '';
  let galleryTimer = null;
  let galleryLast = 0;
  async function loadGallery() {
    galleryLast = Date.now();
    const r = await api('/api/gallery?n=9');
    if (!r || !r.ok) return;
    const items = r.items || [];
    X.state.galleryItems = items;
    if (X.updateStagePane) X.updateStagePane();
    const sig = JSON.stringify(items.map((i) => [i.path, i.mtime, i.size]));
    if (sig === gallerySig) return;
    gallerySig = sig;
    $('galleryCount').textContent = items.length ? `最新 ${items.length} 个` : '';
    $('gallery').innerHTML = items.length ? items.map((i) => {
      const thumb = i.image ? `<img src="${fileUrl(i.path, i.mtime)}" loading="lazy" alt="">` : `<div class="g-icon">${ICONS[i.ext] || '📄'}</div>`;
      return `<div class="g-tile" title="${esc(i.name)}（${esc(i.mtime)}）\n单击打开">
        <div class="g-thumb" data-act="${i.image ? 'zoom' : 'open'}" data-path="${esc(i.path)}">${thumb}</div>
        <div class="g-name">${esc(i.name)}</div>
        <div class="g-ops">${i.ext === '.pdf' ? '' : `<button data-act="pdf" data-path="${esc(i.path)}" title="转成 PDF">📄</button>`}<button data-act="mail-file" data-path="${esc(i.path)}" title="发到“我的邮箱”">✉️</button><button data-act="open" data-path="${esc(i.path)}" title="用电脑打开">💻</button></div>
      </div>`;
    }).join('') : '<div class="sec-empty">还没有成果，生成的文件会出现在这里</div>';
  }
  function scheduleGallery() {
    clearTimeout(galleryTimer);
    galleryTimer = setTimeout(loadGallery, Math.max(400, 2500 - (Date.now() - galleryLast)));
  }

  // ------------------------------------------------------------------ ⏱️ 演示脚本
  let demoSteps = [];
  const demoManual = new Set(JSON.parse(localStorage.getItem('xzDemoManual') || '[]'));
  const demoStartTs = () => Number(localStorage.getItem('xzDemoStart') || 0);
  function demoDone(state) {
    const start = demoStartTs();
    const done = new Set(demoManual);
    if (!start) return done;
    const toolsDone = new Set();
    let voiceChat = false;
    for (const id of state.order) {
      const m = state.msgs.get(id);
      if (!m || (m.ts || 0) * 1000 < start) continue;
      const t = (m.extra || {}).tool;
      if (t && m.status === 'done') toolsDone.add(t);
      if (m.role === 'user') voiceChat = true;
      if (m.source === 'xiaozhi' && m.kind === 'chat') voiceChat = true;
    }
    demoSteps.forEach((s, i) => {
      if (s.tool === 'chat' ? voiceChat : toolsDone.has(s.tool)) done.add(i);
    });
    return done;
  }
  function renderDemo(state) {
    const meta = state.meta || {};
    if (Array.isArray(meta.demo_script) && meta.demo_script.length) demoSteps = meta.demo_script;
    const done = demoDone(state);
    const next = demoSteps.findIndex((_, i) => !done.has(i));
    $('demoList').innerHTML = demoSteps.map((s, i) => `<li class="${done.has(i) ? 'done' : ''}${i === next && demoStartTs() ? ' next' : ''}" data-i="${i}" title="点击手动打勾/取消">
      <span class="ck">${done.has(i) ? '✅' : '⬜'}</span><span>${esc(s.label)}</span></li>`).join('');
    $('demoHint').textContent = `${done.size}/${demoSteps.length}`;
    if (!demoStartTs()) $('demoNext').innerHTML = '点“开始”后按顺序说下面的话，完成的步骤会自动打勾';
    else if (next < 0) $('demoNext').innerHTML = '🎉 全部完成！';
    else $('demoNext').innerHTML = `下一句：<b>“${esc(demoSteps[next].say)}”</b>`;
  }
  function tickClock() {
    const start = demoStartTs();
    const sec = start ? Math.floor((Date.now() - start) / 1000) : 0;
    const el = $('demoClock');
    if (!el) return;
    el.textContent = `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`;
    el.className = 'demo-clock' + (sec > 300 ? ' over' : sec > 240 ? ' warn' : '');
    $('demoStartBtn').textContent = start ? '⏱ 计时中' : '▶ 开始';
  }
  $('demoList').addEventListener('click', (e) => {
    const li = e.target.closest('li[data-i]');
    if (!li) return;
    const i = Number(li.dataset.i);
    if (demoManual.has(i)) demoManual.delete(i); else demoManual.add(i);
    localStorage.setItem('xzDemoManual', JSON.stringify([...demoManual]));
    renderDemo(X.state);
  });
  window.demoStart = () => { if (!demoStartTs()) localStorage.setItem('xzDemoStart', String(Date.now())); tickClock(); renderDemo(X.state); };
  window.demoReset = () => { localStorage.removeItem('xzDemoStart'); demoManual.clear(); localStorage.removeItem('xzDemoManual'); tickClock(); renderDemo(X.state); };

  // ------------------------------------------------------------------ 🎲 课堂互动与平时分浮层
  let classTs = null;
  let classTimer = null;
  window.classroom = async (action, value) => {
    const r = await api('/api/classroom', { action, value: value || '' });
    if (r && r.text && !/^点到了|^开始倒计时|^已随机分成|^已为|^已在大屏/.test(r.text)) toast(r.text);
  };
  window.closeClassOverlay = () => { $('classOverlay').classList.remove('show'); clearInterval(classTimer); };

  function renderLbTable(board) {
    if (!board || !board.length) return '';
    return `<table class="lb-table"><tr><th>排名</th><th>姓名</th><th>平时表现分</th><th>本轮加分</th></tr>` +
      board.map((x, i) => `<tr><td>${i === 0 ? '🥇' : i === 1 ? '🥈' : i === 2 ? '🥉' : i + 1}</td><td><b>${esc(x.name)}</b></td><td>${x.score}</td><td>${x.bonus > 0 ? '+' + x.bonus : x.bonus}</td></tr>`).join('') +
      `</table>`;
  }

  function showClass(c) {
    clearInterval(classTimer);
    const ov = $('classOverlay');
    const body = $('classBody');
    const sub = $('classSub');
    ov.classList.add('show');
    if (c.type === 'roll') {
      $('classTitle').textContent = '🎯 随机点名';
      const pool = c.pool && c.pool.length ? c.pool : c.names;
      const t0 = Date.now();
      body.className = 'class-body roll rolling';
      body.textContent = pool[Math.floor(Math.random() * pool.length)];
      sub.textContent = '正在抽取…';
      classTimer = setInterval(() => {
        if (Date.now() - t0 < 1400) {
          body.textContent = pool[Math.floor(Math.random() * pool.length)];
        } else {
          clearInterval(classTimer);
          body.className = 'class-body roll';
          body.textContent = c.names.join('　');
          sub.textContent = `名单：${c.source || '素材文件夹'} · 本轮还剩 ${c.round_left} 人 · 回答后可说“给他加5分”`;
        }
      }, 70);
    } else if (c.type === 'score') {
      $('classTitle').textContent = '⭐ 平时表现分实时记录';
      body.className = 'class-body';
      const who = c.group_label || (c.names || []).join('、');
      const sign = c.delta >= 0 ? `+${c.delta}` : `${c.delta}`;
      const totalInfo = Object.entries(c.totals || {}).slice(0, 4).map(([k, v]) => `${esc(k)}：${v}分`).join('　');
      body.innerHTML = `<div class="score-pop">${esc(who)} ${sign} 分 ⭐</div><div style="font-size:15px;font-weight:500;margin-top:8px">${totalInfo}</div>` + renderLbTable((c.leaderboard || []).slice(0, 5));
      sub.textContent = (c.excel_files && c.excel_files.length)
        ? `✅ 已同步回写 Excel：${c.excel_files.join('、')}`
        : (c.excel_locked ? '⚠️ Excel 正被办公软件占用，已暂存本地积分账本' : '✅ 已记录到本地平时分账本');
    } else if (c.type === 'leaderboard') {
      $('classTitle').textContent = '🏆 班级平时分实时排行榜';
      body.className = 'class-body';
      body.innerHTML = renderLbTable(c.leaderboard || []);
      sub.textContent = `来源：${c.source || '实训考核表'} · 共 ${c.total_students || ''} 名学生`;
    } else if (c.type === 'timer' || c.type === 'timer_done') {
      $('classTitle').textContent = '⏲️ 实训倒计时';
      body.className = 'class-body timer';
      sub.textContent = `共 ${Math.round(c.seconds / 60 * 10) / 10} 分钟 · 对小智说“取消倒计时”可停止`;
      const draw = () => {
        const left = c.type === 'timer_done' ? 0 : Math.max(0, Math.ceil(c.end_ts - Date.now() / 1000));
        if (left <= 0) {
          body.textContent = '⏰ 时间到！';
          body.className = 'class-body timer ring';
          clearInterval(classTimer);
          return;
        }
        body.textContent = `${String(Math.floor(left / 60)).padStart(2, '0')}:${String(left % 60).padStart(2, '0')}`;
        body.className = 'class-body timer' + (left <= 10 ? ' urgent' : '');
      };
      draw();
      classTimer = setInterval(draw, 250);
    } else if (c.type === 'groups') {
      $('classTitle').textContent = `👥 随机分成 ${c.groups.length} 组`;
      body.className = 'class-body groups';
      body.innerHTML = c.groups.map((g, i) => `<div class="grp"><b>第 ${i + 1} 组</b>${g.map(esc).join('<br>')}</div>`).join('');
      sub.textContent = `名单：${c.source || '素材文件夹'} · 可说“第2组加3分”记录小组表现`;
    }
  }
  function handleClassroom(c) {
    c = c || {};
    if (classTs === null) {
      classTs = c.ts || 0;
      if (c.type === 'timer' && c.end_ts * 1000 > Date.now()) showClass(c);
      return;
    }
    if (!c.type) {
      if ($('classTitle').textContent.includes('倒计时')) window.closeClassOverlay();
      classTs = 0;
      return;
    }
    if ((c.ts || 0) > classTs) { classTs = c.ts; showClass(c); }
  }

  // ------------------------------------------------------------------ 📊 今日战报
  const MODEL_COLORS = ['#60a5fa', '#a78bfa', '#34d399', '#fbbf24', '#f87171'];
  function renderStats(st) {
    if (!st) return;
    $('stCalls').textContent = st.calls || 0;
    $('stFiles').textContent = st.files || 0;
    $('stMinutes').textContent = Math.round(st.minutes || 0);
    const share = (st.model_share || []).slice(0, 4);
    $('modelBars').innerHTML = share.length
      ? share.map((m, i) => `<div class="mbar"><span class="mname">${esc(m.id)}</span><span class="mtrack"><i style="width:${m.pct}%;background:${MODEL_COLORS[i]}"></i></span><span class="mpct">${m.pct}%</span></div>`).join('')
      : '<div class="sec-empty">今天还没调用模型</div>';
  }

  // ------------------------------------------------------------------ 🗂️ 会话存档（事件委托，防单引号注入）
  async function loadArchives() {
    const r = await api('/api/archives?n=8');
    const list = (r && r.archives) || [];
    $('archiveList').innerHTML = list.length ? list.map((a) => `<div class="arc" title="${esc(a.title)}">
      <div class="arc-main"><div class="arc-title">${a.auto ? '🤖 ' : ''}${esc(a.title)}</div><div class="arc-sub">${esc(a.time)} · ${a.count} 条</div></div>
      <button title="恢复这份存档（当前会话会先自动存档）" data-arc-act="restore" data-arc-id="${esc(a.id)}">↩</button>
      <button title="查看 / 导出 Markdown" data-arc-act="export" data-arc-id="${esc(a.id)}">📄</button></div>`).join('')
      : '<div class="sec-empty">暂无存档</div>';
  }
  $('archiveList').addEventListener('click', async (e) => {
    const btn = e.target.closest('button[data-arc-act]');
    if (!btn) return;
    const id = btn.dataset.arcId;
    if (btn.dataset.arcAct === 'restore') {
      const r = await api('/api/archive/restore', { id });
      toast(r && r.ok ? `已恢复：${r.title}${r.saved_current ? '（刚才的会话已自动存档）' : ''}` : '恢复失败');
      loadArchives();
    } else if (btn.dataset.arcAct === 'export') {
      window.open(`/api/archive/export?id=${encodeURIComponent(id)}&token=${encodeURIComponent(TOKEN)}`, '_blank');
    }
  });

  window.archiveNow = async () => {
    const r = await api('/api/archive', {});
    if (r && r.archived) toast(`已存档：${r.archived.title}（${r.archived.count} 条），已开启新会话`);
    else toast('当前会话是空的，不需要存档');
    loadArchives();
  };

  // ------------------------------------------------------------------ 入口
  let lastFiles = -1;
  let lastJobsSig = '';
  window.XZSidebar = {
    update(state, payload) {
      const meta = state.meta || {};
      renderLive(meta);
      renderStats(meta.stats);
      renderDemo(state);
      handleClassroom(meta.classroom);
      const st = meta.stats || {};
      const jobsSig = JSON.stringify(['agent', 'assist', 'text'].map((k) => ((meta.jobs || {})[k] || {}).last && ((meta.jobs || {})[k] || {}).last.id));
      if (st.files !== lastFiles || jobsSig !== lastJobsSig || (payload && payload.messages && payload.messages.some((m) => (m.files || []).length))) {
        lastFiles = st.files;
        lastJobsSig = jobsSig;
        scheduleGallery();
      }
      if (payload && payload.type === 'full') loadArchives();
    },
  };
  setInterval(tickClock, 1000);
  setInterval(loadArchives, 60000);
  setInterval(loadGallery, 30000);
  tickClock();
  loadArchives();
  loadGallery();
})();
