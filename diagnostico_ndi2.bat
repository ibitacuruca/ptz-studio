@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
where python >nul 2>nul && (set PY=python) || (set PY=py)
%PY% -u diagnostico_ndi2.py 192.168.10.88 > diagnostico_ndi2.txt 2>&1
type diagnostico_ndi2.txt
pause
