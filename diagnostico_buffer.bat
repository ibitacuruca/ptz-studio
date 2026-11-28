@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
where python >nul 2>nul && (set PY=python) || (set PY=py)
%PY% -u diagnostico_ndi.py 192.168.10.88 > resultado_fluidez.txt 2>&1
%PY% -u diagnostico_buffer.py 192.168.10.88 > resultado_buffer.txt 2>&1
type resultado_fluidez.txt
type resultado_buffer.txt
pause
