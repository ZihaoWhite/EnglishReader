/* =========================================================================
 * EnglishReader — Alpine.js 主控制台与全局状态管理
 *
 * M1 职责：
 * - 文章导入（URL / 纯文本 / Markdown）与阅读渲染
 * - Light / Sepia / Dark 三色主题切换（data-theme，无刷新持久化）
 * - 字号三档切换（data-font-size，无刷新持久化）
 * - 每日 6,000 词阅读进度（侧栏环形进度条）
 * - 导入弹窗、全局 Toast 提示
 *
 * M2 职责（划词高亮与 Margin Notes）：
 * - 划词捕获（委托 Highlighter Engine）→ 悬浮三色工具条
 * - 批注增删改（POST/PUT/DELETE /api/annotations）与右侧精读面板
 * - 左右联动：点高亮滚动激活卡片，点卡片闪烁聚焦正文高亮
 *
 * M3 职责（生词本 / 打卡后端化 / AI 精读助手）：
 * - 每日打卡进度对接 /api/stats/today 与 /api/stats/log-reading
 * - 生词本抽屉：列表筛选（文章 / 掌握状态）、状态标记、释义笔记、
 *   原句定位、一键导出 UTF-8 BOM CSV
 * - 长难句卡片「AI 语法拆解」：POST /api/ai/analyze-sentence
 *
 * M4 桌面化重构（三栏架构 / 交互手感）：
 * - 可折叠左侧边栏（⌘B / 点击）：书库搜索、环形进度、生词徽标
 * - 划词工具条单一通道触发：阅读区 mouseup / touchend 落地即测选区，
 *   有非空选区立即按 Range 矩形弹条。彻底移除 selectionchange 通道
 *   （WebKit 在选区归一化瞬间会误报折叠 → hideToolbar → 工具条闪退），
 *   100% 修复"划词不弹条 / 弹条即消失"
 * - 触感反馈：按钮点击微震颤（haptic-tick）+ macOS 风格 Toast HUD
 * - 段落行号与快捷菜单（整段标好句 / 复制段落）
 * - 右栏精读区双标签：批注卡片 / 当前文章生词卡片
 *
 * M6 听感与视觉终极改造：
 * - 朗读切换 Azure Neural 神经语音（/api/tts/sentence 音频流 + 本地降级）
 * - 顶栏降噪：语速/发音人收进「朗读设置」Popover，字号/主题收进「显示设置」
 *
 * M7 中英双语对照排版与即时互译：
 * - 划词事件绑定方式彻底重构：mouseup / touchend 直接委托到 document（事件
 *   借由冒泡天然可达），回调内 event.target.closest('.reader-body') 判定
 *   正文区域 —— 废弃 $refs.readerBody 直绑（该 ref 由 x-if 模板异步渲染，
 *   安装版首次启动存在初始化竞态：init 时 ref 尚不存在 → 事件永远绑不上
 *   → 划词完全失效）。委托方案与 DOM 生命周期解耦，文章异步加载 / 切换
 *   均不影响，划词工具条 100% 永久有效。
 * - 顶栏「中/En」开关：每个英文段落正下方渲染地道中文译文
 *   （略小字号 · 浅墨 #666 · 与英文段落呼吸对齐），译文缓存于后端
 *   translation_cache 表，二次开启秒出。
 * - 划词工具条即时翻译微卡片：划选单词 / 句子自动呈现中文释义
 *   （/api/translate/text，单词走词典式 Gloss，句子走地道意译）。
 * ========================================================================= */

'use strict';

// ---------------------------------------------------------------------------
// localStorage 键名约定（全部以 er. 前缀，避免污染）
// ---------------------------------------------------------------------------
const LS_THEME = 'er.theme';          // 'light' | 'sepia' | 'dark'
const LS_FONT_SIZE = 'er.fontSize';   // 's' | 'm' | 'l'
const LS_DAILY = 'er.daily';          // M1/M2 遗留：{ date, words }，仅用于迁移到后端后清除
const LS_READ_LOG = 'er.readLog';     // { 'YYYY-MM-DD': [articleId, ...] } 今日已读文章去重表
const LS_SIDEBAR = 'er.sidebar';      // '1' 折叠 | '0' 展开
const LS_NOTES = 'er.notes';          // '1' 精读栏展开 | '0' 收起（沉浸阅读）
const LS_TTS_RATE = 'er.ttsRate';     // 朗读语速：0.75 | 1 | 1.25
const LS_TTS_VOICE = 'er.ttsVoice.v2';       // 朗读发音人：Azure Neural id（v2 键，默认 Aria）
const LS_TTS_VOICE_LEGACY = 'er.ttsVoice';   // 旧版发音人键：启动时一次性清除残留缓存
const LS_TTS_LANG = 'er.ttsLang';            // 更早的旧版键（'en-US'/'en-GB'）：仅用于一次性清除
const LS_BILINGUAL = 'er.bilingual';         // M7：'1' 中英双语对照排版开启 | 缺失关闭
const LS_BLIND = 'er.blind';                 // Sprint B：'1' 盲听遮罩模式开启 | 缺失关闭
const LS_TTS_LOOP = 'er.ttsLoop';            // Sprint B：'1' 单句循环复读开启 | 缺失关闭

function todayKey() {
  const d = new Date();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${d.getFullYear()}-${m}-${day}`;
}

function readerApp() {
  return {
    // ------------------------------------------------------------------
    // M9 UI 调度器：绝不依赖 Alpine $nextTick
    // ------------------------------------------------------------------
    /** 自管调度（setTimeout 宏任务）。
     *  根因 1：Alpine 的 nextTick 在 CSS 转场开始时被全局挂起
     *  （holdNextTicks → $t=true，微任务里仅当 !$t 才调度 flush），
     *  转场被中断（toast 快速连发 / 元素中途隐藏）时挂起标志可能
     *  永久不释放，导致所有 $nextTick 回调无限期滞留 —— 实测复现：
     *  原生微任务正常执行而 $nextTick 永不运行。
     *  根因 2：requestAnimationFrame 在隐藏 / 后台窗口中被浏览器完全
     *  暂停（实测复现），同样不能承载关键 UI 调度。
     *  setTimeout 宏任务两处皆稳：微任务中的 Alpine 渲染必然先于
     *  宏任务完成，回调所见 DOM 永远是最新应用结果。 */
    scheduleUi(fn) {
      setTimeout(fn, 0);
    },

    // ------------------------------------------------------------------
    // 全局状态
    // ------------------------------------------------------------------
    theme: 'light',
    themes: [
      { value: 'light', label: 'Light' },
      { value: 'sepia', label: 'Sepia' },
      { value: 'dark', label: 'Dark' },
    ],
    fontSize: 'm',

    dailyGoal: 6000,
    dailyWords: 0,

    articles: [],          // 书库列表
    article: null,         // 当前阅读的文章详情
    paragraphs: [],        // 当前文章的段落数组
    annotations: [],       // 当前文章的高亮批注列表（M2）
    activeAnnotationId: null, // 当前激活的批注（左右联动）
    loadingArticle: false,
    articleLogged: false,  // 当前文章是否已计入今日进度

    // 划词悬浮工具条（M2）
    toolbar: { show: false, x: 0, y: 0 },
    pendingCapture: null,  // 工具条展示期间的选区捕获数据
    pendingFocusAnnotationId: null, // 生词本「定位原句」待聚焦的批注

    // 桌面三栏架构（M4）
    sidebarCollapsed: false,   // 左侧边栏折叠态（⌘B / 点击切换）
    articleSearch: '',         // 书库搜索关键字（客户端过滤）
    topScrolled: false,        // 阅读区滚动位置（顶栏投影）
    notesTab: 'notes',         // 右栏精读面板：'notes' 批注 | 'vocab' 生词
    articleVocab: [],          // 当前文章的生词卡片
    vocabTotalBadge: 0,        // 生词本总数徽标（侧栏）
    notesOpen: false,          // 精读右栏展开态（默认收起 → Medium 式沉浸阅读）

    // 沉浸式朗读（M6 · Azure Neural 神经语音，本地 Web Speech 自动降级兜底）
    ttsPlaying: false,
    ttsPaused: false,
    ttsRate: 1.0,              // 0.75x | 1.0x | 1.25x
    ttsVoice: 'en-US-AriaNeural',    // Azure Neural 发音人（默认 Aria 情感女声）
    ttsSupported: false,
    openMenu: null,            // 顶栏弹出菜单：'tts' | 'display' | null
    sampleLoading: false,      // 精选范文一键载入

    // 中英双语对照排版（M7）：译文按段落索引映射，翻译由后端缓存兜底
    bilingual: false,
    bilingualLoading: false,   // 批量翻译请求进行中（按钮 spinner + 段落骨架）
    bilingualMap: {},          // paragraph_index -> 中文译文
    _selTransCache: null,      // { key, text, engine } 划词译文会话级去重

    // 盲听遮罩模式（Sprint B · 功能 3）：英文正文模糊，正在朗读的句子除外
    blindMode: false,
    _blindPeekTimer: null,     // 点击段落临时揭开的定时器

    // 单句循环复读（Sprint B · 功能 3）：当前句播完自动重播
    ttsLoop: false,

    // 旧词复现（Sprint B · 功能 4）：生词本词形集合与释义摘要
    recurrLemmaSet: new Set(), // 词形（小写）集合
    recurrGlosses: {},         // 词形 -> 释义摘要
    recurrLemmasLoaded: false,
    recurrCount: 0,            // 当前文章命中的旧词数（顶部徽标）
    recurrTip: { show: false, word: '', gloss: '', x: 0, y: 0 },
    _recurrTipTimer: null,

    // 划词即时翻译微卡片（M7）
    selTrans: { show: false, loading: false, source: '', text: '', engine: '', cached: false, error: '' },
    _selTransSeq: 0,           // 过期响应丢弃代数（连续划选只认最后一次）

    // 弹层
    showImport: false,

    // 生词本抽屉（M3）
    showVocab: false,
    vocabItems: [],
    vocabTotal: 0,
    vocabPage: 1,
    vocabLimit: 20,
    vocabLoading: false,
    vocabFilterArticle: 'all',   // 'all' | 文章 ID 字符串
    vocabFilterStatus: 'all',    // 'all' | '0' | '1' | '2'
    vocabStatusOptions: [
      { value: 0, label: '未掌握' },
      { value: 1, label: '复习中' },
      { value: 2, label: '已掌握' },
    ],
    vocabExporting: false,

    // 导入
    importTabs: [
      { value: 'url', label: '网页 URL' },
      { value: 'file', label: '本地文件' },
      { value: 'text', label: '纯文本' },
      { value: 'markdown', label: 'Markdown' },
    ],
    importTab: 'url',
    importForm: { url: '', title: '', content: '' },
    importing: false,
    importError: '',

    // 本地文件上传（Sprint A · 功能 2）
    importFile: null,          // 待上传 File 对象
    fileDragover: false,       // 拖拽悬停态（高亮上传框）

    // 剪贴板链接监听（Sprint A · 功能 5）
    clipboardTip: { show: false, url: '' },
    _clipboardTimer: null,
    _lastClipboardUrl: '',     // 会话内已提示过的链接（不重复打扰）

    // 阅读区平滑滚动锚点（J/K 键盘流）
    _scrollAnchor: null,

    // Toast
    toast: { show: false, message: '', type: 'success' },
    _toastTimer: null,

    // ------------------------------------------------------------------
    // 初始化
    // ------------------------------------------------------------------
    async init() {
      // 1. 恢复主题 / 字号 / 侧栏折叠态（先于渲染，避免闪烁）
      this.theme = localStorage.getItem(LS_THEME) || 'light';
      document.documentElement.setAttribute('data-theme', this.theme);
      this.fontSize = localStorage.getItem(LS_FONT_SIZE) || 'm';
      document.documentElement.setAttribute('data-font-size', this.fontSize);
      this.sidebarCollapsed = localStorage.getItem(LS_SIDEBAR) === '1';
      this.notesOpen = localStorage.getItem(LS_NOTES) === '1';
      this.bilingual = localStorage.getItem(LS_BILINGUAL) === '1';
      this.blindMode = localStorage.getItem(LS_BLIND) === '1';
      this.ttsLoop = localStorage.getItem(LS_TTS_LOOP) === '1';
      if (this.ttsSupported) ReaderTTS.setLoopSentence(this.ttsLoop);
      // 盲听模式：body 类挂载(CSS 选择器锚点)
      if (this.blindMode) document.body.classList.add('blind-listening');
      this.$watch('blindMode', (on) => {
        document.body.classList.toggle('blind-listening', !!on);
      });

      // 2. 恢复/初始化今日进度（M3：后端记账；localStorage 旧数据自动迁移）
      await this.migrateLocalDaily();
      await this.loadDaily();

      // 3. 后端健康检查：拉取每日目标词数等全局配置
      try {
        const res = await fetch('/api/health');
        if (res.ok) {
          const body = await res.json();
          if (body.data && body.data.daily_goal_words) {
            this.dailyGoal = body.data.daily_goal_words;
          }
        }
      } catch (_) { /* 后端不可达时使用默认 6000 */ }

      // 4. 书库 / 生词徽标 / 桌面快捷键
      await this.loadArticles();
      this.refreshVocabCount();
      window.addEventListener('keydown', (e) => this.onGlobalKeydown(e));
      // Sprint A：窗口重获焦点时安全嗅探剪贴板链接（权限不允许时静默）
      window.addEventListener('focus', () => this.sniffClipboardLink());
      // Sprint A：阅读区整页拖拽 .epub / .pdf 文件直接进入导入
      this.setupReaderDragImport();

      // 5. 沉浸式朗读引擎（M6）：恢复语速 / 发音人偏好并接线回调
      this.ttsSupported = ReaderTTS.state.supported;
      if (this.ttsSupported) {
        this.ttsRate = Number(localStorage.getItem(LS_TTS_RATE)) || 1.0;
        // 发音人偏好：清除旧版键残留缓存（可能存有已下线的旧默认音色），
        // v2 键缺失 / 非法时强制回归默认 en-US-AriaNeural（最逼真情感女声）
        localStorage.removeItem(LS_TTS_VOICE_LEGACY);
        localStorage.removeItem(LS_TTS_LANG);
        const storedVoice = localStorage.getItem(LS_TTS_VOICE);
        this.ttsVoice = ReaderTTS.VOICES.some((v) => v.id === storedVoice)
          ? storedVoice
          : 'en-US-AriaNeural';
        localStorage.setItem(LS_TTS_VOICE, this.ttsVoice);
        ReaderTTS.state.rate = this.ttsRate;
        ReaderTTS.state.voice = this.ttsVoice;
        ReaderTTS.onSentenceStart = () => {
          // 同步包裹当前句（段落 DOM 在播放前已就绪；不依赖 $nextTick 时序）。
          // M7：与划词事件同思路 —— $refs 仅作快路径，缺失时直接查 DOM 兜底，
          // 伴读光标在任何初始化时序下都不会丢锚（零 $refs 竞态）。
          const sc = this.$refs.readerScroll || document.querySelector('.workspace-scroll');
          ReaderTTS.highlightCurrent(sc);
          // Sprint B 盲听：标记正在朗读的段落（豁免模糊遮罩，跟随朗读核对）
          const sentence = ReaderTTS.current();
          if (sentence) {
            document.querySelectorAll('.reader-body .tts-now-speaking').forEach((el) => {
              el.classList.remove('tts-now-speaking');
            });
            const para = document.querySelector(`[data-paragraph-index="${sentence.paraIndex}"]`);
            if (para) para.classList.add('tts-now-speaking');
          }
        };
        ReaderTTS.onStateChange = () => {
          this.ttsPlaying = ReaderTTS.state.playing;
          this.ttsPaused = ReaderTTS.state.paused;
          // 停止 / 暂停时清理朗读段落标记（暂停保持豁免便于核对，停止则还原遮罩）
          if (!ReaderTTS.state.playing) {
            document.querySelectorAll('.reader-body .tts-now-speaking').forEach((el) => {
              el.classList.remove('tts-now-speaking');
            });
          }
        };
        ReaderTTS.onNotice = (message) => this.showToast(message, 'error');
      }

      // 6. 划词高亮引擎：注入配置并绑定 mouseup / touchend 选区事件（M2）
      this.configureHighlighter();

      // Sprint B：预载旧词复现词元集合（书库为空时静默跳过）
      this.loadRecurrLemmas();

      // 布局变化（侧栏折叠 / 精读栏开合 / 双语开关）引起正文回流时，伴读光标重新定位
      this.$watch('sidebarCollapsed', () => this.ttsRefresh());
      this.$watch('notesOpen', () => this.ttsRefresh());
      this.$watch('bilingual', () => this.ttsRefresh());

      // 7. 自动打开最近一篇文章（若有）
      if (this.articles.length > 0) {
        this.openArticle(this.articles[0].id);
      }
    },

    // ------------------------------------------------------------------
    // 旧词复现（Sprint B · 功能 4）：生词本词形跨文章自动虚线标出
    // ------------------------------------------------------------------
    /** 载入未掌握/复习中生词的词形集合（应用启动后调用一次，标记生词后增量刷新）。 */
    async loadRecurrLemmas() {
      try {
        const res = await fetch('/api/vocabulary/lemmas');
        if (!res.ok) return;
        const body = await res.json();
        const d = body.data || {};
        this.recurrLemmaSet = new Set(d.lemmas || []);
        this.recurrGlosses = d.glosses || {};
        this.recurrLemmasLoaded = true;
        // 文章已打开：立即重渲染旧词标记
        if (this.article && this.paragraphs.length) {
          this.scheduleUi(() => this.renderRecurrMarks());
          this.countRecurrWords();
        }
      } catch (_) { /* 静默：旧词复现为增强功能，失败不影响主流程 */ }
    },

    /** 扫描当前文章全部正文段落，为命中旧词的单词包上复现虚线 <span>。 */
    renderRecurrMarks() {
      if (!this.recurrLemmaSet.size || !this.paragraphs.length) return;
      for (const p of this.textParagraphs) {
        const el = Highlighter.config && document.querySelector(`[data-paragraph-index="${p.index}"]`);
        if (!el) continue;
        this.renderRecurrParagraph(el, p.text);
      }
      this.countRecurrWords();
    },

    /** 单段落旧词复现渲染：与三色 <mark> 共存（mark 优先，span 不嵌套 mark）。 */
    renderRecurrParagraph(paraEl, paragraphText) {
      if (!paraEl || !paragraphText) return;
      // 已渲染过 / 含三色 mark 的段落跳过深扫（mark 内部不动，避免破坏批注锚点）
      if (paraEl.querySelector('mark[data-annotation-id]')) return;
      if (paraEl.querySelector('span.recurr-word')) return;

      const hits = [];
      const re = /[A-Za-z]+(?:['’-][A-Za-z]+)*/g;
      let m;
      while ((m = re.exec(paragraphText)) !== null) {
        const low = m[0].toLowerCase();
        if (this.recurrLemmaSet.has(low) || this._recurrLemma(low)) {
          hits.push({ start: m.index, end: m.index + m[0].length, word: m[0] });
        }
      }
      if (!hits.length) return;

      const fragment = document.createDocumentFragment();
      let pos = 0;
      for (const h of hits) {
        if (h.start > pos) fragment.appendChild(document.createTextNode(paragraphText.slice(pos, h.start)));
        const span = document.createElement('span');
        span.className = 'recurr-word';
        span.setAttribute('data-recurr-word', h.word.toLowerCase());
        span.textContent = h.word;
        fragment.appendChild(span);
        pos = h.end;
      }
      if (pos < paragraphText.length) {
        fragment.appendChild(document.createTextNode(paragraphText.slice(pos)));
      }
      paraEl.textContent = '';
      paraEl.appendChild(fragment);
    },

    /** 词形归并客户端兜底：与后端 vocab_matcher 同规则的轻量子集。 */
    _recurrLemmaCache: {},
    _recurrLemma(word) {
      if (this._recurrLemmaCache[word] !== undefined) return this._recurrLemmaCache[word];
      let result = word;
      const rules = [
        [/ies$/, (w) => w.slice(0, -3) + 'y'],
        [/ves$/, (w) => w.slice(0, -3) + 'f'],
        [/(boxes|watches|ches|shes|xes)$/, (w) => w.slice(0, -2)],
        [/ied$/, (w) => w.slice(0, -3) + 'y'],
        [/([^aeiou])\1ed$/, (w) => w.slice(0, -3)],          // stopped → stop
        [/eed$/, (w) => w],                                   // agreed 保守
        [/ed$/, (w) => (w.slice(0, -1) || w)],                // loved → love
        [/([^aeiou])\1ing$/, (w) => w.slice(0, -4)],          // running → run
        [/ing$/, (w) => (w.slice(0, -3) + 'e')],              // making → make
        [/iest$/, (w) => w.slice(0, -4) + 'y'],
        [/ier$/, (w) => w.slice(0, -3) + 'y'],
        [/est$/, (w) => w.slice(0, -3)],
        [/er$/, (w) => w.slice(0, -2)],
        [/ily$/, (w) => w.slice(0, -4) + 'y'],
        [/ly$/, (w) => w.slice(0, -2)],
        [/s$/, (w) => (w.endsWith('ss') ? w : w.slice(0, -1))],
      ];
      for (const [re2, fn] of rules) {
        if (re2.test(word)) {
          const cand = fn(word);
          if (cand && cand !== word && this.recurrLemmaSet.has(cand)) {
            result = cand;
            break;
          }
        }
      }
      this._recurrLemmaCache[word] = this.recurrLemmaSet.has(result) ? result : null;
      return this._recurrLemmaCache[word];
    },

    /** 统计当前文章命中旧词数（顶部徽标 + 空状态提示）。 */
    countRecurrWords() {
      this.recurrCount = document.querySelectorAll('.reader-body span.recurr-word').length;
    },

    /** 悬停 / 点击旧词：轻提示过往释义（recurrTip 浮层）。 */
    showRecurrTip(event) {
      const span = event.target && event.target.closest
        ? event.target.closest('span.recurr-word')
        : null;
      if (!span) return false;
      const word = span.getAttribute('data-recurr-word') || span.textContent.trim().toLowerCase();
      const gloss = this.recurrGlosses[word]
        || this.recurrGlosses[this._recurrLemma(word) || '']
        || '（暂无释义笔记）';
      const rect = span.getBoundingClientRect();
      this.recurrTip = { show: true, word: span.textContent.trim(), gloss, x: rect.left + rect.width / 2, y: rect.top };
      clearTimeout(this._recurrTipTimer);
      this._recurrTipTimer = setTimeout(() => { this.recurrTip.show = false; }, 3600);
      return true;
    },

    hideRecurrTip() {
      this.recurrTip.show = false;
      clearTimeout(this._recurrTipTimer);
    },

    // ------------------------------------------------------------------
    // 精读右栏（M5）：默认收起保持沉浸，按需呼出
    // ------------------------------------------------------------------
    toggleNotes() {
      this.notesOpen = !this.notesOpen;
      localStorage.setItem(LS_NOTES, this.notesOpen ? '1' : '0');
    },

    openNotes(tab = null) {
      if (tab) this.notesTab = tab;
      if (!this.notesOpen) {
        this.notesOpen = true;
        localStorage.setItem(LS_NOTES, '1');
      }
    },

    get textParagraphs() {
      return this.paragraphs.filter((p) => !p.type || p.type === 'p');
    },

    /** 朗读引擎：段落 DOM 被重建后重放当前句高亮。 */
    ttsRefresh() {
      if (this.ttsSupported) {
        const sc = this.$refs.readerScroll || document.querySelector('.workspace-scroll');
        this.scheduleUi(() => ReaderTTS.refreshCurrent(sc));
      }
    },

    // ------------------------------------------------------------------
    // 沉浸式朗读控制（M5）
    // ------------------------------------------------------------------
    ttsToggle() {
      if (!this.ttsSupported) return;
      if (!this.article) return;
      if (this.ttsPlaying && !this.ttsPaused) {
        ReaderTTS.pause();
        this.showToast('朗读已暂停');
      } else {
        const resuming = this.ttsPaused;   // 先取态再 toggle（onStateChange 会同步刷新）
        ReaderTTS.toggle();
        if (!ReaderTTS.state.playing) return;
        this.showToast(resuming ? '继续朗读' : '开始朗读 · 当前句以光晕高亮跟随');
      }
    },

    ttsSetRate(rate) {
      this.ttsRate = rate;
      localStorage.setItem(LS_TTS_RATE, String(rate));
      ReaderTTS.setRate(rate);
    },

    ttsSetVoice(voiceId) {
      this.ttsVoice = voiceId;
      localStorage.setItem(LS_TTS_VOICE, voiceId);
      ReaderTTS.setVoice(voiceId);
    },

    get ttsVoices() {
      return ReaderTTS.VOICES;
    },

    get ttsVoiceLabel() {
      const v = ReaderTTS.VOICES.find((x) => x.id === this.ttsVoice);
      return v ? v.label : 'Aria';
    },

    // ------------------------------------------------------------------
    // 精选范文一键载入（M5 空状态）
    // ------------------------------------------------------------------
    async loadSampleArticle() {
      if (this.sampleLoading) return;
      this.sampleLoading = true;
      try {
        const sample = window.ER_SAMPLE_ARTICLE || {};
        const res = await fetch('/api/articles/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'markdown', title: sample.title, content: sample.content }),
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) {
          throw new Error((body && body.detail) || '范文载入失败');
        }
        const article = body.data;
        await this.loadArticles();
        await this.openArticle(article.id);
        this.showToast('范文已载入：试试划词标记与顶部朗读 ▶');
      } catch (e) {
        this.showToast(e.message || '范文载入失败', 'error');
      } finally {
        this.sampleLoading = false;
      }
    },

    // ------------------------------------------------------------------
    // 桌面快捷键：⌘B 折叠侧栏 / ⌘K 搜索 / ⌘N 导入
    // Sprint A 纯键盘流（输入框聚焦时自动屏蔽）：
    //   Space 播放/暂停朗读 · J/K 平滑滚动 · T 双语对照 · B 书库栏
    // ------------------------------------------------------------------
    onGlobalKeydown(e) {
      const target = e.target;
      const editable = target && (
        target.isContentEditable
        || ['INPUT', 'TEXTAREA', 'SELECT'].includes((target.tagName || '').toUpperCase())
      );

      // ⌘ 组合键任何情况下可用（含输入框内）
      const mod = e.metaKey || e.ctrlKey;
      if (mod) {
        const key = (e.key || '').toLowerCase();
        if (key === 'b') {
          e.preventDefault();
          this.toggleSidebar();
        } else if (key === 'k') {
          e.preventDefault();
          this.focusSearch();
        } else if (key === 'n') {
          e.preventDefault();
          this.openImport();
        }
        return;
      }

      // 纯单键快捷键：输入框 / 下拉 / 内容可编辑元素聚焦时自动屏蔽
      if (editable || e.altKey) return;
      // 弹层（导入弹窗 / 生词本）打开时同样屏蔽，避免误触发朗读与滚动
      if (this.showImport || this.showVocab) return;

      // Space：播放 / 暂停朗读（e.code 判定，兼容各键盘布局）
      if (e.code === 'Space') {
        e.preventDefault();   // 阻止页面滚动默认行为
        if (this.ttsSupported && this.article) this.ttsToggle();
        return;
      }

      const key = (e.key || '').toLowerCase();

      // J / K：向下 / 向上平滑滚动一段（J=vim 向下约定）
      if (key === 'j' || key === 'k') {
        e.preventDefault();
        this.scrollByParagraph(key === 'j' ? 1 : -1);
        return;
      }

      // T：开启 / 关闭中英双语对照
      if (key === 't') {
        e.preventDefault();
        if (this.article) this.toggleBilingual();
        return;
      }

      // B：展开 / 收起左侧书库栏（与 ⌘B 同效的单键变体）
      if (key === 'b') {
        e.preventDefault();
        this.toggleSidebar();
      }
    },

    /** Sprint B 单句循环开关（L 键 / 顶栏按钮共用）。 */
    toggleTtsLoop() {
      this.ttsLoop = !this.ttsLoop;
      localStorage.setItem(LS_TTS_LOOP, this.ttsLoop ? '1' : '0');
      ReaderTTS.setLoopSentence(this.ttsLoop);
      this.showToast(this.ttsLoop
        ? '单句循环已开启：当前句播完自动重播（R 键立即重读）'
        : '单句循环已关闭');
    },

    /** Sprint B 盲听遮罩开关：英文正文模糊，正在朗读的句子临时清晰。 */
    toggleBlindMode() {
      this.blindMode = !this.blindMode;
      localStorage.setItem(LS_BLIND, this.blindMode ? '1' : '0');
      this.showToast(this.blindMode
        ? (this.bilingual ? '盲听模式已开启：看中文听英文' : '盲听模式已开启：英文已遮罩，跟随朗读核对')
        : '盲听模式已关闭');
    },

    /** 盲听模式下点击段落临时揭开 3 秒核对（peek）。 */
    blindPeek(event) {
      if (!this.blindMode) return false;
      const para = event && event.target && event.target.closest
        ? event.target.closest('.reader-body [data-paragraph-index]')
        : null;
      if (!para) return false;
      document.body.classList.add('blind-peeking');
      clearTimeout(this._blindPeekTimer);
      this._blindPeekTimer = setTimeout(() => {
        document.body.classList.remove('blind-peeking');
      }, 3000);
      return true;
    },

    /** J/K 平滑滚动：以视口高度的 ~0.85 为一步，锚定最近段落边界，
     *  让跨「段」阅读节奏自然，且不会落在段落行中间打断视线。 */
    scrollByParagraph(direction) {
      const sc = this.$refs.readerScroll || document.querySelector('.workspace-scroll');
      if (!sc) return;
      const step = Math.max(180, sc.clientHeight * 0.85);
      const target = sc.scrollTop + direction * step;
      sc.scrollTo({ top: target, behavior: 'smooth' });
      // 朗读伴读光标在滚动后重新校准位置（不改变播放状态）
      this.scheduleUi(() => this.ttsRefresh());
    },

    // ------------------------------------------------------------------
    // 侧边栏（M4）：折叠 / 搜索 / 列表过滤
    // ------------------------------------------------------------------
    toggleSidebar() {
      this.sidebarCollapsed = !this.sidebarCollapsed;
      localStorage.setItem(LS_SIDEBAR, this.sidebarCollapsed ? '1' : '0');
    },

    focusSearch() {
      if (this.sidebarCollapsed) this.toggleSidebar();
      this.scheduleUi(() => {
        const el = this.$refs.searchInput;
        if (el) {
          el.focus();
          el.select();
        }
      });
    },

    get filteredArticles() {
      const q = this.articleSearch.trim().toLowerCase();
      if (!q) return this.articles;
      return this.articles.filter((a) => (a.title || '').toLowerCase().includes(q));
    },

    /** 工作区滚动：顶栏投影 / 工具条处置 / 到底自动打卡。
     *  M7：朗读伴读的程序化自动滚动不再粗暴收起工具条 —— 选区仍有效时
     *  让工具条与即时翻译卡片跟随选区实时矩形移动；用户手动滚动仍按原
     *  设计收起（滚动后原锚点视觉失准）。 */
    onWorkspaceScroll(event) {
      const el = event.target;
      if (!el || !el.classList || !el.classList.contains('workspace-scroll')) return;
      this.topScrolled = el.scrollTop > 8;
      if (this.toolbar.show) {
        const ttsAutoScroll = this.ttsSupported && ReaderTTS.state.playing
          && !ReaderTTS.state.paused
          && typeof ReaderTTS.isAutoScrolling === 'function'
          && ReaderTTS.isAutoScrolling();
        if (ttsAutoScroll) this.layoutToolbar();
        else this.hideToolbar();
      }
      if (!this.article) return;
      const nearBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 140;
      if (nearBottom) this.markRead();
    },

    // ------------------------------------------------------------------
    // 划词高亮引擎（M8 绝杀版 · document 事件委托，零 $refs / 零区域限制）
    // ------------------------------------------------------------------
    configureHighlighter() {
      Highlighter.configure({
        getParagraphText: (i) => (this.paragraphs[i] ? this.paragraphs[i].text : ''),
        getParagraphEl: (i) => document.querySelector(`[data-paragraph-index="${i}"]`),
      });

      // 单一通道 · 全局 mouseup / touchend 委托（M7 竞态根治 + M8 区域限制废除）：
      // 不再绑定 $refs.readerBody，也不再以 event.target 判定「是否在正文区」
      // —— macOS WKWebView 桌面原生容器中，拖拽划选松开鼠标时 event.target
      // 往往是根节点 HTMLDocument，任何基于 target 的区域判定都会误杀选区。
      // 现在唯一判据是 window.getSelection() 本身：非空选区 → 100% 弹条。
      // 刻意不监听 selectionchange —— WebKit 会在选区归一化瞬间将其误报为
      // 折叠态，触发 hideToolbar 造成工具条闪退。
      const onPointerReleased = (event) => {
        // 工具条自身的松手（三色按钮 / 批注按钮）：click 尚未触发，绝不收起
        if (event.target && event.target.closest && event.target.closest('.selection-toolbar')) {
          return;
        }
        // 记录落点：选区矩形不可得时（target 为根节点等）作为工具条落点兜底
        const pt = event.changedTouches && event.changedTouches[0]
          ? { x: event.changedTouches[0].clientX, y: event.changedTouches[0].clientY }
          : { x: event.clientX || 0, y: event.clientY || 0 };
        if (pt.x || pt.y) this._lastPointer = pt;
        clearTimeout(this._selDebounce);
        setTimeout(() => this.handleSelection(), 0);
        // 部分内核（含双击取词）的选区落地晚于 mouseup：稍后再校验一次
        this._selDebounce = setTimeout(() => this.handleSelection(), 140);
      };
      // M8 双重保险：显式 dblclick 通道 —— 双击取词在某些内核晚于 mouseup
      // 落地，这里再补一次延迟校验，确保双击单词 100% 弹出工具条
      const onDblClick = (event) => {
        if (event.target && event.target.closest && event.target.closest('.selection-toolbar')) {
          return;
        }
        clearTimeout(this._selDebounce);
        setTimeout(() => this.handleSelection(), 30);
        this._selDebounce = setTimeout(() => this.handleSelection(), 200);
      };
      document.addEventListener('mouseup', onPointerReleased);
      document.addEventListener('touchend', onPointerReleased);
      document.addEventListener('dblclick', onDblClick);

      // 滚动/缩放时工具条位置会失准，直接收起（阅读区滚动见 onWorkspaceScroll）
      window.addEventListener('resize', () => {
        this.hideToolbar();
        this.ttsRefresh();   // 窗口变化引起正文回流，伴读光标重新定位
      });

      // 激活批注变化时，同步正文 <mark> 的描边激活态
      this.$watch('activeAnnotationId', (id) => {
        document.querySelectorAll('mark[data-annotation-id]').forEach((m) => {
          m.classList.toggle('mark-active', parseInt(m.getAttribute('data-annotation-id'), 10) === id);
        });
      });
    },

    /** 划词落定处理（M8 绝杀版）：唯一判据是 window.getSelection() 本身。
     *  非空选区 → 100% 弹出工具条 + 即时翻译微卡片：
     *  - 选区可锚定段落（含智能吸附 / 文本匹配）→ 全部标记按钮可用；
     *  - 选区无法锚定（标题 / 特殊排版 / 译文区）→ 工具条照常弹出，
     *    「即时翻译」与「加入生词本」（直录通道）依旧 100% 可用。
     *  空白单击（无选区）→ 收起工具条。 */
    handleSelection() {
      const sel = window.getSelection();
      const selectedText = sel ? sel.toString().trim() : '';
      if (!selectedText) {
        // 空白单击：收起工具条（工具条自身的松手已在前一步排除）
        if (this.toolbar.show) this.hideToolbar();
        return;
      }

      // 先取 Range 几何：以 range.getBoundingClientRect() 精确锚定弹条位置
      let rect = null;
      try {
        rect = sel.getRangeAt(0).getBoundingClientRect();
      } catch (_) { /* 选区节点刚被重建分离：忽略，交由 capture / 落点兜底 */ }

      const capture = Highlighter.capture();
      if (capture && capture.error === 'cross-paragraph') {
        // mouseup 与延迟校验可能接连触发，1s 内只提示一次
        const now = Date.now();
        if (!this._lastCrossToast || now - this._lastCrossToast > 1000) {
          this._lastCrossToast = now;
          this.showToast('请选择同一段落内的文本进行标记', 'error');
        }
        if (this.toolbar.show) this.hideToolbar();
        return;
      }

      // 同一选区重复校验（mouseup + 140ms 兜底）：工具条已在位则不再重置，
      // 避免「先移出屏外再回位」造成的一帧闪烁
      const prev = this.pendingCapture;
      if (this.toolbar.show && prev && capture
          && prev.paragraph_index === capture.paragraph_index
          && prev.start_offset === capture.start_offset
          && prev.end_offset === capture.end_offset) {
        return;
      }

      // M8：capture 允许为 null —— 工具条照常弹出，即时翻译与直录生词不受影响
      this.pendingCapture = capture;
      this._lastSelection = selectedText;
      this.showToolbar(rect && (rect.width > 0 || rect.height > 0) ? rect : (capture ? capture.rect : null));
      // 划选即译 —— 单词出释义、句子出意译（结果由后端缓存兜底）
      this.translateSelection(selectedText);
    },

    showToolbar(rect) {
      // 工具条为 position:fixed，直接使用视口坐标；首次弹出先移出屏外渲染，
      // 才能在 nextTick 中测得真实宽度用于水平居中与边界收敛。
      // M8：选区矩形不可得（target 为根节点等）时以最近指针落点兜底。
      if (!rect || (!rect.left && !rect.top && !rect.width && !rect.height)) {
        const p = this._lastPointer || { x: Math.round(window.innerWidth / 2), y: 140 };
        rect = { left: p.x - 40, top: Math.max(64, p.y - 36), width: 80, height: 24 };
      }
      this._toolbarRect = rect;
      if (!this.toolbar.show) {
        this.toolbar = { show: true, x: -9999, y: -9999 };
      }
      this.layoutToolbar();
    },

    /** 依据选区实时矩形与工具条当前实际宽度重新计算落点。
     *  M7：优先重取当前选区的实时矩形 —— 朗读伴读自动滚动时工具条跟随选区
     *  移动而不错位；即时翻译微卡片异步展开 / 收起改变宽度时同样重新收敛边界。
     *  选区已消失时回退到捕获时存储的矩形。 */
    layoutToolbar() {
      this.scheduleUi(() => {
        let rect = this._toolbarRect;
        try {
          const sel = window.getSelection();
          if (sel && sel.rangeCount > 0 && sel.toString().trim()) {
            const live = sel.getRangeAt(0).getBoundingClientRect();
            if (live && (live.width > 0 || live.height > 0)) rect = live;
          }
        } catch (_) { /* 选区节点刚被分离：沿用捕获矩形 */ }
        if (!rect) return;
        // 选区已滚出视口（朗读自动滚动带离选区）：工具条失去意义，干净收起
        if (rect.bottom < 0 || rect.top > window.innerHeight) {
          this.hideToolbar();
          return;
        }
        const el = this.$refs.toolbar;
        const width = el ? el.offsetWidth : 230;
        const margin = 12;
        const x = Math.min(
          Math.max(rect.left + rect.width / 2, width / 2 + margin),
          window.innerWidth - width / 2 - margin
        );
        let y = rect.top - 52;
        if (y < 56) y = rect.bottom + 10;   // 顶栏(48px)之上放不下时，改到选区下方
        if (y < 56) y = 56;                 // 选区本身贴着顶栏时，钳制到顶栏下缘
        this.toolbar = { show: true, x, y };
      });
    },

    hideToolbar() {
      if (!this.toolbar.show) return;
      this.toolbar = { show: false, x: 0, y: 0 };
      this.pendingCapture = null;
      this._toolbarRect = null;
      // 同步收起即时翻译微卡片
      this.selTrans = { show: false, loading: false, source: '', text: '', engine: '', cached: false, error: '' };
    },

    // ------------------------------------------------------------------
    // 划词即时翻译微卡片（M7）：/api/translate/text
    // ------------------------------------------------------------------
    engineLabel(engine) {
      return { llm: 'LLM 精译', edge: 'Edge 引擎', offline: '离线词典' }[engine] || engine;
    },

    async translateSelection(text) {
      const trimmed = (text || '').trim();
      if (!trimmed) return;
      const seq = ++this._selTransSeq;
      // M8：方向自动检测 —— 选区含中文（如双语模式下划选译文）时自动中译英
      const direction = /[\u4e00-\u9fff]/.test(trimmed) ? 'zh2en' : 'en2zh';

      // 会话级去重：同一词句重复划选直接复用上次结果（后端缓存之外再省一次往返）
      if (this._selTransCache && this._selTransCache.key === trimmed) {
        this.selTrans = {
          show: true, loading: false, source: trimmed,
          text: this._selTransCache.text, engine: this._selTransCache.engine, cached: true, error: '',
        };
        this.layoutToolbar();
        return;
      }

      this.selTrans = { show: true, loading: true, source: trimmed, text: '', engine: '', cached: false, error: '' };
      this.layoutToolbar();
      try {
        const res = await fetch('/api/translate/text', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: trimmed, direction }),
        });
        const body = await res.json().catch(() => null);
        if (seq !== this._selTransSeq) return;   // 用户已改划其他选区：过期响应丢弃
        if (!res.ok) throw new Error((body && body.detail) || '翻译失败');
        const d = body.data || {};
        this.selTrans = {
          show: true, loading: false, source: trimmed,
          text: d.translation || '（暂无译文）', engine: d.engine || '', cached: !!d.cached, error: '',
        };
        this._selTransCache = { key: trimmed, text: d.translation, engine: d.engine };
      } catch (e) {
        if (seq !== this._selTransSeq) return;
        this.selTrans = { show: true, loading: false, source: trimmed, text: '', engine: '', cached: false, error: e.message || '翻译失败' };
      }
      this.layoutToolbar();
    },

    // ------------------------------------------------------------------
    // 中英双语对照排版（M7）：/api/translate/batch + translation_cache
    // ------------------------------------------------------------------
    async toggleBilingual() {
      this.bilingual = !this.bilingual;
      localStorage.setItem(LS_BILINGUAL, this.bilingual ? '1' : '0');
      if (this.bilingual) {
        await this.loadTranslations();
        this.showToast('双语对照已开启：中文译文呈现在每个英文段落下方');
      } else {
        this.showToast('已切回纯英文沉浸排版');
      }
    },

    /** 批量拉取当前文章全部正文段落的中文译文（分块渐进渲染）。
     *  长文一次全量请求既慢又易触发在线引擎限流：这里按 8 段一块顺序请求，
     *  每块到达即渲染（增量合并 bilingualMap），缓存命中的块毫秒级秒出。 */
    async loadTranslations() {
      if (!this.article) return;
      const targets = this.textParagraphs;
      if (!targets.length) return;
      const articleId = this.article.id;
      this.bilingualLoading = true;
      const CHUNK = 8;
      let totalCached = 0;
      try {
        for (let start = 0; start < targets.length; start += CHUNK) {
          // 用户已切文 / 关闭双语：立即终止后续块
          if (!this.article || this.article.id !== articleId || !this.bilingual) return;
          const slice = targets.slice(start, start + CHUNK);
          const res = await fetch('/api/translate/batch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ items: slice.map((p) => p.text), direction: 'en2zh' }),
          });
          const body = await res.json().catch(() => null);
          if (!res.ok) throw new Error((body && body.detail) || '翻译服务不可用');
          const items = (body.data && body.data.items) || [];
          const map = { ...this.bilingualMap };
          slice.forEach((p, i) => {
            if (items[i] && items[i].translation) map[p.index] = items[i].translation;
          });
          this.bilingualMap = map;   // 增量赋值：已渲染段落不重建，光标不跳动
          totalCached += (body.data && body.data.cached_count) || 0;
        }
        const total = targets.length;
        this.showToast(
          totalCached === total
            ? `双语对照就绪：${total} 段全部命中缓存，零消耗`
            : `双语对照就绪：共 ${total} 段（缓存命中 ${totalCached} 段）`
        );
      } catch (e) {
        this.showToast(e.message || '翻译服务不可用', 'error');
      } finally {
        this.bilingualLoading = false;
      }
    },

    // ------------------------------------------------------------------
    // 触感反馈（M4）：点击工具条 / 快捷菜单按钮后的轻微震颤
    // ------------------------------------------------------------------
    hapticFeedback(el) {
      if (!el || !el.classList) return;
      el.classList.remove('haptic');
      void el.offsetWidth;   // 强制 reflow，保证连续点击也能重放动画
      el.classList.add('haptic');
      el.addEventListener('animationend', () => el.classList.remove('haptic'), { once: true });
    },

    // ------------------------------------------------------------------
    // 主题 / 字号（无刷新切换）
    // ------------------------------------------------------------------
    setTheme(value) {
      this.theme = value;
      document.documentElement.setAttribute('data-theme', value);
      localStorage.setItem(LS_THEME, value);
    },

    setFontSize(size) {
      this.fontSize = size;
      document.documentElement.setAttribute('data-font-size', size);
      localStorage.setItem(LS_FONT_SIZE, size);
      this.ttsRefresh();   // 字号变化引起正文回流，伴读光标重新定位
    },

    // ------------------------------------------------------------------
    // 每日 6,000 词进度（M3：/api/stats 后端记账，取代 M1 的 localStorage）
    // ------------------------------------------------------------------
    /** M1/M2 期间进度存于 localStorage，M3 起改为后端记账。
     *  首次启动时一次性迁移旧数据（按后端已有进度补差），成功后清除本地键。 */
    async migrateLocalDaily() {
      let stored = null;
      try {
        stored = JSON.parse(localStorage.getItem(LS_DAILY) || 'null');
      } catch (_) { /* 忽略损坏数据 */ }
      if (!stored || stored.date !== todayKey() || !(Number(stored.words) > 0)) {
        localStorage.removeItem(LS_DAILY);
        return;
      }
      try {
        const res = await fetch('/api/stats/today');
        if (res.ok) {
          const d = (await res.json()).data || {};
          const delta = (Number(stored.words) || 0) - (Number(d.words_read) || 0);
          if (delta > 0) {
            await fetch('/api/stats/log-reading', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ words_count: delta }),
            });
          }
        }
        localStorage.removeItem(LS_DAILY);
      } catch (_) { /* 后端不可达：保留本地键，下次启动再迁移 */ }
    },

    /** 拉取今日进度（词数 + 目标）。后端不可达时保持当前值不动。 */
    async loadDaily() {
      try {
        const res = await fetch('/api/stats/today');
        if (!res.ok) return;
        const body = await res.json();
        const d = body.data || {};
        this.dailyWords = Number(d.words_read) || 0;
        if (d.daily_goal) this.dailyGoal = d.daily_goal;
      } catch (_) { /* 静默降级：进度条保持 0 */ }
    },

    /** 累加阅读词数：乐观更新 UI，随后以后端响应为准（跨标签页也一致）。 */
    async addWords(n) {
      if (!n || n <= 0) return;
      this.dailyWords += n;
      try {
        const res = await fetch('/api/stats/log-reading', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ words_count: n }),
        });
        if (!res.ok) throw new Error('打卡失败');
        const body = await res.json();
        if (body.data && body.data.words_read != null) {
          this.dailyWords = Number(body.data.words_read) || this.dailyWords;
          if (body.data.daily_goal) this.dailyGoal = body.data.daily_goal;
        }
      } catch (_) {
        this.showToast('打卡同步失败：无法连接后端服务', 'error');
      }
    },

    get dailyPct() {
      if (!this.dailyGoal) return 0;
      return Math.min(100, Math.round((this.dailyWords / this.dailyGoal) * 1000) / 10);
    },

    // ------------------------------------------------------------------
    // 阅读完成打卡：滚动到底部自动记录一次，也可手动点击
    // ------------------------------------------------------------------
    readLog() {
      try {
        return JSON.parse(localStorage.getItem(LS_READ_LOG) || '{}');
      } catch (_) {
        return {};
      }
    },

    refreshLoggedFlag() {
      const log = this.readLog();
      const ids = log[todayKey()] || [];
      this.articleLogged = !!(this.article && ids.includes(this.article.id));
    },

    markRead(force = false) {
      if (!this.article) return;
      if (this.articleLogged && !force) return;

      const log = this.readLog();
      const today = todayKey();
      const ids = log[today] || [];
      if (ids.includes(this.article.id)) {
        this.articleLogged = true;
        return;
      }
      ids.push(this.article.id);
      log[today] = ids;
      localStorage.setItem(LS_READ_LOG, JSON.stringify(log));

      this.addWords(this.article.word_count);
      this.articleLogged = true;
      this.showToast(`已完成阅读，+${this.fmtNum(this.article.word_count)} 词计入今日 ${this.fmtNum(this.dailyGoal)} 词目标 🎉`);
    },

    // ------------------------------------------------------------------
    // 文章：加载 / 打开 / 删除
    // ------------------------------------------------------------------
    async loadArticles() {
      try {
        const res = await fetch('/api/articles?page=1&limit=100');
        if (!res.ok) return;
        const body = await res.json();
        this.articles = (body.data && body.data.items) || [];
      } catch (_) {
        this.showToast('无法连接后端服务，请确认 python main.py 正在运行', 'error');
      }
    },

    async openArticle(id, focusAnnotationId = null) {
      this.loadingArticle = true;
      try {
        const res = await fetch(`/api/articles/${id}`);
        if (!res.ok) {
          const err = await res.json().catch(() => null);
          throw new Error((err && err.detail) || '文章加载失败');
        }
        const body = await res.json();
        this.article = body.data;
        this.paragraphs = body.data.paragraphs || [];
        // M7 双语对照：切文即重置译文表；双语开关已开启时自动加载本文译文
        this.bilingualMap = {};
        if (this.bilingual) this.loadTranslations();
        // _savedNote 记录已同步到后端的笔记基线，用于失焦时跳过无变化请求
        this.annotations = (body.data.annotations || []).map((a) => ({
          ...a,
          _savedNote: a.note_content,
          aiOpen: false,      // M3：AI 拆解面板展开态
          aiLoading: false,   // M3：AI 分析请求进行中
          aiError: '',        // M3：AI 分析错误信息
        }));
        this.activeAnnotationId = focusAnnotationId || null;
        this.pendingFocusAnnotationId = focusAnnotationId;
        this.refreshLoggedFlag();
        this.loadArticleVocab(id);   // 右栏精读面板的生词卡片
        // 朗读引擎：切换文章即停止播放并重建句级播放清单
        if (this.ttsSupported) {
          ReaderTTS.stop();
          ReaderTTS.load(this.paragraphs);
        }
        // 滚动容器归零（桌面三栏布局：滚动发生在 .workspace-scroll 内部）
        this.scheduleUi(() => {
          const sc = this.$refs.readerScroll;
          if (sc) sc.scrollTop = 0;
        });
        // 段落 DOM 就绪后挂载高亮（刷新后不漂移）
        this.renderMarksWhenReady();
        // Sprint B 旧词复现：段落 DOM 就绪后为生词本旧词加虚线标记
        this.scheduleUi(() => {
          if (this.recurrLemmaSet.size) {
            this.renderRecurrMarksWhenReady();
          }
        });
      } catch (e) {
        this.showToast(e.message || '文章加载失败', 'error');
      } finally {
        this.loadingArticle = false;
      }
    },

    async deleteArticle(id) {
      const target = this.articles.find((a) => a.id === id);
      const name = target ? `《${target.title}》` : '该文章';
      if (!window.confirm(`确定删除 ${name} 吗？\n其关联的高亮与生词将一并删除，且不可恢复。`)) return;

      try {
        const res = await fetch(`/api/articles/${id}`, { method: 'DELETE' });
        if (!res.ok) throw new Error('删除失败');
        if (this.article && this.article.id === id) {
          this.article = null;
          this.paragraphs = [];
          this.annotations = [];
          this.articleVocab = [];
          this.bilingualMap = {};   // M7：同步清空双语译文表
        }
        if (this.ttsSupported) {
          ReaderTTS.stop();
        }
        await this.loadArticles();
        this.refreshVocabCount();   // 级联删除生词后刷新徽标
        this.showToast('文章已删除');
      } catch (e) {
        this.showToast(e.message || '删除失败', 'error');
      }
    },

    // ------------------------------------------------------------------
    // 导入弹窗
    // ------------------------------------------------------------------
    openImport() {
      this.importForm = { url: '', title: '', content: '' };
      this.importFile = null;
      this.fileDragover = false;
      this.importError = '';
      this.importing = false;
      this.showImport = true;
      this.scheduleUi(() => {
        const el = document.querySelector('#import-first-input');
        if (el) el.focus();
      });
    },

    /** 切换导入标签：离开 file 页时清空拖拽悬停态。 */
    switchImportTab(value) {
      this.importTab = value;
      this.fileDragover = false;
    },

    /** 文件选择器 onChange。 */
    onFilePicked(event) {
      const input = event.target;
      const file = input.files && input.files[0];
      input.value = '';   // 允许重复选择同一文件
      if (file) this.acceptImportFile(file);
    },

    /** 上传框 drop 事件。 */
    onFileDrop(event) {
      this.fileDragover = false;
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) this.acceptImportFile(file);
    },

    /** 校验并接收待上传文件（扩展名白名单 + 20MB 上限，与后端一致）。 */
    acceptImportFile(file) {
      const ok = /\.(epub|pdf|txt|md|markdown)$/i.test(file.name);
      if (!ok) {
        this.showToast('仅支持 .epub / .pdf / .txt / .md 文件', 'error');
        return;
      }
      if (file.size > 20 * 1024 * 1024) {
        this.showToast(`文件过大（${Math.round(file.size / 1024 / 1024)} MB），上限 20 MB`, 'error');
        return;
      }
      this.importFile = file;
      this.importError = '';
      // 自动用文件名（去扩展名）预填标题，用户仍可修改
      if (!this.importForm.title) {
        this.importForm.title = file.name.replace(/\.(epub|pdf|txt|md|markdown)$/i, '');
      }
    },

    /** 阅读区整页拖拽导入：拖文件进窗口任意位置即自动打开导入弹窗并落位。 */
    setupReaderDragImport() {
      let dragDepth = 0;
      window.addEventListener('dragenter', (e) => {
        if (!e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) return;
        dragDepth += 1;
        // 直接打开导入弹窗并预选 file 标签，让用户看到上传落位框
        if (!this.showImport) {
          this.importTab = 'file';
          this.importForm = { url: '', title: '', content: '' };
          this.showImport = true;
        }
      });
      window.addEventListener('dragleave', () => {
        dragDepth = Math.max(0, dragDepth - 1);
        if (dragDepth === 0) this.fileDragover = false;
      });
      window.addEventListener('dragover', (e) => e.preventDefault());
      window.addEventListener('drop', (e) => {
        e.preventDefault();
        dragDepth = 0;
        this.fileDragover = false;
        // 未打开弹窗时的兜底（dragenter 已打开则跳过）
        const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (file && !this._dropHandled) {
          this.importTab = 'file';
          this.showImport = true;
          this.acceptImportFile(file);
        }
        this._dropHandled = false;
      });
      // 弹窗内的 drop 交给 x-ref=dropZone 处理并标记，避免重复接收
      document.addEventListener('drop', (e) => {
        if (e.target && e.target.closest && e.target.closest('[data-drop-zone]')) {
          this._dropHandled = true;
        }
      }, true);
    },

    async submitImport() {
      this.importError = '';
      // file 标签页：multipart 上传，走独立通道
      if (this.importTab === 'file') return this.submitImportFile();

      this.importing = true;
      const isUrl = this.importTab === 'url';
      const payload = {
        type: this.importTab,
        url: isUrl ? this.importForm.url.trim() : undefined,
        title: this.importForm.title.trim() || undefined,
        content: isUrl ? undefined : this.importForm.content,
      };

      try {
        const res = await fetch('/api/articles/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const body = await res.json().catch(() => null);

        if (!res.ok) {
          // FastAPI 校验错误为 detail 数组，业务错误为字符串，统一转成友好文案
          let msg = '导入失败，请检查输入内容。';
          if (body && body.detail) {
            msg = Array.isArray(body.detail)
              ? body.detail.map((d) => d.msg || JSON.stringify(d)).join('；')
              : String(body.detail);
          }
          this.importError = msg;
          if (isUrl) {
            this.importError += '（提示：也可改用「纯文本 / Markdown」粘贴导入）';
          }
          return;
        }

        const article = body.data;
        this.showImport = false;
        await this.loadArticles();
        await this.openArticle(article.id);
        this.showToast(`导入成功：${article.title}（${this.fmtNum(article.word_count)} 词）`);
      } catch (e) {
        this.importError = e.message || '网络错误，导入失败。';
      } finally {
        this.importing = false;
      }
    },

    /** 本地文件上传导入（Sprint A · 功能 2）：multipart/form-data → /api/articles/import-file。 */
    async submitImportFile() {
      if (!this.importFile) {
        this.importError = '请先选择或拖入一个文件（.epub / .pdf / .txt / .md）。';
        return;
      }
      this.importing = true;
      try {
        const fd = new FormData();
        fd.append('file', this.importFile, this.importFile.name);
        if (this.importForm.title.trim()) fd.append('title', this.importForm.title.trim());

        const res = await fetch('/api/articles/import-file', { method: 'POST', body: fd });
        const body = await res.json().catch(() => null);
        if (!res.ok) {
          const detail = body && body.detail;
          this.importError = Array.isArray(detail)
            ? detail.map((d) => d.msg || JSON.stringify(d)).join('；')
            : String(detail || '上传导入失败，请重试。');
          return;
        }
        const article = body.data;
        this.showImport = false;
        this.importFile = null;
        await this.loadArticles();
        await this.openArticle(article.id);
        this.showToast(`导入成功：${article.title}（${this.fmtNum(article.word_count)} 词）`);
      } catch (e) {
        this.importError = e.message || '网络错误，上传失败。';
      } finally {
        this.importing = false;
      }
    },

    // ------------------------------------------------------------------
    // 剪贴板链接监听（Sprint A · 功能 5）
    // ------------------------------------------------------------------
    /** 窗口重获焦点时安全嗅探剪贴板文本：
     *  - 剪贴板权限不可用 / 非文本内容 → 静默跳过（零打扰）；
     *  - 检测到 http/https 链接且未导入过、未提示过 → 右下角轻柔 Toast。 */
    async sniffClipboardLink() {
      if (this.showImport || this.showVocab) return;   // 弹层打开时不打扰
      if (!navigator.clipboard || !navigator.clipboard.readText) return;
      let text = '';
      try {
        text = await navigator.clipboard.readText();
      } catch (_) {
        return;   // 权限拒绝 / 非聚焦 / 非文本：完全静默
      }
      const url = this.extractUrl(text);
      if (!url) return;
      // 与当前已导入文章 URL 去重（列表内已有同链接不再提示）
      if (this.articles.some((a) => (a.source_url || '').replace(/\/+$/, '') === url.replace(/\/+$/, ''))) return;
      // 会话内已提示过同一链接：不重复打扰
      if (url === this._lastClipboardUrl) return;

      this._lastClipboardUrl = url;
      this.clipboardTip = { show: true, url };
      clearTimeout(this._clipboardTimer);
      this._clipboardTimer = setTimeout(() => {
        this.clipboardTip.show = false;
      }, 10000);
    },

    /** 从任意文本中提取首个 http/https 链接（长度截断防病态长串）。 */
    extractUrl(text) {
      const m = /https?:\/\/[^\s<>"'）)\]]+/i.exec((text || '').slice(0, 4000));
      if (!m) return '';
      return m[0].replace(/[.,;:!?]+$/, '');
    },

    /** 关闭剪贴板提示（用户主动忽略）。 */
    dismissClipboardTip() {
      this.clipboardTip.show = false;
      clearTimeout(this._clipboardTimer);
    },

    /** 一键导入剪贴板链接：关闭提示 → 复用 URL 导入通道。 */
    async importFromClipboard() {
      const url = this.clipboardTip.url;
      this.dismissClipboardTip();
      if (!url) return;
      // 打开导入弹窗并预填 URL，让用户确认后一键抓取（导入中状态自动复用 importing）
      this.importForm = { url, title: '', content: '' };
      this.importTab = 'url';
      this.importError = '';
      this.showImport = true;
    },

    // ------------------------------------------------------------------
    // 高亮与批注：创建 / 删除 / 保存（M2 + M4 触感与联动刷新）
    // ------------------------------------------------------------------
    /** 等待 x-if/x-for 完成段落 DOM 渲染后，再整篇挂载高亮（避免 $nextTick 竞态）。
     *  用 setTimeout 而非 requestAnimationFrame：后台标签页中 rAF 会被暂停。 */
    renderMarksWhenReady(attempts = 40) {
      this.scheduleUi(() => {
        const expected = this.textParagraphs.length;   // 仅正文段落承载划词锚点
        const rendered = document.querySelectorAll('[data-paragraph-index]').length;
        if (expected > 0 && rendered >= expected) {
          Highlighter.renderAll(this.paragraphs, this.annotations);
          // 生词本「定位原句」：高亮挂载完成后滚动聚焦对应高亮与批注卡片
          if (this.pendingFocusAnnotationId) {
            const id = this.pendingFocusAnnotationId;
            this.pendingFocusAnnotationId = null;
            this.activeAnnotationId = id;
            this.openNotes('notes');
            Highlighter.scrollToAnnotation(id);
            const card = document.getElementById(`note-card-${id}`);
            if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
          }
        } else if (attempts > 0) {
          setTimeout(() => this.renderMarksWhenReady(attempts - 1), 25);
        }
      });
    },

    /** Sprint B：等待段落 DOM 就绪后挂载旧词复现虚线（与高亮渲染时序解耦）。 */
    renderRecurrMarksWhenReady(attempts = 40) {
      this.scheduleUi(() => {
        const expected = this.textParagraphs.length;
        const rendered = document.querySelectorAll('[data-paragraph-index]').length;
        if (expected > 0 && rendered >= expected) {
          this.renderRecurrMarks();
        } else if (attempts > 0) {
          setTimeout(() => this.renderRecurrMarksWhenReady(attempts - 1), 25);
        }
      });
    },

    /**
     * 创建批注（M4：captureOverride 支持段落快捷菜单等非选区来源；
     * silentToast 供调用方自定义提示文案）。
     * M8：capture 为空（选区未锚定到段落）时，「生词」走直录通道兜底，
     * 其余标记类型给出明确提示 —— 工具条不静默失效。
     */
    async createAnnotation(type, focusNote = false, captureOverride = null, silentToast = false) {
      const capture = captureOverride || this.pendingCapture;
      if (!this.article) {
        this.hideToolbar();
        return;
      }
      if (!capture) {
        if (type === 'vocab') {
          await this.createVocabDirect();
          return;
        }
        this.showToast('该选区无法锚定到段落：仅支持即时翻译与加入生词本', 'error');
        return;
      }

      try {
        const res = await fetch('/api/annotations', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            article_id: this.article.id,
            highlight_type: type,
            paragraph_index: capture.paragraph_index,
            start_offset: capture.start_offset,
            end_offset: capture.end_offset,
            selected_text: capture.selected_text,
            context_prefix: capture.context_prefix,
            context_suffix: capture.context_suffix,
            note_content: '',
          }),
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) {
          throw new Error((body && body.detail) || '标记失败');
        }

        const annotation = body.data;
        annotation._savedNote = annotation.note_content; // 笔记同步基线
        this.annotations.push(annotation);
        this.hideToolbar();
        window.getSelection().removeAllRanges();

        // 增量重渲染该段落
        this.scheduleUi(() => {
          Highlighter.renderOne(annotation.paragraph_index, this.paragraphs, this.annotations);
          this.ttsRefresh();   // 段落 DOM 被重建，重放朗读高亮
        });

        // 按需呼出：标记后自动展开精读栏并聚焦新卡片
        this.openNotes('notes');

        if (type === 'vocab') {
          this.refreshVocabCount();
          this.loadArticleVocab(this.article.id);
          this.loadRecurrLemmas();   // Sprint B：新词入库即刷新旧词复现集合
          if (!silentToast) this.showToast(`「${annotation.selected_text}」已标记为生词并加入生词本`);
        } else if (!silentToast) {
          this.showToast(type === 'complex_sentence' ? '已标记为长难句' : '已标记为好句');
        }
        this.activeAnnotationId = annotation.id;

        // 「添加批注」入口：创建后聚焦右侧卡片笔记输入框
        if (focusNote) {
          this.notesTab = 'notes';
          this.scheduleUi(() => {
            const card = document.getElementById(`note-card-${annotation.id}`);
            if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
            const textarea = document.getElementById(`note-textarea-${annotation.id}`);
            if (textarea) textarea.focus();
          });
        }
      } catch (e) {
        this.showToast(e.message || '标记失败', 'error');
        this.hideToolbar();
      }
    },

    /** 工具条标记入口：先给按钮一个触感震颤，再创建批注。 */
    markFromToolbar(type, event) {
      this.hapticFeedback(event && event.currentTarget);
      this.createAnnotation(type);
    },

    /** M8 直录生词：选区未锚定到段落（标题 / 特殊排版 / 译文区）时，
     *  「加入生词本」依旧 100% 可用 —— 不经批注表直接写入生词本，
     *  并自动带入划词微卡片的译文作为释义。同文章同词由后端幂等去重。 */
    async createVocabDirect() {
      const word = (this._lastSelection || this.selTrans.source || '').trim();
      if (!word || !this.article) {
        this.showToast('请先打开文章后再收藏生词', 'error');
        return;
      }
      try {
        const res = await fetch('/api/vocabulary', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            article_id: this.article.id,
            word: word.slice(0, 80),
            sentence_context: word.slice(0, 500),
            definition: (this.selTrans && this.selTrans.show && this.selTrans.text) || '',
          }),
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) throw new Error((body && body.detail) || '生词收藏失败');
        this.hideToolbar();
        window.getSelection().removeAllRanges();
        this.refreshVocabCount();
        this.loadArticleVocab(this.article.id);
        this.loadRecurrLemmas();   // Sprint B：直录生词同样刷新复现集合
        const dup = body && body.message === 'Vocabulary already exists';
        this.showToast(dup ? `「${word}」已在生词本中` : `「${word}」已加入生词本`);
      } catch (e) {
        this.showToast(e.message || '生词收藏失败', 'error');
      }
    },

    /** 工具条「添加批注」：按选区长度智能选择类型（短选区→生词，长选区→长难句）。 */
    createAnnotationSmart(event) {
      this.hapticFeedback(event && event.currentTarget);
      const capture = this.pendingCapture;
      const words = capture ? (capture.selected_text.match(/[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*/g) || []).length : 0;
      this.createAnnotation(words <= 3 ? 'vocab' : 'complex_sentence', true);
    },

    /** 段落快捷菜单：整段标记为好句（无需手动划选）。 */
    markWholeParagraph(p, event) {
      this.hapticFeedback(event && event.currentTarget);
      if (!this.article || !p || !p.text) return;
      const capture = {
        paragraph_index: p.index,
        start_offset: 0,
        end_offset: p.text.length,
        selected_text: p.text,
        context_prefix: '',
        context_suffix: '',
      };
      this.createAnnotation('good_sentence', false, capture, true);
      this.showToast(`已将第 ${p.index + 1} 段整段标记为好句`);
    },

    /** 段落快捷菜单：复制段落纯文本（剪贴板 API 不可用时 execCommand 兜底）。 */
    async copyParagraph(p, event) {
      this.hapticFeedback(event && event.currentTarget);
      if (!p || !p.text) return;
      let ok = false;
      try {
        await navigator.clipboard.writeText(p.text);
        ok = true;
      } catch (_) {
        try {
          const ta = document.createElement('textarea');
          ta.value = p.text;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          ok = document.execCommand('copy');
          ta.remove();
        } catch (_) { ok = false; }
      }
      this.showToast(
        ok ? `已复制第 ${p.index + 1} 段` : '复制失败：未获得剪贴板权限',
        ok ? 'success' : 'error'
      );
    },

    async deleteAnnotation(annotation) {
      if (!window.confirm(`删除这条${this.typeLabel(annotation.highlight_type)}高亮及其批注吗？${annotation.highlight_type === 'vocab' ? '\n关联的生词本词条也会一并删除。' : ''}`)) {
        return;
      }
      try {
        const res = await fetch(`/api/annotations/${annotation.id}`, { method: 'DELETE' });
        if (!res.ok) throw new Error('删除失败');
        this.annotations = this.annotations.filter((a) => a.id !== annotation.id);
        if (this.activeAnnotationId === annotation.id) this.activeAnnotationId = null;
        this.scheduleUi(() => {
          Highlighter.renderOne(annotation.paragraph_index, this.paragraphs, this.annotations);
          this.ttsRefresh();
        });
        if (annotation.highlight_type === 'vocab') {
          this.refreshVocabCount();
          if (this.article) this.loadArticleVocab(this.article.id);
        }
        this.showToast('高亮已删除');
      } catch (e) {
        this.showToast(e.message || '删除失败', 'error');
      }
    },

    async saveNote(annotation) {
      // 内容未变化则跳过请求
      if (annotation._savedNote === annotation.note_content) return;
      try {
        const res = await fetch(`/api/annotations/${annotation.id}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ note_content: annotation.note_content }),
        });
        if (!res.ok) throw new Error('批注保存失败');
        annotation._savedNote = annotation.note_content;
        this.showToast('批注已保存');
      } catch (e) {
        this.showToast(e.message || '批注保存失败', 'error');
      }
    },

    /** 点击正文 <mark>：按需呼出精读栏并滚动聚焦对应卡片。 */
    activateFromMark(annotationId) {
      this.openNotes('notes');
      this.activeAnnotationId = annotationId;
      this.scheduleUi(() => {
        const card = document.getElementById(`note-card-${annotationId}`);
        if (card) {
          card.scrollIntoView({ behavior: 'smooth', block: 'center' });
          card.classList.remove('note-card-flash');
          void card.offsetWidth;
          card.classList.add('note-card-flash');
          card.addEventListener('animationend', () => card.classList.remove('note-card-flash'), { once: true });
        }
      });
    },

    /** 点击右侧批注卡片：左侧正文对应高亮闪烁聚焦。 */
    focusHighlight(annotation) {
      this.activeAnnotationId = annotation.id;
      Highlighter.scrollToAnnotation(annotation.id);
    },

    onReaderClick(event) {
      // Sprint B 旧词：点击复现词轻提示释义（不干扰 mark 点击链路）
      if (this.showRecurrTip(event)) return;
      const mark = event.target.closest('mark[data-annotation-id]');
      if (mark) {
        this.activateFromMark(parseInt(mark.getAttribute('data-annotation-id'), 10));
      } else if (this.activeAnnotationId !== null) {
        this.activeAnnotationId = null;
      }
      // Sprint B 盲听模式：点击正文段落临时揭开 3 秒核对
      this.blindPeek(event);
    },

    /** Sprint B：旧词复现词悬停即提示释义（点击亦可）。 */
    onReaderHover(event) {
      if (this.recurrTip.show) return;   // 提示已展示时避免闪烁重定位
      this.showRecurrTip(event);
    },

    // 批注展示工具
    get sortedNotes() {
      return [...this.annotations].sort(
        (a, b) => a.paragraph_index - b.paragraph_index || a.start_offset - b.start_offset
      );
    },

    typeLabel(type) {
      return { vocab: '生词', complex_sentence: '长难句', good_sentence: '好句' }[type] || type;
    },

    /** 批注卡片左缘状态色条：黄=生词 / 绿=长难句 / 蓝=好句。 */
    edgeClass(type) {
      return {
        vocab: 'bg-yellow-400',
        complex_sentence: 'bg-green-500',
        good_sentence: 'bg-blue-500',
      }[type] || 'bg-gray-300';
    },

    statusLabel(status) {
      return { 0: '未掌握', 1: '复习中', 2: '已掌握' }[status] || '未掌握';
    },

    /** 生词卡片左缘色条：跟随掌握状态。 */
    statusEdgeClass(status) {
      return { 0: 'bg-amber-400', 1: 'bg-blue-400', 2: 'bg-green-500' }[status] || 'bg-amber-400';
    },

    // ------------------------------------------------------------------
    // 右栏生词卡片（M4）：当前文章维度的生词
    // ------------------------------------------------------------------
    async loadArticleVocab(articleId) {
      if (!articleId) return;
      try {
        const res = await fetch(`/api/vocabulary?page=1&limit=100&article_id=${articleId}`);
        if (!res.ok) return;
        const body = await res.json();
        this.articleVocab = ((body.data && body.data.items) || []).map((it) => ({
          ...it,
          _savedDef: it.definition || '',
        }));
      } catch (_) { /* 静默：不打扰阅读 */ }
    },

    async refreshVocabCount() {
      try {
        const res = await fetch('/api/vocabulary?page=1&limit=1');
        if (!res.ok) return;
        const body = await res.json();
        this.vocabTotalBadge = (body.data && body.data.total) || 0;
      } catch (_) { /* 静默 */ }
    },

    /** 右栏生词卡：点击原句定位。本文内直接聚焦高亮，跨文则打开对应文章。 */
    locateVocab(v) {
      if (!v.article_id) return;
      if (this.article && this.article.id === v.article_id) {
        if (!v.annotation_id) return;
        this.openNotes('notes');
        this.activeAnnotationId = v.annotation_id;
        Highlighter.scrollToAnnotation(v.annotation_id);
      } else {
        this.openNotes('notes');
        this.openArticle(v.article_id, v.annotation_id || null);
      }
    },

    // ------------------------------------------------------------------
    // 生词本抽屉（M3）：/api/vocabulary 增查与 CSV 导出
    // ------------------------------------------------------------------
    async openVocab() {
      this.showVocab = true;
      this.vocabPage = 1;
      await this.loadVocab();
    },

    buildVocabQuery() {
      const params = new URLSearchParams();
      params.set('page', String(this.vocabPage));
      params.set('limit', String(this.vocabLimit));
      if (this.vocabFilterArticle !== 'all') params.set('article_id', this.vocabFilterArticle);
      if (this.vocabFilterStatus !== 'all') params.set('review_status', this.vocabFilterStatus);
      return params.toString();
    },

    async loadVocab(append = false) {
      this.vocabLoading = true;
      try {
        const res = await fetch('/api/vocabulary?' + this.buildVocabQuery());
        if (!res.ok) throw new Error('生词本加载失败');
        const body = await res.json();
        const items = ((body.data && body.data.items) || []).map((it) => ({
          ...it,
          _savedDef: it.definition || '',  // 释义同步基线，失焦时跳过无变化请求
        }));
        this.vocabTotal = (body.data && body.data.total) || 0;
        this.vocabItems = append ? this.vocabItems.concat(items) : items;
        this.vocabTotalBadge = this.vocabTotal;   // 同步侧栏徽标
      } catch (e) {
        this.showToast(e.message || '生词本加载失败', 'error');
      } finally {
        this.vocabLoading = false;
      }
    },

    onVocabFilterChange() {
      this.vocabPage = 1;
      this.loadVocab();
    },

    setVocabStatusFilter(value) {
      if (this.vocabFilterStatus === value) return;
      this.vocabFilterStatus = value;
      this.onVocabFilterChange();
    },

    async loadMoreVocab() {
      this.vocabPage += 1;
      await this.loadVocab(true);
    },

    /** 标记掌握状态：乐观更新，失败回滚（右栏卡片与抽屉共用）。 */
    async setVocabStatus(v, status) {
      if (v.review_status === status) return;
      const prev = v.review_status;
      v.review_status = status;
      try {
        const res = await fetch(`/api/vocabulary/${v.id}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ review_status: status }),
        });
        if (!res.ok) throw new Error('状态更新失败');
        const body = await res.json();
        if (body.data && body.data.updated_at) v.updated_at = body.data.updated_at;
      } catch (e) {
        v.review_status = prev;
        this.showToast(e.message || '状态更新失败', 'error');
      }
    },

    /** 保存释义笔记（内容未变化则跳过请求）。 */
    async saveVocabDefinition(v) {
      if (v._savedDef === v.definition) return;
      try {
        const res = await fetch(`/api/vocabulary/${v.id}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ definition: v.definition || '' }),
        });
        if (!res.ok) throw new Error('释义保存失败');
        v._savedDef = v.definition;
        // 同步右栏精读面板中的同一词条（若在列）
        const mirror = this.articleVocab.find((x) => x.id === v.id);
        if (mirror) {
          mirror.definition = v.definition;
          mirror._savedDef = v.definition;
        }
        this.showToast('释义已保存');
      } catch (e) {
        this.showToast(e.message || '释义保存失败', 'error');
      }
    },

    /** 点击原句：关闭抽屉并打开所属文章，聚焦对应高亮。 */
    jumpToVocabSource(v) {
      if (!v.article_id) return;
      this.showVocab = false;
      this.openNotes('notes');
      this.openArticle(v.article_id, v.annotation_id || null);
    },

    /** 一键下载 CSV（带当前筛选条件；后端生成 UTF-8 BOM，Excel / Anki 无乱码）。 */
    async exportVocabCsv() {
      this.vocabExporting = true;
      try {
        const params = new URLSearchParams();
        if (this.vocabFilterArticle !== 'all') params.set('article_id', this.vocabFilterArticle);
        if (this.vocabFilterStatus !== 'all') params.set('review_status', this.vocabFilterStatus);
        const qs = params.toString();
        const res = await fetch('/api/vocabulary/export/csv' + (qs ? '?' + qs : ''));
        if (!res.ok) throw new Error('导出失败');

        const blob = await res.blob();
        let filename = `vocabulary_${todayKey().replace(/-/g, '')}.csv`;
        const cd = res.headers.get('Content-Disposition');
        if (cd) {
          const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
          if (m) filename = decodeURIComponent(m[1]);
        }
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        this.showToast(`已导出 ${filename}（UTF-8 BOM，Excel / Numbers / Anki 可直接打开）`);
      } catch (e) {
        this.showToast(e.message || '导出失败', 'error');
      } finally {
        this.vocabExporting = false;
      }
    },

    // ------------------------------------------------------------------
    // AI 精读助手（M3）：长难句 S-V-O 拆解 / 意译 / 从句 / 同义替换
    // ------------------------------------------------------------------
    /** 提取段落中包含 [start, end) 的完整句子（与后端 extract_sentence_context 同规则）。 */
    sentenceAround(paragraphIndex, start, end) {
      const p = this.paragraphs[paragraphIndex];
      if (!p || !p.text) return '';
      const text = p.text;
      const bound = /[.!?…]+["'”’)\]]*\s/g;

      let segStart = 0;
      let m;
      const reHead = new RegExp(bound.source, 'g');
      while ((m = reHead.exec(text.slice(0, start)))) segStart = m.index + m[0].length;

      let segEnd = text.length;
      const reTail = new RegExp(bound.source, 'g');
      const tailMatch = reTail.exec(text.slice(end));
      if (tailMatch) segEnd = end + tailMatch.index + tailMatch[0].length - 1; // 去掉终止符后的空白

      return text.slice(segStart, segEnd).trim();
    },

    /** 展开/收起 AI 分析面板：首次展开时若无本地缓存则发起分析请求。 */
    async toggleAI(a) {
      if (a.aiOpen) {
        a.aiOpen = false;
        return;
      }
      a.aiOpen = true;
      if (a.ai_analysis) return; // 文章详情已带缓存结果，零请求直接渲染
      await this.requestAI(a);
    },

    /** 请求 AI 分析（后端命中 annotations.ai_analysis_json 缓存时不消耗 Token）。 */
    async requestAI(a) {
      a.aiLoading = true;
      a.aiError = '';
      try {
        // 优先分析完整原句（选区可能只是从句片段），超长时回退到选中文本
        let sentence = this.sentenceAround(a.paragraph_index, a.start_offset, a.end_offset);
        if (!sentence || sentence.length > 3800) sentence = a.selected_text;

        const res = await fetch('/api/ai/analyze-sentence', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ sentence, annotation_id: a.id }),
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) {
          throw new Error((body && body.detail) || 'AI 分析失败');
        }
        a.ai_analysis = body.data;
      } catch (e) {
        a.aiError = e.message || 'AI 分析失败，请稍后重试';
      } finally {
        a.aiLoading = false;
      }
    },

    // ------------------------------------------------------------------
    // 弹层辅助
    // ------------------------------------------------------------------
    onEscape() {
      if (this.openMenu) {
        this.openMenu = null;
        return;
      }
      if (this.toolbar.show) this.hideToolbar();
      else if (this.showImport) this.showImport = false;
      else if (this.showVocab) this.showVocab = false;
    },

    showToast(message, type = 'success') {
      this.toast = { show: true, message, type };
      clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => {
        this.toast.show = false;
      }, 3200);
    },

    // ------------------------------------------------------------------
    // 展示工具
    // ------------------------------------------------------------------
    fmtNum(n) {
      return Number(n || 0).toLocaleString('en-US');
    },

    fmtDate(iso) {
      if (!iso) return '';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return iso;
      return d.toLocaleDateString('zh-CN', { year: 'numeric', month: 'short', day: 'numeric' });
    },

    domainOf(url) {
      try {
        return new URL(url).hostname.replace(/^www\./, '');
      } catch (_) {
        return url;
      }
    },

    formatLabel(fmt) {
      return { url: '网页抓取', markdown: 'Markdown', plain_text: '纯文本', pdf: 'PDF 文献', epub: 'EPUB 电子书' }[fmt] || fmt;
    },
  };
}

// 暴露为全局函数，供 index.html 中 x-data="readerApp()" 使用
window.readerApp = readerApp;
