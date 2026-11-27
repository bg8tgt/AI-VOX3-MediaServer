@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo  AI-VOX3 流媒体工具 - ffmpeg 本地化脚本
echo  把 ffmpeg.exe / ffplay.exe 复制到本程序目录，免配置即用
echo ============================================================
echo.
set "SRC="
where ffmpeg >nul 2>&1 && for /f "delims=" %%i in ('where ffmpeg') do set "SRC=%%~dpi" & goto :found
if exist "D:/迅雷下载/ffmpeg-2026-11-09-git-16a345b022-full_build/bin/ffmpeg.exe" set "SRC=D:/迅雷下载/ffmpeg-2026-11-09-git-16a345b022-full_build/bin/" & goto :found
if exist "D:/迅雷下载/ffmpeg-2026-11-05-git-0893feba65-full_build/bin/ffmpeg.exe" set "SRC=D:/迅雷下载/ffmpeg-2026-11-05-git-0893feba65-full_build/bin/" & goto :found
:found
if "%SRC%"=="" (
  echo [未找到本机 ffmpeg]
  echo 请到 https://www.gyan.dev/ffmpeg/builds/ 下载 essentials 版，
  echo 解压后把 bin 里的 ffmpeg.exe 和 ffplay.exe 放到本目录。
  pause
  exit /b 1
)
echo 找到 ffmpeg: %SRC%
copy /y "%SRC%ffmpeg.exe" . >nul && echo   ffmpeg.exe 已复制
if exist "%SRC%ffplay.exe" copy /y "%SRC%ffplay.exe" . >nul && echo   ffplay.exe 已复制
echo.
echo 完成！现在双击服务端/接收端 exe 即可，无需配置 PATH。
pause
