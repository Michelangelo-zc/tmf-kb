@echo off
rem ---------------------------------------------------------------
rem Windows 原生启动器（等价于 macOS/Linux 的 bin/tmfkb）
rem
rem   bin\tmfkb.cmd doctor
rem   bin\tmfkb.cmd update
rem
rem 优先用项目内的 .venv\Scripts\python.exe，没有就退回系统 python。
rem 同时把控制台切到 UTF-8，否则中文标题在 cmd 里会是乱码。
rem ---------------------------------------------------------------
chcp 65001 >nul
setlocal

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem %~dp0 是 bin\ 目录（带结尾反斜杠），上一层就是项目根
set "ROOT=%~dp0.."
pushd "%ROOT%" >nul
set "ROOT=%CD%"

set "TMFKB_ROOT=%ROOT%"
set "PYTHONPATH=%ROOT%\src"

set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" -m tmfkb %*
set "CODE=%ERRORLEVEL%"

popd >nul
endlocal & exit /b %CODE%
