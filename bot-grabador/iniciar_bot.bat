@echo off
cd /d "%~dp0"
echo Iniciando Bot Grabador de Navegador...
if exist "%USERPROFILE%\.venvs\bot-grabador\Scripts\python.exe" (
    "%USERPROFILE%\.venvs\bot-grabador\Scripts\python.exe" main.py
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py
) else (
    py -3.11 main.py
)
pause
