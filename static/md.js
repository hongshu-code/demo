// 极简离线 Markdown 渲染器（标题、列表、粗体、斜体、行内代码、代码块、表格、引用、分隔线）。先转义再排版，杜绝注入。
(function () {
  function esc(s) {
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }
  function inline(s) {
    s = esc(s);
    s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
    s = s.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
    s = s.replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<i>$2</i>');
    return s;
  }
  function render(md) {
    const lines = String(md || '').replace(/\r/g, '').split('\n');
    const out = [];
    let list = null, inCode = false, code = [], table = [], para = [];
    const flushPara = () => { if (para.length) { out.push('<p>' + para.map(inline).join('<br>') + '</p>'); para = []; } };
    const flushList = () => { if (list) { out.push('</' + list + '>'); list = null; } };
    const flushTable = () => {
      if (!table.length) return;
      const rows = table.filter(r => !r.every(c => /^\s*:?-{2,}:?\s*$/.test(c)));
      out.push('<table>' + rows.map((r, i) => '<tr>' + r.map(c => (i === 0 ? '<th>' : '<td>') + inline(c.trim()) + (i === 0 ? '</th>' : '</td>')).join('') + '</tr>').join('') + '</table>');
      table = [];
    };
    for (const raw of lines) {
      const line = raw.replace(/\s+$/, '');
      if (/^```/.test(line)) {
        if (inCode) { out.push('<pre><code>' + esc(code.join('\n')) + '</code></pre>'); code = []; inCode = false; }
        else { flushPara(); flushList(); flushTable(); inCode = true; }
        continue;
      }
      if (inCode) { code.push(raw); continue; }
      const t = line.trim();
      if (/^\|.*\|$/.test(t)) { flushPara(); flushList(); table.push(t.slice(1, -1).split('|')); continue; }
      flushTable();
      let m;
      if (!t) { flushPara(); flushList(); continue; }
      if ((m = t.match(/^(#{1,6})\s+(.*)$/))) { flushPara(); flushList(); const lv = Math.min(m[1].length, 3); out.push(`<h${lv}>${inline(m[2])}</h${lv}>`); continue; }
      if (/^(-{3,}|\*{3,})$/.test(t)) { flushPara(); flushList(); out.push('<hr>'); continue; }
      if ((m = t.match(/^>\s?(.*)$/))) { flushPara(); flushList(); out.push('<blockquote>' + inline(m[1]) + '</blockquote>'); continue; }
      if ((m = t.match(/^([-*+]|\d+[.)、])\s+(.*)$/))) {
        flushPara();
        const tag = /^\d/.test(m[1]) ? 'ol' : 'ul';
        if (list !== tag) { flushList(); out.push('<' + tag + '>'); list = tag; }
        out.push('<li>' + inline(m[2]) + '</li>');
        continue;
      }
      flushList();
      para.push(t);
    }
    if (inCode) out.push('<pre><code>' + esc(code.join('\n')) + '</code></pre>');
    flushPara(); flushList(); flushTable();
    return out.join('\n');
  }
  window.renderMarkdown = render;
  window.escapeHtml = esc;
})();
