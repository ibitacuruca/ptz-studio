@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
where python >nul 2>nul && (set PY=python) || (set PY=py)
%PY% -u teste_conexao.py 192.168.10.88 > diagnostico.txt 2>&1
type diagnostico.txt
echo.
echo (resultado salvo em diagnostico.txt)
pause
