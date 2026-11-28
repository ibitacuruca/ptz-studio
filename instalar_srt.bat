@echo off
cd /d "%~dp0"
echo Instalando PyAV (leitor de SRT)...
where python >nul 2>nul && (set PY=python) || (set PY=py)
%PY% -m pip install --upgrade av > instalar_srt.log 2>&1
set PYTHONIOENCODING=utf-8
%PY% -u diagnostico_srt2.py 192.168.10.88 > diagnostico_srt2.txt 2>&1
type instalar_srt.log
type diagnostico_srt2.txt
pause
