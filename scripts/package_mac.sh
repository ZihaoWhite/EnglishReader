#!/usr/bin/env bash
# =========================================================================
# EnglishReader — macOS 一键打包脚本（Milestone 4 / 桌面交付版）
#
# 产物：
#   1. dist/EnglishReader.app            —— PyInstaller onedir .app 包
#      （只读静态资源 static/ 打入包内；专属图标 assets/AppIcon.icns）
#   2. dist/EnglishReader-<版本>.dmg     —— 标准 macOS 安装镜像
#      （双击打开 → 拖拽 EnglishReader.app 进入 Applications 快捷方式，
#        带 custom-dmg 背景、卷标图标与图标定位布局）
#
# 数据目录：.app 同级 ./data/（随移动硬盘迁移，见 config.py）
#
# 用法：bash scripts/package_mac.sh
#       SKIP_DMG=1 bash scripts/package_mac.sh   # 只出 .app，跳过 DMG
# =========================================================================
set -euo pipefail
cd "$(dirname "$0")/.."

# 优先使用项目虚拟环境，其次系统 python3
PY=".venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"

APP_NAME="EnglishReader"
APP="dist/${APP_NAME}.app"
ICON="assets/AppIcon.icns"
DMG_BG="assets/dmg_background.png"
BUNDLE_ID="com.local.englishreader"

# 从 main.py 读取版本号（FastAPI version 字段），失败则回退 0.4.0
VERSION="$(sed -n 's/.*version="\([^"]*\)".*/\1/p' main.py | head -1)"
VERSION="${VERSION:-0.4.0}"
DMG="dist/${APP_NAME}-${VERSION}.dmg"

# -------------------------------------------------------------------------
# [1/6] 应用图标：确保 assets/AppIcon.icns 存在（缺失时由脚本程序化重建）
# -------------------------------------------------------------------------
echo "==> [1/6] 应用图标（AppIcon.icns）"
if [ -f "$ICON" ]; then
  echo "    已就绪：$ICON"
else
  echo "    未找到 $ICON，调用 scripts/make_assets.py 程序化生成…"
  python3 scripts/make_assets.py
fi
[ -f "$ICON" ] || { echo "图标生成失败，请检查 assets/ 目录"; exit 1; }

# -------------------------------------------------------------------------
# [2/6] 依赖校验
# -------------------------------------------------------------------------
echo "==> [2/6] 校验依赖（requirements.txt 含 pywebview / pyinstaller）"
"$PY" -m pip install -q -r requirements.txt

# -------------------------------------------------------------------------
# [3/6] PyInstaller 打包（onedir .app，注入专属图标与 Bundle ID）
# -------------------------------------------------------------------------
echo "==> [3/6] PyInstaller 打包（首次约 2-5 分钟）"
echo "    （Sprint A 起 PDF/EPUB 解析依赖 pymupdf / ebooklib 随包收集）"
"$PY" -m PyInstaller \
  --noconfirm \
  --clean \
  --name "$APP_NAME" \
  --windowed \
  --icon "$ICON" \
  --osx-bundle-identifier "$BUNDLE_ID" \
  --add-data "static:static" \
  --collect-submodules webview \
  --collect-submodules edge_tts \
  --collect-submodules ebooklib \
  --collect-all pymupdf \
  --hidden-import main \
  --hidden-import config \
  desktop.py

# -------------------------------------------------------------------------
# [4/6] 校验 .app 产物
# -------------------------------------------------------------------------
echo "==> [4/6] 校验产物"
[ -d "$APP" ] || { echo "打包失败：未找到 $APP"; exit 1; }
# PyInstaller 6 将数据文件放入 .app 的 Contents/Resources/（onedir 原始目录则在 _internal/）
if ! find "$APP" -name "index.html" -path "*/static/*" 2>/dev/null | grep -q .; then
  echo "警告：static/ 未随包打入，请检查 --add-data 参数"; exit 1;
fi
if [ -f "$APP/Contents/Resources/AppIcon.icns" ]; then
  echo "    图标已注入：Contents/Resources/AppIcon.icns"
else
  echo "    警告：未在 .app 中找到图标资源，Finder 可能显示默认图标"
fi

# -------------------------------------------------------------------------
# [5/6] DMG 安装镜像（create-dmg；未安装时经 Homebrew 自动安装，
#       无 Homebrew 则降级为 hdiutil 基础镜像）
# -------------------------------------------------------------------------
if [ "${SKIP_DMG:-0}" = "1" ]; then
  echo "==> [5/6] 跳过 DMG（SKIP_DMG=1）"
else
  echo "==> [5/6] 生成 DMG 安装镜像"

  # 干净的打包暂存目录：只放 .app，避免 dist/ 中的中间产物混入镜像
  STAGING="dist/.dmg-staging"
  rm -rf "$STAGING"
  mkdir -p "$STAGING"
  cp -R "$APP" "$STAGING/"

  if ! command -v create-dmg >/dev/null 2>&1; then
    if command -v brew >/dev/null 2>&1; then
      echo "    create-dmg 未安装，正在通过 Homebrew 安装（一次性行为）…"
      brew install create-dmg
    else
      echo "    未检测到 create-dmg 与 Homebrew，降级为 hdiutil 基础镜像"
    fi
  fi

  rm -f "$DMG"
  if command -v create-dmg >/dev/null 2>&1; then
    # create-dmg 挂载临时卷装饰布局时偶发「资源忙」导致卸载失败 ——
    # 带清理的重试机制：卸载残留卷 → 删除中间产物 → 稍候重试（最多 3 次）
    DMG_OK=0
    for ATTEMPT in 1 2 3; do
      echo "    create-dmg 第 $ATTEMPT 次尝试…"
      if create-dmg \
          --volname "$APP_NAME $VERSION" \
          --volicon "$ICON" \
          --background "$DMG_BG" \
          --window-size 660 420 \
          --icon-size 110 \
          --icon "$APP_NAME.app" 185 205 \
          --app-drop-link 475 205 \
          --hide-extension "$APP_NAME.app" \
          "$DMG" \
          "$STAGING"; then
        DMG_OK=1
        break
      fi
      echo "    本次失败，清理残留后重试…"
      for VOL in /Volumes/dmg.* "/Volumes/$APP_NAME $VERSION"; do
        if [ -d "$VOL" ]; then
          hdiutil detach -force "$VOL" >/dev/null 2>&1 || true
        fi
      done
      rm -f dist/rw.*.dmg "$DMG"
      sleep 3
    done
    [ "$DMG_OK" = "1" ] || { rm -rf "$STAGING"; echo "DMG 生成失败（已重试 3 次）"; exit 1; }
  else
    hdiutil create -volname "$APP_NAME $VERSION" \
      -srcfolder "$STAGING" -ov -format UDZO "$DMG"
  fi

  rm -rf "$STAGING"
  [ -f "$DMG" ] || { echo "DMG 生成失败"; exit 1; }
fi

# -------------------------------------------------------------------------
# [6/6] 完成
# -------------------------------------------------------------------------
echo ""
echo "✅ 打包完成："
echo "   App : $(pwd)/$APP"
[ "${SKIP_DMG:-0}" != "1" ] && [ -f "$DMG" ] && echo "   DMG : $(pwd)/$DMG"
echo ""
echo "   - 双击 EnglishReader.app 即可运行（首次运行如遇 Gatekeeper：右键 → 打开）"
echo "   - .dmg 双击打开后，将 EnglishReader.app 拖入 Applications 即完成安装"
echo "   - 数据目录为 .app 同级的 data/，拷贝 .app + data/ 即可整盘迁移"
echo "   - 临时产物（build/、*.spec）已被 .gitignore 忽略"
