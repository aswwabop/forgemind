@echo off
rem ForgeMind desktop launcher (Windows). Point a desktop shortcut here.
rem Requires Python 3.10+ with ForgeMind installed, or run from a checkout.
setlocal
cd /d "%~dp0.."
if exist src\forgemind (
  set "PYTHONPATH=src;%PYTHONPATH%"
)
python -m forgemind desktop %*
pause
