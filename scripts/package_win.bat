@echo off
REM =========================================================================
REM EnglishReader - Windows 一键打包脚本（Milestone 4）
REM
REM 产物：dist\EnglishReader.exe（PyInstaller onefile 单文件绿色程序）
REM   - 只读静态资源（static\）打入 exe 内部，运行时自动解包；
REM   - 可写数据目录落在 exe 外部同级 data\（绿色便携，见 config.py）。
REM
REM 用法：在 Windows 上双击运行，或在 cmd 中执行 scripts\package_win.bat
REM       （需已安装 Python 3.10+ 并勾选 "Add to PATH"）
REM =========================================================================
setlocal
cd /d "%~dp0.."

echo ==^> [1/3] 校验依赖（requirements.txt 含 pywebview / pyinstaller）
python -m pip install -r requirements.txt
if errorlevel 1 goto :err

echo ==^> [2/3] PyInstaller 打包（首次约 3-6 分钟）
python -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --name EnglishReader ^
  --windowed ^
  --onefile ^
  --add-data "static;static" ^
  --collect-submodules webview ^
  --hidden-import main ^
  --hidden-import config ^
  desktop.py
if errorlevel 1 goto :err

echo ==^> [3/3] 校验产物
if not exist "dist\EnglishReader.exe" (
  echo 打包失败：未找到 dist\EnglishReader.exe
  goto :err
)

echo.
echo ✅ 打包完成：%cd%\dist\EnglishReader.exe
echo    - 绿色单文件，可直接拷贝到任意目录 / U 盘运行
echo    - 首次运行会在 exe 同级自动创建 data\ 目录（数据库 + 导出备份）
echo    - 如遇 SmartScreen 提示：点击 "仍要运行" 即可
echo    - 打包临时产物（build\、*.spec）已被 .gitignore 忽略
pause
exit /b 0

:err
echo.
echo ❌ 打包失败，请检查上方错误信息后重试。
pause
exit /b 1
