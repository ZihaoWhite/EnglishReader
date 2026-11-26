/* =========================================================================
 * EnglishReader — Highlighter Engine（Milestone 2，PLAN.md 3.3）
 *
 * 划词三色高亮的选区捕获与 DOM 挂载，纯原生 JS，零依赖。
 *
 * 核心设计（抗漂移）：
 * 1. 捕获：mouseup 时通过 TreeWalker 把选区起止点换算为
 *    「段落纯文本」中的字符偏移 [start_offset, end_offset]，
 *    并截取前后 15 字符 context_prefix / context_suffix；
 * 2. 渲染：每次都从段落权威文本（应用状态 paragraphs[i].text）整段重建，
 *    按 start_offset 倒序吸收高亮记录、裁剪重叠区间后重建文本节点与
 *    <mark>，因此多次渲染/刷新后 DOM 结构永远确定、不错位；
 * 3. 校准：渲染前若 text.slice(start, end) !== selected_text，
 *    依次尝试「前缀+选区+后缀」整体匹配 → 就近 fuzzy 匹配，
 *    全部失败则跳过该条记录（绝不错标到别的词上）。
 *
 * M8 智能段落吸附（桌面绝杀重构）：
 * - closestParagraph 失败时自动「向上 → 相邻兄弟（含子树）→ 视觉最近段落」
 *   逐级吸附（几何距离择优），双语译文兄弟节点 / 段间行隙 / WKWebView
 *   合成选区均不再导致 capture 失败；
 * - 吸附后以「权威段落文本」做文本匹配定位（精确 → 空白归一 → 首见片段），
 *   选区尾部带入的中文译文自动截除，英文部分照常可标注。
 * ========================================================================= */

'use strict';

const Highlighter = (() => {
  const CONTEXT_CHARS = 15;

  // 由 app.js 注入的配置
  let config = {
    getParagraphText: () => '',                                       // (index) => 权威段落文本
    getParagraphEl: () => null,                                       // (index) => 段落 DOM 元素
  };

  function configure(options) {
    Object.assign(config, options);
  }

  // ------------------------------------------------------------------
  // 偏移量计算
  // ------------------------------------------------------------------
  function closestParagraph(node) {
    let cur = node.nodeType === Node.TEXT_NODE ? node.parentNode : node;
    while (cur && cur !== document.body) {
      if (cur.getAttribute && cur.getAttribute('data-paragraph-index') !== null) return cur;
      cur = cur.parentNode;
    }
    return null;
  }

  // ------------------------------------------------------------------
  // M8 智能段落吸附：选区节点自身/祖先没有 data-paragraph-index 时
  // （双语译文兄弟节点 / 段间行隙 / 容器节点 / WKWebView 合成选区），
  // 依次尝试「祖先链各层级的兄弟（前/后）」→「视觉最近段落」，
  // 并以几何距离择优，确保 capture 永不因吸附失败而中断。
  // ------------------------------------------------------------------
  function snapToParagraph(node) {
    const direct = closestParagraph(node);
    if (direct) return direct;

    const isElement = (n) => n && n.nodeType === Node.ELEMENT_NODE;
    const findAnchorIn = (n) => {
      if (!isElement(n)) return null;
      if (n.hasAttribute && n.hasAttribute('data-paragraph-index')) return n;
      return n.querySelector ? n.querySelector('[data-paragraph-index]') : null;
    };
    const rectOf = (el) => {
      try { return el.getBoundingClientRect(); } catch (_) { return null; }
    };

    let cur = node.nodeType === Node.TEXT_NODE ? node.parentNode : node;
    const nodeRect = isElement(cur) ? rectOf(cur) : null;
    const centerY = nodeRect ? (nodeRect.top + nodeRect.bottom) / 2 : null;

    let depth = 0;
    while (cur && cur !== document.body && depth < 6) {
      // 收集本层前后兄弟（含其子树）中的全部段落锚点
      const candidates = [];
      for (let s = cur.previousSibling; s; s = s.previousSibling) {
        const hit = findAnchorIn(s);
        if (hit) candidates.push(hit);
      }
      for (let s = cur.nextSibling; s; s = s.nextSibling) {
        const hit = findAnchorIn(s);
        if (hit) candidates.push(hit);
      }
      if (candidates.length > 0) {
        if (centerY == null) return candidates[0];
        let best = null, bestDist = Infinity;
        for (const cand of candidates) {
          const cr = rectOf(cand);
          const cy = cr ? (cr.top + cr.bottom) / 2 : 0;
          const dist = Math.abs(cy - centerY);
          if (dist < bestDist) { bestDist = dist; best = cand; }
        }
        return best;
      }
      cur = cur.parentNode;
      depth += 1;
    }

    // 终极兜底：全篇取与节点垂直距离最近的段落（行隙选区也能吸附）
    if (centerY != null) {
      let best = null, bestDist = Infinity;
      document.querySelectorAll('[data-paragraph-index]').forEach((cand) => {
        const cr = rectOf(cand);
        if (!cr) return;
        const dist = Math.abs((cr.top + cr.bottom) / 2 - centerY);
        if (dist < bestDist) { bestDist = dist; best = cand; }
      });
      return best;
    }
    return null;
  }

  // ------------------------------------------------------------------
  // M8 文本定位：以权威段落文本为锚，把选区文本映射回字符偏移。
  // 精确命中 → 空白归一命中（跨 mark / 软换行）→ 首个同名片段。
  // ------------------------------------------------------------------
  function normalizeWithMap(text) {
    const map = [];
    let out = '';
    let lastSpace = false;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (/\s/.test(ch)) {
        if (!lastSpace) { out += ' '; map.push(i); lastSpace = true; }
      } else {
        out += ch; map.push(i); lastSpace = false;
      }
    }
    return { text: out, map };
  }

  function locateText(paragraphText, selected) {
    const text = (selected || '').trim();
    if (!text) return null;
    // 1. 精确命中
    let idx = paragraphText.indexOf(text);
    if (idx >= 0) return { start: idx, end: idx + text.length };
    // 2. 空白归一命中（选区含换行 / 连续空白时索引仍可回映射）
    const normPara = normalizeWithMap(paragraphText);
    const normSel = normalizeWithMap(text);
    if (normSel.text) {
      idx = normPara.text.indexOf(normSel.text);
      if (idx >= 0) {
        const start = normPara.map[idx];
        const endChar = normPara.map[idx + normSel.text.length - 1];
        return { start, end: endChar + 1 };
      }
    }
    // 3. 首个同名片段（重复词取首见；渲染期 resolveRange 仍会做就近校准）
    let pos = paragraphText.indexOf(text);
    if (pos >= 0) return { start: pos, end: pos + text.length };
    return null;
  }

  function buildCapture(paragraphIndex, paragraphText, start, end, range) {
    let rect = null;
    try { rect = range ? range.getBoundingClientRect() : null; } catch (_) { rect = null; }
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      const el = config.getParagraphEl(paragraphIndex);
      rect = el ? el.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
    }
    return {
      paragraph_index: paragraphIndex,
      start_offset: start,
      end_offset: end,
      selected_text: paragraphText.slice(start, end),
      context_prefix: paragraphText.slice(Math.max(0, start - CONTEXT_CHARS), start),
      context_suffix: paragraphText.slice(end, end + CONTEXT_CHARS),
      rect,
    };
  }

  /** 计算node+offsetInNode在段落拼接纯文本中的偏移。 */
  function getTextOffset(paragraphEl, node, offsetInNode) {
    const walker = document.createTreeWalker(paragraphEl, NodeFilter.SHOW_TEXT, null);
    let total = 0;
    let current;
    while ((current = walker.nextNode())) {
      if (current === node) return total + offsetInNode;
      total += current.textContent.length;
    }
    return -1;
  }

  /**
   * 从当前 window.getSelection() 捕获选区（M8 智能吸附版）。
   * 返回：
   *   null                                —— 无法定位（上层仍会弹出工具条，
   *                                          即时翻译与直录生词不受影响）
   *   { error: 'cross-paragraph' }        —— 选区明确跨段落，提示用户
   *   { paragraph_index, start_offset, end_offset,
   *     selected_text, context_prefix, context_suffix, rect }
   *
   * 双通道定位：
   *   A. 选区节点就在段落 DOM 内 → TreeWalker 精确偏移（原有路径）；
   *   B. 吸附命中但节点在段外（译文兄弟节点 / 行隙 / WKWebView 合成选区）
   *      → 以权威段落文本做文本匹配（精确 → 空白归一 → 首个同名片段），
   *        选区尾部带入的中文译文自动截除，保证英文部分可标注。
   */
  function capture() {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return null;

    // 防御：选区锚点可能刚被 Alpine 重渲染分离（getRangeAt / attr 读取抛异常），
    // 此类异常静默降级为"无有效选区"，绝不阻塞工具条的其它触发通道
    let range;
    try {
      range = sel.getRangeAt(0);
    } catch (_) {
      return null;
    }

    // M8 智能段落吸附：先走祖先链，失败再走兄弟链 / 几何最近
    const startPara = closestParagraph(range.startContainer) || snapToParagraph(range.startContainer);
    if (!startPara) return null;
    const endPara = closestParagraph(range.endContainer) || snapToParagraph(range.endContainer);
    if (endPara && startPara !== endPara) return { error: 'cross-paragraph' };

    const paragraphIndex = parseInt(startPara.getAttribute('data-paragraph-index'), 10);
    if (Number.isNaN(paragraphIndex)) return null;

    // 以应用状态中的权威段落文本为准（与后端存储一致）
    const paragraphText = config.getParagraphText(paragraphIndex) || '';
    if (!paragraphText) return null;

    const selected = sel.toString();

    // ---- 路径 A：选区节点在段内 → TreeWalker 精确偏移 ----
    const startOffset = getTextOffset(startPara, range.startContainer, range.startOffset);
    const endOffset = getTextOffset(startPara, range.endContainer, range.endOffset);
    if (startOffset >= 0 && endOffset > startOffset
        && endOffset <= paragraphText.length
        && paragraphText.slice(startOffset, endOffset) === selected) {
      return buildCapture(paragraphIndex, paragraphText, startOffset, endOffset, range);
    }

    // ---- 路径 B：吸附 / 跨节点失配 → 权威文本匹配定位 ----
    let probe = selected;
    const hanIdx = probe.search(/[\u4e00-\u9fff]/);
    if (hanIdx > 0) probe = probe.slice(0, hanIdx);   // 尾部带入中文译文：截取英文部分
    const located = locateText(paragraphText, probe);
    if (located) {
      return buildCapture(paragraphIndex, paragraphText, located.start, located.end, range);
    }

    // 路径 B 失败（选区可能是纯译文 / 标题等非段落文本）
    return null;
  }

  // ------------------------------------------------------------------
  // 抗漂移校准
  // ------------------------------------------------------------------
  /** 将存储的锚点校准到当前段落文本；失败返回 null。 */
  function resolveRange(annotation, paragraphText) {
    const { start_offset: start, end_offset: end, selected_text: selected } = annotation;
    if (!selected) return null;

    // 1. 精确命中
    if (start >= 0 && end <= paragraphText.length && start < end
        && paragraphText.slice(start, end) === selected) {
      return { start, end };
    }

    // 2. 前缀 + 选区 + 后缀 整体模糊校准
    const withContext = (annotation.context_prefix || '') + selected + (annotation.context_suffix || '');
    const ctxIdx = paragraphText.indexOf(withContext);
    if (ctxIdx >= 0) {
      const s = ctxIdx + (annotation.context_prefix || '').length;
      return { start: s, end: s + selected.length };
    }

    // 3. 就近匹配同名片段（取距原 start 最近者）
    let pos = -1;
    let best = null;
    while ((pos = paragraphText.indexOf(selected, pos + 1)) !== -1) {
      const dist = Math.abs(pos - start);
      if (!best || dist < best.dist) best = { start: pos, end: pos + selected.length, dist };
    }
    return best;
  }

  // ------------------------------------------------------------------
  // 段落 DOM 渲染
  // ------------------------------------------------------------------
  /**
   * 重建单个段落的高亮 DOM：
   * 按 start_offset 倒序吸收记录并裁剪重叠（起点靠后者优先保留），
   * 再升序重建 文本节点 + <mark> 片段。
   */
  function renderParagraph(paragraphEl, paragraphText, annotations) {
    if (!paragraphEl) return;

    // 校准并收集有效区间
    const ranges = [];
    for (const a of annotations) {
      const r = resolveRange(a, paragraphText);
      if (r) ranges.push({ start: r.start, end: r.end, id: a.id, type: a.highlight_type });
    }

    // 倒序裁剪重叠区间
    ranges.sort((x, y) => y.start - x.start);
    let cursor = paragraphText.length;
    const accepted = [];
    for (const r of ranges) {
      const end = Math.min(r.end, cursor);
      if (r.start >= end) continue;
      accepted.push({ ...r, end });
      cursor = r.start;
    }
    accepted.sort((x, y) => x.start - y.start);

    // 升序重建 DOM
    const fragment = document.createDocumentFragment();
    let pos = 0;
    for (const r of accepted) {
      if (r.start > pos) fragment.appendChild(document.createTextNode(paragraphText.slice(pos, r.start)));
      const mark = document.createElement('mark');
      mark.className = 'hl-' + r.type;
      mark.setAttribute('data-annotation-id', String(r.id));
      mark.textContent = paragraphText.slice(r.start, r.end);
      fragment.appendChild(mark);
      pos = r.end;
    }
    if (pos < paragraphText.length) {
      fragment.appendChild(document.createTextNode(paragraphText.slice(pos)));
    }

    paragraphEl.textContent = '';
    paragraphEl.appendChild(fragment);
  }

  /**
   * 渲染整篇文章的高亮（文章打开 / 刷新后调用）。
   * annotations 会被按 paragraph_index 分组，逐段重建。
   */
  function renderAll(paragraphs, annotations) {
    const byParagraph = new Map();
    for (const a of annotations || []) {
      if (!byParagraph.has(a.paragraph_index)) byParagraph.set(a.paragraph_index, []);
      byParagraph.get(a.paragraph_index).push(a);
    }
    paragraphs.forEach((p) => {
      const el = config.getParagraphEl(p.index);
      if (!el) return;
      const list = byParagraph.get(p.index) || [];
      if (list.length === 0) {
        // 无高亮：确保还原为纯文本（清除旧 mark）
        if (el.querySelector('mark')) {
          el.textContent = config.getParagraphText(p.index);
        }
        return;
      }
      renderParagraph(el, p.text, list);
    });
  }

  /** 仅重渲染某一个段落（新增/删除高亮后的增量刷新）。 */
  function renderOne(paragraphIndex, paragraphs, annotations) {
    const el = config.getParagraphEl(paragraphIndex);
    const p = paragraphs[paragraphIndex];
    if (!el || !p) return;
    renderParagraph(el, p.text, (annotations || []).filter((a) => a.paragraph_index === paragraphIndex));
  }

  // ------------------------------------------------------------------
  // 联动：滚动定位与闪烁
  // ------------------------------------------------------------------
  function scrollToAnnotation(annotationId) {
    const mark = document.querySelector(`mark[data-annotation-id="${annotationId}"]`);
    if (!mark) return false;
    mark.scrollIntoView({ behavior: 'smooth', block: 'center' });
    flashMark(mark);
    return true;
  }

  function flashMark(mark) {
    mark.classList.remove('mark-flash');
    // 强制 reflow 以便重复触发动画
    void mark.offsetWidth;
    mark.classList.add('mark-flash');
    mark.addEventListener('animationend', () => mark.classList.remove('mark-flash'), { once: true });
  }

  return {
    configure,
    capture,
    renderAll,
    renderOne,
    renderParagraph,
    scrollToAnnotation,
    flashMark,
    CONTEXT_CHARS,
  };
})();

window.Highlighter = Highlighter;
