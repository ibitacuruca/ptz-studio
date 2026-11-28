@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
where python >nul 2>nul && (set PY=python) || (set PY=py)
%PY% -u diagnostico_atraso.py 192.168.10.88 > resultado_atraso_ndi.txt 2>&1
type resultado_atraso_ndi.txt
pause
