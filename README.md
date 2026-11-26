<div align="center">

# 📖 EnglishReader

**轻量级 · 零编译 · 本地优先的英文精读与生词本桌面应用**

*像阅读杂志一样精读英文 —— 划词标注、双语对照、真人语音伴读、AI 语法拆解，一切数据都在你自己的硬盘上。*

[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows-lightgrey)](#-打包发布)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-ff69b4.svg)](#-参与贡献)

</div>

---

<div align="center">
  <img src="docs/ui_three_column.png" alt="EnglishReader 主界面：书库 · 阅读区 · Margin Notes" width="900">
</div>

## ✨ 核心特性

| | 特性 | 说明 |
|---|---|---|
| 🗞️ | **网页正文去噪 + 杂志级排版** | 粘贴 CNN / BBC / Medium 等文章链接，自动剔除广告与导航，保留核心插图与标题层级；衬线字体、段落行号、Light / Sepia / Dark 三主题 |
| 🌏 | **中英双语对照 + 划词即时翻译** | 顶栏「中/En」一键开启，每个英文段落下方呈现地道中文译文（浅墨色、略小字号、呼吸对齐）；划选任意词句立即浮出翻译微卡片 |
| 🖍️ | **三色高亮 + Margin Notes** | 划词即弹工具条：🟡 生词 / 🟢 长难句 / 🔵 好句，侧栏批注卡片与正文高亮双向联动定位 |
| 📚 | **生词本 + Anki CSV 导出** | 生词自动收录、掌握状态三档标记、原句上下文回溯，一键导出 UTF-8 BOM CSV（Excel / Anki 直读） |
| 🔊 | **Azure Neural 真人语音伴读** | 微软神经语音逐句朗读（默认自然情感女声 en-US-AriaNeural），金色光晕跟随当前句平滑滑动，句内精准暂停，双语模式下高亮依旧精准锚定英文原句 |
| 🤖 | **AI 长难句语法拆解** | 一键拆解 S-V-O 主干、中文意译、从句分析与同义替换（兼容任意 OpenAI 协议服务，可选配置） |
| 📴 | **本地优先 · 即插即拔** | SQLite 全量数据落在 `./data/`，拷贝即迁移；无账号、无云端、离线可用（翻译/朗读均有离线兜底） |

<div align="center">
  <img src="docs/ui_toolbar_demo.png" alt="划词工具条：生词 / 长难句 / 好句" width="900">
</div>

## 🚀 快速启动

> 要求：Python 3.10+（零编译，无需 Node.js / npm）

```bash
# 1. 克隆仓库
git clone https://github.com/ZihaoWhite/EnglishReader.git
cd EnglishReader

# 2. 创建虚拟环境并安装依赖
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 3A. 浏览器模式 —— 启动后访问 http://127.0.0.1:8000
python main.py

# 3B. 桌面原生模式 —— pywebview 原生窗口（推荐 macOS / Windows 桌面体验）
python desktop.py
```

首次启动自动初始化 `./data/reader.db`；空书库时可点击 **「✦ 快速载入精选双语范文」** 一键体验全部功能。

### ⌨️ 快捷键

| 快捷键 | 功能 |
|---|---|
| `⌘/Ctrl + K` | 聚焦书库搜索 |
| `⌘/Ctrl + B` | 折叠 / 展开侧栏 |
| `⌘/Ctrl + N` | 导入文章 |
| `Esc` | 依次关闭菜单 / 工具条 / 弹窗 |

## 📦 打包发布

### macOS（.app + .dmg 安装镜像）

```bash
bash scripts/package_mac.sh        # 产物：dist/EnglishReader-<版本>.dmg
SKIP_DMG=1 bash scripts/package_mac.sh   # 仅出 .app，跳过 DMG
```

- DMG 带定制背景与图标布局，双击拖入 Applications 即完成安装；
- 数据目录为 `.app` 同级 `data/`，拷贝 `.app + data/` 即可整盘迁移；
- 首次运行如遇 Gatekeeper：右键 → 打开。

### Windows（.exe 绿色单文件）

```bat
scripts\package_win.bat
```

- 产物：`dist\EnglishReader.exe`（PyInstaller onefile 绿色程序）；
- 首次运行在 exe 同级自动创建 `data\` 目录；如遇 SmartScreen 提示，点击「仍要运行」。

## ⚙️ 配置（全部可选）

复制环境变量模板并按需修改：

```bash
cp .env.example .env
```

| 配置 | 说明 |
|---|---|
| `OPENAI_API_KEY` / `OPENAI_API_BASE` / `OPENAI_MODEL` | 可选。启用 AI 长难句拆解与更高质量的 LLM 翻译；兼容 OpenAI / DeepSeek / Moonshot / 本地 Ollama 等任意 OpenAI 协议服务 |

**未配置任何 Key 时功能自动降级，不影响使用：**

- 🌏 翻译：LLM → **Bing 免 Key 在线引擎**（默认主力）→ **内置离线词典**（230+ 词条 + 词形还原），三级自动兜底，译文全部进入 SQLite 缓存（`translation_cache`），二次访问毫秒级零消耗；
- 🤖 AI 拆解：未配置时按钮给出友好提示；
- 🔊 朗读：Azure Neural 不可达时自动回退系统本地语音。

## 🏗️ 架构一览

```text
EnglishReader/
├── main.py                  # FastAPI 入口：路由挂载 + 静态资源（零编译前端）
├── desktop.py               # pywebview 桌面壳：原生窗口 + 端口冲突自愈
├── config.py                # 环境变量 / 路径（源码 & PyInstaller 双模式）
├── app/
│   ├── routers/             # articles · annotations · vocabulary · stats
│   │                        # · ai_assist · tts · translate
│   ├── services/            # llm_service · tts_service(Azure Neural)
│   │                        # · translate_service(三级引擎) · export_service
│   ├── parsers/             # trafilatura 正文去噪 · Markdown/纯文本解析
│   └── database.py          # SQLite（线程本地连接 + WAL）
├── static/                  # 零编译前端：Alpine.js + Tailwind CDN
│   ├── js/app.js            # 主控制台（划词事件委托 · 双语 · 朗读）
│   ├── js/highlighter.js    # 抗漂移高亮引擎（智能段落吸附）
│   ├── js/reader_tts.js     # Azure Neural 伴读引擎（Overlay 光标）
│   └── css/custom.css       # 桌面设计系统（三主题）
├── scripts/                 # package_mac.sh · package_win.bat · make_assets.py
└── data/                    # 本地数据（Git 忽略，随盘迁移）
```

**技术原则**：零编译（无 Node/Webpack 构建流）、标准库 sqlite3（无 ORM）、仅 Python 生态依赖。

## 🗺️ 数据与隐私

- 所有文章、高亮、生词、阅读记录、翻译与语音缓存均保存在本地 `./data/`；
- 不上传任何数据、无任何遥测；网络请求仅发生在：导入网页 URL、Bing/LLM 翻译、Azure 语音合成；
- `data/` 已被 Git 忽略，换电脑 = 拷走整个项目目录。

## 🤝 参与贡献

欢迎 Issue 与 PR！提交前请运行语法检查：

```bash
python -m py_compile main.py config.py desktop.py app/**/*.py
node --check static/js/*.js   # 如已安装 Node（可选）
```

## 📄 License

[MIT](LICENSE) © 2026 ZihaoWhite

<div align="center">
<sub> Built with FastAPI · Alpine.js · edge-tts · pywebview — 为认真的英文学习者而做 ⭐</sub>
</div>
