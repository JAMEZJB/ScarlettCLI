@echo off
rem SPDX-License-Identifier: GPL-2.0-only
rem Runs Scarlett CLI from this checkout, using its own Python environment.
setlocal
set "here=%~dp0.."
if not exist "%here%\.venv\Scripts\python.exe" (
    echo scarlettcli: no Python environment yet. See README.md, "Set up". 1>&2
    exit /b 1
)
set "PYTHONPATH=%here%;%PYTHONPATH%"
"%here%\.venv\Scripts\python.exe" -m scarlett_cli %*
exit /b %ERRORLEVEL%
