@echo off
cd /d "%~dp0"
echo Instalando OpenCV (preview de video)...
where python >nul 2>nul && (set PY=python) || (set PY=py)
%PY% -m pip install --upgrade opencv-python > instalar_video.log 2>&1
type instalar_video.log
echo.
echo Pronto. Feche esta janela e abra o programa de novo.
pause
