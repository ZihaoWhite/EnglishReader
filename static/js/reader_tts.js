/* =========================================================================
 * EnglishReader — ReaderTTS 沉浸式朗读引擎（Azure Neural · 零 DOM 侵入版）
 *
 * 听感：微软 Azure Neural 真人发音人（edge-tts 服务端合成 MP3 音频流，
 * /api/tts/sentence 以 GET + immutable 缓存头下发），播客主播级抑扬顿挫。
 *
 * 划词兼容性（最高优先级设计约束）：
 * - 伴读高亮改用「绝对定位伴读光标（Overlay Layer）」：阅读区容器内一个
 *   透明图层 #tts-overlay-active，当朗读到某一句时按该句 Range 的
 *   boundingClientRect 定位到句子背后，呈现浅金光晕并随句子平滑滑动。
 *   绝不 splitText / normalize / 插入 <mark>，也不依赖 CSS.highlights
 *   （旧版 WebKit 不支持该 API，兼容性极差，已废弃）——朗读中、暂停中、
 *   未朗读时，点按 / 拖拽划词 / 双击选词 100% 灵敏（选区节点永不被破坏）；
 * - 暂停 / 停止时图层瞬间 display:none，绝不留任何残影遮挡文字。
 *
 * 其他设计：
 * 1. 句级播放清单：句切分仅认完整句终符（.!?…），段内软换行不再断句、
 *    带逗号/从句的长句保持完整意群；缩写保护（Mr./U.S./e.g./et al.…悬空
 *    句点并入下一片段）、碎屑合并与对话短引语衔接，整句语境交给
 *    Azure 神经模型发挥连读与自然升降调；
 * 2. 无缝预取：朗读第 N 句时后台 fetch N+1/N+2 句温热两级缓存；
 * 3. 精准暂停：句内暂停/恢复；暂停即净化（伴读光标瞬间隐藏，还原纯净视线）；
 * 4. 稳健降级：神经语音不可达时自动回退 Web Speech 本地发音人并通知宿主。
 * ========================================================================= */

'use strict';

const ReaderTTS = (() => {
  // 句子切分：非贪婪消费任意字符（含句点，保护 3.5 / i.e. / U.S. 不丢字），
  // 仅在「终止符簇 + 空白/行尾」处试探断句。段内软换行（\n）不算终止符，
  // 避免把被排版换行打断的完整长句硬切成碎块；缩写悬空交给合并层兜底
  const SENTENCE_RE = /[\s\S]+?(?:[.!?…]+["'”’)\]]*(?=\s|$)|$)/g;

  // Azure Neural 真人发音人（与后端 tts_service.NEURAL_VOICES 同源维护）
  const VOICES = [
    { id: 'en-US-AriaNeural',          label: 'Aria',        tag: '美音 · 情感女声', lang: 'en-US' },
    { id: 'en-US-JennyNeural',         label: 'Jenny',       tag: '美音 · 自然女声', lang: 'en-US' },
    { id: 'en-US-ChristopherNeural',   label: 'Christopher', tag: '美音 · 温和男声', lang: 'en-US' },
    { id: 'en-US-GuyNeural',           label: 'Guy',         tag: '美音 · 醇厚男声', lang: 'en-US' },
    { id: 'en-GB-SoniaNeural',         label: 'Sonia',       tag: '英音 · 标准女声', lang: 'en-GB' },
    { id: 'en-GB-RyanNeural',          label: 'Ryan',        tag: '英音 · 标准男声', lang: 'en-GB' },
  ];

  // 伴读光标图层（Overlay Layer）：静态节点置于 index.html 的
  // .workspace-scroll 内；缺失时由 JS 兜底创建。样式见 custom.css。
  const OVERLAY_ID = 'tts-overlay-active';
  let overlayEl = null;       // 当前使用的伴读图层节点
  let overlayHost = null;     // 图层所在的滚动容器（定位坐标系）

  const state = {
    playlist: [],        // [{paraIndex, start, end, text}]
    cursor: 0,           // 当前播放句子下标
    playing: false,
    paused: false,
    rate: 1.0,           // 0.75 | 1.0 | 1.25（服务端合成时注入）
    voice: 'en-US-AriaNeural',
    mode: 'neural',      // 'neural' 微软神经语音 | 'local' 本地 Web Speech 降级
    supported: true,     // 播放由服务端音频流承担，始终可用
    loopSentence: false, // Sprint B：单句循环复读（当前句播完自动重播）
  };

  // 取消代数：playAt / speakLocalFrom / stop 时自增，过期回调一律忽略
  let generation = 0;

  let mainAudio = null;           // 复用的播放元素（首次手势中创建并解锁）
  let audioEl = null;             // 当前正在使用的元素（= mainAudio）
  const prefetchPool = new Map(); // url -> Promise（预取温缓存；有界清理）
  let onSentenceStart = null;     // (sentence) => void
  let onStateChange = null;       // () => void
  let onNotice = null;            // (message) => void
  let localNotified = false;      // 本会话只提示一次降级

  // ------------------------------------------------------------------
  // 伴读光标：绝对定位 Overlay 图层（跨 WebKit 通用 · 零 DOM 侵入）
  // ------------------------------------------------------------------
  /** 将段落内的 [start,end) 字符偏移换算为 Range（只读，不改节点）。 */
  function rangeFromOffsets(paragraphEl, start, end) {
    const walker = document.createTreeWalker(paragraphEl, NodeFilter.SHOW_TEXT, null);
    let total = 0;
    let startNode = null;
    let startOffset = -1;
    let current;
    while ((current = walker.nextNode())) {
      const len = current.textContent.length;
      if (!startNode && total + len > start) {
        startNode = current;
        startOffset = start - total;
      }
      if (startNode && total + len >= end) {
        const range = document.createRange();
        range.setStart(startNode, startOffset);
        range.setEnd(current, end - total);
        return range;
      }
      total += len;
    }
    return null;
  }

  /** 确保伴读图层存在并挂在滚动容器内（复用静态节点，缺失时兜底创建）。 */
  function ensureOverlay(scrollContainer) {
    if (!scrollContainer) return null;
    if (overlayEl && overlayHost === scrollContainer && overlayEl.isConnected) {
      return overlayEl;
    }
    let el = null;
    try { el = scrollContainer.querySelector('#' + OVERLAY_ID); } catch (_) { /* ignore */ }
    if (!el) {
      el = (overlayEl && overlayEl.id === OVERLAY_ID) ? overlayEl : document.createElement('div');
      el.id = OVERLAY_ID;
      el.setAttribute('aria-hidden', 'true');
      scrollContainer.appendChild(el);
    }
    overlayEl = el;
    overlayHost = scrollContainer;
    return el;
  }

  /** 按当前句 Range 的 boundingClientRect 将图层定位到句子背后。
   *  坐标换算为滚动容器内容系：absolute 图层随内容自然滚动，
   *  平滑滚动时与文字严格同步，无需监听 scroll 事件。 */
  function positionOverlay(range, scrollContainer) {
    const el = ensureOverlay(scrollContainer);
    if (!el) return;
    const hostRect = scrollContainer.getBoundingClientRect();
    const rect = range.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      hideOverlay();
      return;
    }
    const padX = 6;   // 光晕比文字矩形四周略大一圈，呈现温润的呼吸感
    const padY = 3;
    const left = rect.left - hostRect.left + scrollContainer.scrollLeft - padX;
    const top = rect.top - hostRect.top + scrollContainer.scrollTop - padY;

    const wasHidden = el.style.display === 'none' || !el.style.display;
    if (wasHidden) {
      el.style.transition = 'none';   // 首次出现：瞬时就位，不做跨屏滑移
    }
    el.style.left = left + 'px';
    el.style.top = top + 'px';
    el.style.width = (rect.width + padX * 2) + 'px';
    el.style.height = (rect.height + padY * 2) + 'px';
    if (wasHidden) {
      void el.offsetWidth;            // 强制 reflow，让无动画定位先生效
      el.style.transition = '';       // 还原样式表中的平滑滑动过渡
    }
    el.style.display = 'block';
  }

  /** 隐藏伴读光标（暂停/停止/播完时调用）：瞬间 display:none，零残影。 */
  function hideOverlay() {
    if (overlayEl) overlayEl.style.display = 'none';
  }

  /** 呈现当前句光晕；Range 或容器缺失时直接隐藏（绝不留残影）。 */
  function applyGlow(range, scrollContainer) {
    if (!range || !scrollContainer) {
      hideOverlay();
      return;
    }
    positionOverlay(range, scrollContainer);
  }

  /** 清除伴读光晕（暂停/停止/播完时调用——暂停即净化）。 */
  function clearGlow() {
    hideOverlay();
  }

  /** 高亮当前朗读句 + 自动滚动（由 onSentenceStart 回调驱动）。 */
  let autoScrollUntil = 0;   // 程序化自动滚动的生效窗口（供宿主区分「朗读滚动」与「用户滚动」）

  function highlightCurrent(scrollContainer) {
    const sentence = current();
    if (!sentence) { clearGlow(); return; }
    const paragraphEl = document.querySelector(`[data-paragraph-index="${sentence.paraIndex}"]`);
    if (!paragraphEl) { clearGlow(); return; }
    const range = rangeFromOffsets(paragraphEl, sentence.start, sentence.end);
    applyGlow(range, scrollContainer);

    // 当前句滚出舒适阅读带（容器中部 55%）时平滑居中
    if (scrollContainer) {
      const rect = (range || paragraphEl).getBoundingClientRect();
      const viewTop = scrollContainer.getBoundingClientRect().top;
      const bandTop = viewTop + scrollContainer.clientHeight * 0.18;
      const bandBottom = viewTop + scrollContainer.clientHeight * 0.73;
      if (rect.top < bandTop || rect.bottom > bandBottom) {
        const target = rect.top + scrollContainer.scrollTop - (viewTop + scrollContainer.clientHeight * 0.38);
        autoScrollUntil = Date.now() + 1600;  // 标记：长距平滑滚动期间 scroll 事件均来自伴读自动滚动
        scrollContainer.scrollTo({ top: Math.max(0, target), behavior: 'smooth' });
      }
    }
  }

  /** 是否正处于伴读自动滚动窗口（供 app.js 决定工具条跟随而非收起）。 */
  function isAutoScrolling() {
    return Date.now() < autoScrollUntil;
  }

  /** 段落被划词引擎重建后，重放当前句高亮（重新按权威偏移取 Range）。 */
  function refreshCurrent(scrollContainer) {
    if (!state.playing || state.paused) return;
    highlightCurrent(scrollContainer);
  }

  // ------------------------------------------------------------------
  // 句子切分（完整意群优先：软换行不断句 + 缩写/碎屑/引语合并 +
  // 超长句仅在子句边界兜底切分，整句语境交给 Azure 发挥自然升降调）
  // ------------------------------------------------------------------
  /** 片段结尾是否为悬空缩写（Mr. / Dr. / U.S. / e.g. / et al. / Ph.D. …）。
   *  首字母缩写仅当其前是句点或片段开头时成立（"U.S." 的 "S."、"Ph.D." 的 "D."），
   *  绝不误伤普通单词结尾（"held." 的 "d." 不算缩写）。 */
  const ABBREV_TAIL_RE = /(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|Mt|Capt|Sgt|Lt|Col|Gen|Sen|Rep|Gov|Rev|Hon|Pres|Ltd|Inc|Corp|Dept|Univ|Fig|Ref|ref|No|Vol|pp|cf|al|etc|vs|approx|min|max|Ave|Blvd)|(?:^|\.)[A-Za-z])\.$/;

  // 单句合成安全上限：服务端 600 字符硬截断（截断即音频戛然而止），
  // 前端在 480 处主动按子句边界（, ; :）切分，意群完整、不产生碎块
  const MAX_SENTENCE_CHARS = 480;
  const MIN_CLAUSE_CHARS = 40;   // 切分点向左搜索的下限，避免切出超短碎块

  function splitSentences(text) {
    const source = String(text || '');
    const raw = [];
    SENTENCE_RE.lastIndex = 0;
    let m;
    while ((m = SENTENCE_RE.exec(source)) !== null) {
      if (!m[0]) break;
      let start = m.index;
      const end = start + m[0].length;
      // 吸收片段前导空白（终止符不消费空格，避免高亮起点带空格）
      while (start < end && /\s/.test(source[start])) start += 1;
      const trimmed = source.slice(start, end).trim();
      if (trimmed) raw.push({ start, end, text: trimmed });
      if (SENTENCE_RE.lastIndex === m.index) SENTENCE_RE.lastIndex += 1; // 防空转
    }

    // 合并层：缩写词悬空 / 纯引用编号 / 对话短引语，避免完整意群被切碎
    const merged = [];
    for (const seg of raw) {
      const letters = seg.text.replace(/[^A-Za-z]/g, '');
      if (letters.length === 0) continue;              // "[1]" "[65]" 纯引用 → 不朗读
      const prev = merged[merged.length - 1];
      if (prev && shouldCoalesce(prev.text, seg.text)) {
        merged[merged.length - 1] = {
          start: prev.start,
          end: seg.end,
          text: source.slice(prev.start, seg.end).trim(),
        };
        continue;
      }
      merged.push(seg);
    }

    // 兜底层：极端超长句仅在子句边界切分，保证每块都在合成上限之内
    const out = [];
    for (const seg of merged) {
      for (const piece of splitLongSegment(source, seg)) out.push(piece);
    }
    return out;
  }

  function shouldCoalesce(prevText, nextText) {
    const trimmed = prevText.trim();
    if (ABBREV_TAIL_RE.test(trimmed)) return true;                     // Mr. / U.S. / e.g. …
    const letters = trimmed.replace(/[^A-Za-z]/g, '');
    if (letters.length <= 2 && !/[!?…]$/.test(trimmed)) return true;   // "U." "p." 碎屑（"Go!" 不合并）
    // 对话短引语与其后的叙述属同一意群：`"Yes." he said.` 不拆成两块朗读
    if (trimmed.length <= 18 && /[.]"?$/.test(trimmed) && /^[a-z]/.test(nextText.trim())) return true;
    return false;
  }

  /** 超过合成安全上限的长句：在 [MIN_CLAUSE_CHARS, MAX] 区间内回溯寻找
   *  最后一个子句边界（, ; :）下刀——只切碎长句、不切碎意群。 */
  function splitLongSegment(source, seg) {
    if (seg.end - seg.start <= MAX_SENTENCE_CHARS) return [seg];
    const pieces = [];
    let s = seg.start;
    while (seg.end - s > MAX_SENTENCE_CHARS) {
      const limit = s + MAX_SENTENCE_CHARS;
      let cut = -1;
      for (let i = limit; i >= s + MIN_CLAUSE_CHARS; i--) {
        if (/[;,]/.test(source[i - 1]) || (source[i - 1] === ':' && i < limit)) {
          cut = i;
          break;
        }
      }
      if (cut < 0) cut = limit;   // 无任何子句边界：按上限硬切（极端兜底）
      const text = source.slice(s, cut).trim();
      if (text) pieces.push({ start: s, end: cut, text });
      s = cut;
    }
    const tail = source.slice(s, seg.end).trim();
    if (tail) pieces.push({ start: s, end: seg.end, text: tail });
    return pieces.length > 0 ? pieces : [seg];
  }

  // ------------------------------------------------------------------
  // 音频寻址与预取
  // ------------------------------------------------------------------
  function voiceLang(voiceId) {
    return (VOICES.find((v) => v.id === voiceId) || VOICES[0]).lang;
  }

  function sentenceUrl(sentence) {
    const params = new URLSearchParams({
      text: sentence.text,
      voice: state.voice,
      rate: String(state.rate),
    });
    return '/api/tts/sentence?' + params.toString();
  }

  /** 预取未来 2 句：后台 fetch 温热服务端磁盘缓存与 HTTP 缓存，播放时零等待。 */
  function prefetch(fromIndex) {
    for (let i = fromIndex; i < Math.min(fromIndex + 2, state.playlist.length); i++) {
      const url = sentenceUrl(state.playlist[i]);
      if (prefetchPool.has(url)) continue;
      if (prefetchPool.size > 8) prefetchPool.clear();   // 有界：防长文堆积
      const task = fetch(url).then((r) => {
        if (!r.ok) throw new Error('tts http ' + r.status);
        return r.blob();
      }).catch(() => { prefetchPool.delete(url); });      // 静默失败，播放时再降级
      prefetchPool.set(url, task);
    }
  }

  function getMainAudio() {
    if (!mainAudio) {
      mainAudio = new Audio();
      mainAudio.preload = 'auto';
    }
    return mainAudio;
  }

  // ------------------------------------------------------------------
  // 神经语音播放主流程
  // ------------------------------------------------------------------
  function playAt(i) {
    generation += 1;
    const gen = generation;
    if (i >= state.playlist.length) {
      stop(true);
      return;
    }
    state.cursor = i;
    const sentence = state.playlist[i];
    const url = sentenceUrl(sentence);

    prefetch(i + 1);
    const a = getMainAudio();
    audioEl = a;
    a.onended = () => {
      if (gen !== generation || !state.playing || state.paused) return;
      // Sprint B 单句循环：当前句播完自动重播，不推进游标
      if (state.loopSentence) {
        playAt(i);
        return;
      }
      playAt(i + 1);
    };
    a.onerror = () => {
      if (gen !== generation || !state.playing || state.paused) return;
      degradeToLocal(i);
    };
    if (onSentenceStart) onSentenceStart(sentence);
    try {
      a.src = url;          // 放在 play() 前一拍，避免旧 src 残音
      a.currentTime = 0;
    } catch (_) { /* 某些内核换源瞬间 currentTime 不可写，忽略 */ }
    const p = a.play();
    if (p && p.catch) {
      p.catch((err) => {
        if (gen !== generation || !state.playing || state.paused) return;
        if (err && err.name === 'AbortError') return;   // 被随后的 stop/pause 打断
        degradeToLocal(i);
      });
    }
  }

  // ------------------------------------------------------------------
  // 本地降级引擎（Web Speech，离线兜底）
  // ------------------------------------------------------------------
  function pickLocalVoice(lang) {
    if (!('speechSynthesis' in window)) return null;
    const pool = (window.speechSynthesis.getVoices() || [])
      .filter((v) => (v.lang || '').toLowerCase().startsWith(lang.slice(0, 2).toLowerCase()));
    const exact = pool.filter((v) => (v.lang || '').toLowerCase().replace('_', '-') === lang.toLowerCase());
    const candidates = exact.length > 0 ? exact : pool;
    if (candidates.length === 0) return null;
    const preferred = ['Daniel', 'Samantha', 'Serena', 'Kate', 'Ava', 'Alex', 'Karen', 'Moira'];
    for (const name of preferred) {
      const hit = candidates.find((v) => v.name && v.name.indexOf(name) !== -1);
      if (hit) return hit;
    }
    return candidates.find((v) => v.localService) || candidates[0];
  }

  function degradeToLocal(i) {
    state.mode = 'local';
    if (!localNotified) {
      localNotified = true;
      if (onNotice) onNotice('微软神经语音暂不可达，已切换本地发音人');
    }
    speakLocalFrom(i);
  }

  function speakLocalFrom(i) {
    if (!('speechSynthesis' in window)) {
      if (onNotice) onNotice('当前环境不支持任何朗读引擎');
      stop(true);
      return;
    }
    generation += 1;
    const gen = generation;
    window.speechSynthesis.cancel();
    audioEl = null;

    const speakIndex = (idx) => {
      if (gen !== generation) return;
      if (idx >= state.playlist.length) {
        stop(true);
        return;
      }
      state.cursor = idx;
      const sentence = state.playlist[idx];
      const utterance = new SpeechSynthesisUtterance(sentence.text);
      const lang = voiceLang(state.voice);
      const voice = pickLocalVoice(lang);
      if (voice) {
        utterance.voice = voice;
        utterance.lang = voice.lang;
      } else {
        utterance.lang = lang;
      }
      utterance.rate = state.rate;
      utterance.pitch = 1.0;
      utterance.onend = () => {
        if (gen !== generation || !state.playing || state.paused) return;
        // Sprint B 单句循环：本地降级引擎同样生效
        if (state.loopSentence) {
          speakIndex(idx);
          return;
        }
        speakIndex(idx + 1);
      };
      utterance.onerror = () => {
        if (gen !== generation || !state.playing || state.paused) return;
        stop(true);
      };
      if (onSentenceStart) onSentenceStart(sentence);
      window.speechSynthesis.speak(utterance);
    };
    speakIndex(Math.max(0, Math.min(i, state.playlist.length - 1)));
  }

  // ------------------------------------------------------------------
  // 播放控制
  // ------------------------------------------------------------------
  function play(fromCursor = 0) {
    if (!state.playlist.length) return false;
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    audioEl = null;
    state.playing = true;
    state.paused = false;
    emitState();
    if (state.mode === 'local') {
      speakLocalFrom(fromCursor);
    } else {
      playAt(Math.max(0, Math.min(fromCursor, state.playlist.length - 1)));
    }
    return true;
  }

  /** 暂停：句内精准暂停 + 立即净化伴读微光（还原纯净阅读视线）。 */
  function pause() {
    if (!state.playing || state.paused) return;
    state.paused = true;
    if (state.mode === 'neural' && audioEl) {
      audioEl.pause();
    } else if (window.speechSynthesis) {
      window.speechSynthesis.cancel();
    }
    clearGlow();
    emitState();
  }

  /** 恢复：从句内暂停点继续（伴读微光同步回归）。 */
  function resume() {
    if (!state.paused) return;
    state.paused = false;
    emitState();
    if (state.mode === 'neural') {
      if (audioEl && !audioEl.ended) {
        const gen = generation;
        if (onSentenceStart) onSentenceStart(state.playlist[state.cursor]);   // 微光回归
        const p = audioEl.play();
        if (p && p.catch) {
          p.catch(() => {
            if (gen === generation && state.playing && !state.paused) degradeToLocal(state.cursor);
          });
        }
      } else {
        playAt(state.cursor);   // 暂停瞬间音频恰好到句尾：直接推进
      }
    } else {
      speakLocalFrom(state.cursor);
    }
  }

  function toggle() {
    if (!state.playing) {
      play(state.cursor);
    } else if (state.paused) {
      resume();
    } else {
      pause();
    }
  }

  function stop(natural = false) {
    generation += 1;
    if (audioEl) {
      audioEl.onended = null;
      audioEl.onerror = null;
      audioEl.pause();
      audioEl = null;
    }
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    state.playing = false;
    state.paused = false;
    if (!natural) state.cursor = 0;
    clearGlow();
    emitState();
  }

  /** 语速切换：播放中即时生效（以新语速重读当前句）。 */
  function setRate(rate) {
    state.rate = rate;
    prefetchPool.clear();                    // 旧语速的预取全部作废
    if (state.playing && !state.paused) {
      if (state.mode === 'local') speakLocalFrom(state.cursor);
      else playAt(state.cursor);
    }
    emitState();
  }

  /** 发音人切换：播放中即时生效（重读当前句；本地降级态会重试神经语音）。 */
  function setVoice(voiceId) {
    if (!VOICES.some((v) => v.id === voiceId)) return;
    state.voice = voiceId;
    prefetchPool.clear();
    if (state.playing && !state.paused) {
      playAt(state.cursor);                  // mode==='local' 时 playAt 会在失败后再降级
      state.mode = 'neural';
    }
    emitState();
  }

  /** Sprint B 单句循环开关：开启后当前句播完自动重播；播放中切换立即以新规则生效。 */
  function setLoopSentence(enabled) {
    state.loopSentence = !!enabled;
    emitState();
    return state.loopSentence;
  }

  /** Sprint B 重读当前句（R 键）：从当前句头重新播放；未播放时相当于从头开始。 */
  function replayCurrent() {
    if (!state.playlist.length) return false;
    if (state.playing && !state.paused) {
      // 播放中：重读当前句（重置 generation，废弃一切在途回调）
      if (state.mode === 'local') speakLocalFrom(state.cursor);
      else playAt(state.cursor);
      return true;
    }
    play(state.cursor);
    return true;
  }

  /** 当前句（供高亮层定位）。 */
  function current() {
    return state.playlist[state.cursor] || null;
  }

  function cursorOfParagraph(paraIndex, charOffset) {
    for (let i = 0; i < state.playlist.length; i++) {
      const s = state.playlist[i];
      if (s.paraIndex === paraIndex && charOffset >= s.start && charOffset < s.end) return i;
    }
    return -1;
  }

  function emitState() {
    if (onStateChange) onStateChange();
  }

  // ------------------------------------------------------------------
  // 初始化：预拉取系统发音人列表（供本地降级引擎即时可用）
  // ------------------------------------------------------------------
  if ('speechSynthesis' in window) {
    window.speechSynthesis.getVoices();
    window.speechSynthesis.addEventListener?.('voiceschanged', () => {
      window.speechSynthesis.getVoices();
    });
  }

  return {
    load(paragraphs) {
      stop();
      state.playlist = [];
      state.mode = 'neural';                 // 新文章重试神经语音
      for (const p of paragraphs || []) {
        if (p.type && p.type !== 'p') continue;
        for (const s of splitSentences(p.text)) {
          state.playlist.push({ paraIndex: p.index, start: s.start, end: s.end, text: s.text });
        }
      }
      state.cursor = 0;
      emitState();
      return state.playlist.length;
    },
    play,
    pause,
    resume,
    toggle,
    stop,
    setRate,
    setVoice,
    setLoopSentence,
    replayCurrent,
    current,
    cursorOfParagraph,
    highlightCurrent,
    refreshCurrent,
    isAutoScrolling,
    clearGlow,
    splitSentences,
    VOICES,
    get state() { return state; },
    set onSentenceStart(fn) { onSentenceStart = fn; },
    set onStateChange(fn) { onStateChange = fn; },
    set onNotice(fn) { onNotice = fn; },
  };
})();

window.ReaderTTS = ReaderTTS;
