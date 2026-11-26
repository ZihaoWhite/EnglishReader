# EnglishReader 本地英文精读与生词本应用架构设计与开发规范 (PLAN.md)

> **目标受众**：供 AI 编码工具（如 OpenCode）严格依循执行，也供人类开发者进行阶段性 Code Review。
> **核心原则**：零编译（No Node.js / No Webpack）、即插即拔（全量数据保留在移动硬盘 `./data/` 目录）、轻量高内聚、高可维护性。

---

## 1. 项目架构与目录结构

### 1.1 目录组织

```text
ReadingApp/
├── PLAN.md                     # 本架构与开发规范文档
├── requirements.txt            # Python 后端依赖
├── main.py                     # 应用主入口 (启动 FastAPI & 挂载路由与静态资源)
├── config.py                   # 环境变量与应用配置 (LLM API Key, Base URL, 数据路径)
├── data/                       # 动态持久化数据 (Git 忽略，跟随移动硬盘)
│   ├── reader.db               # SQLite 数据库文件
│   └── exports/                # 导出的 CSV / 备份目录
├── app/
│   ├── __init__.py
│   ├── database.py             # SQLite 连接池与 session 管理 (sqlite3 / 辅助工具)
│   ├── models.py               # Pydantic Schema 模型 (请求与响应校验)
│   ├── parsers/                # 正文解析与清洗模块
│   │   ├── __init__.py
│   │   ├── extractor.py        # trafilatura / readability 网页正文抓取
│   │   └── text_cleaner.py     # 纯文本/Markdown 预处理与分段处理
│   ├── routers/                # RESTful API 路由模块
│   │   ├── __init__.py
│   │   ├── articles.py         # 文章管理接口 (导入、正文提取、列表、读取)
│   │   ├── annotations.py      # 高亮与右侧边栏批注接口
│   │   ├── vocabulary.py       # 生词本与 CSV 导出接口
│   │   ├── stats.py            # 今日阅读进度与词数统计接口
│   │   └── ai_assist.py        # 兼容 OpenAI 格式的长难句/生词 AI 分析接口
│   └── services/               # 核心业务逻辑实现
│       ├── __init__.py
│       ├── llm_service.py      # LLM 客户端调用 (长难句结构、意译、同义替换)
│       └── export_service.py   # CSV 生词本导出服务
└── static/                     # 前端单页静态资源托管
    ├── index.html              # 主单页应用 HTML (主阅读区 + 批注边栏 + 生词本弹窗/视图)
    ├── css/
    │   └── custom.css          # 自定义细节补充样式 (如滚动条、三色选区背景透明度等)
    └── js/
        ├── app.js              # Alpine.js 主控制台与全局状态管理
        ├── highlighter.js      # 文本划词选区计算、DOM 挂载与坐标定位方案
        └── api.js              # Fetch API 网络请求封装
```

### 1.2 `requirements.txt` 清单

```text
fastapi>=0.110.0,<0.120.0
uvicorn[standard]>=0.29.0,<0.35.0
pydantic>=2.6.0,<3.0.0
requests>=2.31.0,<3.0.0
trafilatura>=1.8.0,<2.0.0
readability-lxml>=0.8.1
beautifulsoup4>=4.12.0
python-multipart>=0.0.9
httpx>=0.27.0,<0.29.0
markdown>=3.6
python-dotenv>=1.0.0
```

---

## 2. 数据库设计 (SQLite3 DDL 与字段规范)

数据库文件路径固定为：`./data/reader.db`。应用启动时，由 `database.py` 自动检测并初始化执行以下 DDL。

```sql
PRAGMA foreign_keys = ON;

-- 1. 文章表
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    source_url TEXT DEFAULT '',
    original_format TEXT NOT NULL DEFAULT 'text', -- 'url', 'markdown', 'plain_text'
    raw_content TEXT NOT NULL,                    -- 原始内容
    parsed_paragraphs TEXT NOT NULL,              -- JSON 字符串: 规范化后的段落数组 [{"index": 0, "text": "..."}]
    word_count INTEGER NOT NULL DEFAULT 0,        -- 文章总词数 (英文词频统计规则: 以空白符及标点切分)
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 2. 批注与高亮表 (锚点定位与三色批注)
CREATE TABLE IF NOT EXISTS annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id INTEGER NOT NULL,
    highlight_type TEXT NOT NULL,                 -- 'vocab' (黄色生词), 'complex_sentence' (绿色长难句), 'good_sentence' (蓝色好句)
    paragraph_index INTEGER NOT NULL,             -- 段落唯一索引 (0-indexed)
    start_offset INTEGER NOT NULL,                -- 选中文本在对应段落中的起始字符偏移 (包含)
    end_offset INTEGER NOT NULL,                  -- 选中文本在对应段落中的结束字符偏移 (不包含)
    selected_text TEXT NOT NULL,                  -- 选中的具体文本片段
    context_prefix TEXT DEFAULT '',               -- 选中文本前的 15 个字符 (用于 DOM 漂移校验)
    context_suffix TEXT DEFAULT '',               -- 选中文本后的 15 个字符 (用于 DOM 漂移校验)
    note_content TEXT DEFAULT '',                 -- 侧边栏 Margin Notes 批注内容
    ai_analysis_json TEXT DEFAULT '',             -- AI 分析缓存结果 (JSON 格式: SVO 主干、意译、同义替换)
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE CASCADE
);

-- 3. 生词本表 (与黄色高亮自动双向关联)
CREATE TABLE IF NOT EXISTS vocabulary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    annotation_id INTEGER UNIQUE,                 -- 关联的 annotation_id (若从标黄生词生成)
    article_id INTEGER NOT NULL,
    word TEXT NOT NULL,                           -- 生词原文
    lemma TEXT DEFAULT '',                        -- 词元 / 原型
    phonetic TEXT DEFAULT '',                     -- 音标 (可选预留)
    definition TEXT DEFAULT '',                   -- 释义或笔记
    sentence_context TEXT NOT NULL,               -- 包含该生词的完整上下文句子
    review_status INTEGER NOT NULL DEFAULT 0,     -- 掌握状态: 0-未掌握, 1-复习中, 2-已掌握
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(annotation_id) REFERENCES annotations(id) ON DELETE CASCADE,
    FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE CASCADE
);

-- 4. 每日阅读进度打卡表
CREATE TABLE IF NOT EXISTS daily_reading_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    log_date DATE NOT NULL UNIQUE,                -- 日期 (YYYY-MM-DD)
    words_read INTEGER NOT NULL DEFAULT 0,        -- 当日累计阅读词数 (目标: 6000 词)
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 索引配置
CREATE INDEX IF NOT EXISTS idx_annotations_article ON annotations(article_id, paragraph_index);
CREATE INDEX IF NOT EXISTS idx_vocabulary_word ON vocabulary(word);
CREATE INDEX IF NOT EXISTS idx_daily_reading_date ON daily_reading_logs(log_date);
```

---

## 3. 前端与交互设计规范 (零编译架构)

### 3.1 引入方式
在 `static/index.html` 的 `<head>` 中直接引入 CDN，杜绝 Node/NPM 依赖：
- **CSS**: Tailwind CSS Play CDN (`<script src="https://cdn.tailwindcss.com"></script>`)
- **JS 框架**: Alpine.js (`<script defer src="https://cdn.jsdelivr.net/npm/alpinejs@3.x.x/dist/cdn.min.js"></script>`)
- **图标**: Lucide Icons CDN 或内联 SVG。

### 3.2 布局与视觉规范
1. **排版规范**：
   - 阅读区宽度锁定在最大 `68ch`（约 65~75 字符黄金阅读体验，Tailwind 类：`max-w-[68ch] mx-auto`）。
   - 行高设置：`leading-[1.75]` 或 `leading-relaxed`。
   - 字体族：`font-serif`（如 Georgia, Charter 或系统衬线字体）。
2. **主题配色系统**（通过 HTML `data-theme` 属性或 Tailwind 类切换）：
   - **Light（亮色）**：背景 `#ffffff`，正文 `#1f2937` (gray-800)。
   - **Sepia（暖纸色）**：背景 `#fbf0d9` 或 `#f4ecd8`，正文 `#433422`，边框 `#e6dac3`。
   - **Dark（暗色）**：背景 `#1a1a1a`，正文 `#d1d5db` (gray-300)。
3. **双栏交互**：
   - 左侧（宽度约 65%~70%）：文章段落正文。
   - 右侧（宽度约 30%~35%）：批注栏（Margin Notes）。卡片的垂直位置（`top` 偏移量）在渲染时根据对应段落高亮的 DOM 矩形进行动态对其对齐，点击卡片正文滚动聚焦，点击高亮词句右侧卡片高亮激活。
4. **划词三色规范**：
   - **生词 (Vocab)**: 背景透明黄 `bg-yellow-200/60 dark:bg-yellow-500/30`，下划线点缀。
   - **长难句 (Complex Sentence)**: 背景浅绿 `bg-green-200/60 dark:bg-green-500/30`。
   - **好句 (Good Sentence)**: 背景浅蓝 `bg-blue-200/60 dark:bg-blue-500/30`。

### 3.3 锚点定位与抗漂移方案 (Highlighter Engine)
在静态页面或段落重新渲染时，不能仅凭文本查找（易受同名重复单词干扰）。方案如下：
1. **数据化结构**：文章在解析后按段落分解为带有 `data-paragraph-index="i"` 属性的 `<p>` 元素。
2. **存储锚点**：
   - 捕获 `window.getSelection()` 时，通过最近的 `[data-paragraph-index]` 祖先确定 `paragraph_index`。
   - 计算选区在纯文本中的起点 `start_offset` 和终点 `end_offset`。
   - 截取选区前 15 字符存为 `context_prefix`，后 15 字符存为 `context_suffix`。
3. **加载渲染**：
   - 遍历该段落的所有高亮记录，按 `start_offset` 倒序插入 `<mark>` 标签或切分文本节点，确保 DOM 结构不混乱。
   - 若文本因渲染差异发生偏移，利用 `context_prefix` 和 `context_suffix` 在该段落内进行模糊校准对齐。

---

## 4. RESTful API 接口契约

统一响应封装结构：
```json
{
  "code": 200,
  "message": "success",
  "data": {}
}
```

### 4.1 文章管理 (`/api/articles`)

#### `POST /api/articles/import`
- **说明**：导入文章，支持 URL 自动去噪提取正文，或纯文本/Markdown 录入。
- **请求体 (JSON)**：
  ```json
  {
    "type": "url", // 或 "text", "markdown"
    "url": "https://example.com/article",
    "title": "可选自定义标题",
    "content": "当 type 为 text/markdown 时的原始内容"
  }
  ```
- **返回体 (JSON)**：
  ```json
  {
    "code": 200,
    "message": "Article imported successfully",
    "data": {
      "id": 1,
      "title": "Sample Article Title",
      "word_count": 1250,
      "source_url": "https://example.com/article",
      "paragraphs": [
        {"index": 0, "text": "First paragraph text..."},
        {"index": 1, "text": "Second paragraph text..."}
      ],
      "created_at": "2026-11-21T00:50:00Z"
    }
  }
  ```

#### `GET /api/articles`
- **说明**：获取文章列表（分页/摘要）。
- **返回体**：文章列表（包含 `id`, `title`, `word_count`, `source_url`, `created_at`）。

#### `GET /api/articles/{article_id}`
- **说明**：获取单篇文章详情，包含段落数组与所有批注列表。
- **返回体**：文章基本信息、`paragraphs` 数组及关联的所有 `annotations`。

#### `DELETE /api/articles/{article_id}`
- **说明**：删除指定文章及其关联的所有高亮和生词。

---

### 4.2 高亮与批注 (`/api/annotations`)

#### `POST /api/annotations`
- **说明**：创建一条高亮或批注。如果 `highlight_type == 'vocab'`，系统自动提取所在句子并同步写入 `vocabulary` 表。
- **请求体 (JSON)**：
  ```json
  {
    "article_id": 1,
    "highlight_type": "vocab", // 'vocab' | 'complex_sentence' | 'good_sentence'
    "paragraph_index": 2,
    "start_offset": 45,
    "end_offset": 58,
    "selected_text": "serendipitous",
    "context_prefix": "It was a truly ",
    "context_suffix": " discovery that",
    "note_content": "意为意外发现的机缘"
  }
  ```
- **返回体 (JSON)**：
  ```json
  {
    "code": 200,
    "message": "Annotation created",
    "data": {
      "id": 10,
      "article_id": 1,
      "highlight_type": "vocab",
      "paragraph_index": 2,
      "start_offset": 45,
      "end_offset": 58,
      "selected_text": "serendipitous",
      "note_content": "意为意外发现的机缘",
      "vocab_id": 5
    }
  }
  ```

#### `PUT /api/annotations/{id}`
- **说明**：更新批注内容（如编辑笔记文本）。
- **请求体 (JSON)**：
  ```json
  {
    "note_content": "更新后的批注内容"
  }
  ```

#### `DELETE /api/annotations/{id}`
- **说明**：删除高亮及批注（若关联生词亦级联删除）。

---

### 4.3 生词本与导出 (`/api/vocabulary`)

#### `GET /api/vocabulary`
- **说明**：获取生词列表，支持按 `article_id` 过滤或查询全部。
- **查询参数**：`article_id` (可选), `review_status` (可选), `page` (默认 1), `limit` (默认 50)。
- **返回体 (JSON)**：
  ```json
  {
    "code": 200,
    "message": "success",
    "data": {
      "total": 1,
      "items": [
        {
          "id": 5,
          "word": "serendipitous",
          "definition": "意为意外发现的机缘",
          "sentence_context": "It was a truly serendipitous discovery that changed science.",
          "article_id": 1,
          "article_title": "Scientific Discoveries",
          "created_at": "2026-11-21T00:52:00Z"
        }
      ]
    }
  }
  ```

#### `GET /api/vocabulary/export/csv`
- **说明**：导出标准格式 CSV 文件（Content-Type: `text/csv; charset=utf-8`），支持外接拼写背诵测验软件。
- **CSV 规范字段**：`Word,Sentence Context,Definition,Article Title,Created Date`。

---

### 4.4 每日阅读进度统计 (`/api/stats`)

#### `GET /api/stats/today`
- **说明**：获取今日阅读词数与 6,000 词目标进度。
- **返回体 (JSON)**：
  ```json
  {
    "code": 200,
    "message": "success",
    "data": {
      "date": "2026-11-21",
      "daily_goal": 6000,
      "words_read": 3200,
      "progress_percentage": 53.3
    }
  }
  ```

#### `POST /api/stats/log-reading`
- **说明**：记录阅读进度（例如读完一篇文章或阅读超过设定时长）。
- **请求体 (JSON)**：
  ```json
  {
    "words_count": 850
  }
  ```

---

### 4.5 AI 精读助手 (`/api/ai`)

后端提供统一封装的兼容 OpenAI 接口标准的 LLM 转发代理，前端无需暴露 API Key。
配置位于 `config.py`，支持自定义 `OPENAI_API_BASE` 与 `OPENAI_API_KEY`（如本地 Ollama, DeepSeek 或 OpenAI）。

#### `POST /api/ai/analyze-sentence`
- **说明**：对选中的长难句进行语法成分拆解与地道意译。
- **请求体 (JSON)**：
  ```json
  {
    "sentence": "The phenomenon, which researchers had struggled to replicate under standard conditions, finally produced consistent results when temperature fluctuations were eliminated.",
    "annotation_id": 10 // 可选，若传入则自动将结果写入 DB 缓存
  }
  ```
- **Prompt 模板预设**：
  - 任务：1. 拆解 S-V-O 主谓宾主干；2. 中文精准意译；3. 核心从句与修饰成分说明；4. 同义替换表达（Paraphrasing）。
- **返回体 (JSON)**：
  ```json
  {
    "code": 200,
    "message": "success",
    "data": {
      "svo_breakdown": {
        "subject": "The phenomenon",
        "verb": "finally produced",
        "object": "consistent results"
      },
      "chinese_translation": "当温度波动被消除后，研究人员此前在常规条件下一直难以复现的这一现象终于产生了稳定一致的结果。",
      "clause_analysis": "which 引导的非限制性定语从句修饰主语 phenomenon；when 引导时间状语从句说明触发条件。",
      "paraphrases": [
        "Once thermal variations were removed, the previously irreproducible phenomenon yielded steady outcomes."
      ]
    }
  }
  ```

---

## 5. 实施里程碑 (Milestones for OpenCode)

为了便于分批实施与逐阶段验收，开发过程拆解为 3 个独立 Milestone：

```mermaid
flowchart LR
    M1["Milestone 1: 核心骨架与导入排版"] --> M2["Milestone 2: 划词高亮与双栏批注"]
    M2 --> M3["Milestone 3: 生词本与 AI 助手"]
```

### Milestone 1: 基础骨架与文章去噪排版系统
- **目标**：跑通后端服务、数据库初始化、文章导入去噪及前端自适应沉浸阅读界面。
- **待交付代码**：
  1. `main.py` + `config.py` + `app/database.py`：启动服务自动在 `./data/reader.db` 初始化数据库表。
  2. `app/parsers/extractor.py`：集成 `trafilatura` 与 `readability-lxml`，支持输入 URL 抓取正文、清洗脚本/广告并切分结构化段落。
  3. `app/routers/articles.py`：实现导入、文章列表与详情 API。
  4. `static/index.html` + `static/js/app.js`：
     - 实现 68ch 黄金阅读宽度容器与 1.75 行高；
     - 实现 Light / Sepia / Dark 三色主题切换；
     - 顶部导航栏展示文章总词数及每日 6,000 词阅读进度条；
     - 导入弹窗（支持 URL 与 Markdown/纯文本粘贴输入）。
- **验收标准**：
  - 终端运行 `python main.py`，启动浏览器访问 `http://127.0.0.1:8000`；
  - 粘贴任意海外新闻 URL（如 BBC / Medium）能成功抓取出纯净英文正文与标题，无冗余广告导航；
  - 切换三色主题与字体大小无页面重载。

---

### Milestone 2: 划词三色高亮与右侧边栏批注 (Margin Notes)
- **目标**：实现精读核心交互——稳定防漂移的选区捕获、高亮持久化与右侧联动批注栏。
- **待交付代码**：
  1. `static/js/highlighter.js`：
     - 监听鼠标选区（`mouseup` / `selectionchange`），在选区上方弹出轻量悬浮工具栏；
     - 提供 黄（生词）、绿（长难句）、蓝（好句）三色按钮；
     - 收集段落索引、字符偏移 `[start_offset, end_offset]` 及前置/后置 15 字符上下文。
  2. `app/routers/annotations.py`：增删改查批注高亮数据。
  3. 右侧边栏交互：
     - 左右分栏布局（左侧阅读正文，右侧 Margin Notes）；
     - 点击段落高亮，右侧滚动并聚焦对应的批注卡片；
     - 支持在卡片中实时编辑批注笔记并自动持久化保存。
- **验收标准**：
  - 在正文任意位置划词，悬浮栏准确定位并能分别标记黄/绿/蓝三色；
  - 刷新网页后，所有高亮依然准确还原在原词句上，不存在错位或重叠崩溃；
  - 右侧批注卡片与正文高亮位置对应无漂移。

---

### Milestone 3: 生词本沉淀、CSV 导出与 AI 精读分析
- **目标**：完成学习闭环——黄色生词自动入库导出，AI 辅助长难句拆解。
- **待交付代码**：
  1. `app/routers/vocabulary.py` & `app/services/export_service.py`：
     - 任何标记为黄色（生词）的高亮自动捕获包含该词的句子写入生词本；
     - 提供生词本管理视图（单词列表、原句上下文、掌握程度标记）；
     - 提供标准 CSV 导出接口，支持 UTF-8 BOM，外部测试软件一键导入。
  2. `app/services/llm_service.py` & `app/routers/ai_assist.py`：
     - 实现兼容 OpenAI 协议的 LLM Client（支持环境变量配置 Base URL & Key）；
     - 批注卡片中点击“AI 拆解”，展示 Loading 状态并结构化渲染：S-V-O 主干、精准中文意译、同义句替换；
     - 分析结果缓存于数据库，避免重复消耗 Token。
- **验收标准**：
  - 标黄生词后，打开“生词本”能看到新增词项及完整原句上下文；
  - 点击“导出 CSV”，下载的文件在 Excel/Numbers 中打开无乱码，字段排布正确；
  - 配置 API 后，点击长难句批注的“AI 拆解”，能返回清晰的主谓宾与意译分析。

---

## 6. OpenCode 编码执行准则
1. **纯本地与便携**：代码中绝对不要写死绝对物理路径（如 `/Users/...`），全量使用相对路径，确保在不同电脑挂载外接硬盘时均可一键启动。
2. **轻量与依赖自洽**：绝不引入 npm、node 构建流或重量级 ORM；数据库仅使用 Python 标准库 `sqlite3`（通过连接助手管理，避免多线程写锁争用），静态页面直接由 FastAPI 的 `StaticFiles` 托管。
3. **安全与健壮性**：抓取 URL 需加入 `timeout` 与异常重试降级；针对解析失败的页面提供清晰友好的前端错误气泡提示，并引导用户使用纯文本/Markdown 粘贴兜底。
