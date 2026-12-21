@echo off
rem Start Live Audio Transcriber from the project folder.
rem Uses the synced .venv when present, otherwise falls back to `uv run`.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py %*
    goto :eof
)
where uv >nul 2>nul
if %ERRORLEVEL%==0 (
    uv run --locked python main.py %*
    goto :eof
)
echo No environment found. Run:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
exit /b 1
