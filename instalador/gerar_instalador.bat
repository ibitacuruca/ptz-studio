@echo off
rem Gera o instalador do PTZ Studio neste PC (precisa do Python e do Inno Setup 6).
rem Normalmente não é preciso: o GitHub gera o instalador sozinho a cada atualização.
cd /d "%~dp0\.."
python -m pip install -r requirements.txt pyinstaller || goto erro
python -m PyInstaller --noconfirm --clean --windowed --name "PTZ Studio" --collect-submodules ptz app.py || goto erro
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" instalador\ptz_studio.iss || goto erro
echo.
echo Pronto: o instalador esta na pasta "saida".
pause
exit /b 0
:erro
echo.
echo Algo deu errado. Veja as mensagens acima.
pause
exit /b 1
