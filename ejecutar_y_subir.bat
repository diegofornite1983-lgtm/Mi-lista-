@echo off
cd /d "%~dp0"
setlocal
set "PYTHON=C:\Users\diego\AppData\Local\Programs\Python\Python314\python.exe"
if not exist "%PYTHON%" set "PYTHON=python.exe"
set "ELCANO_SEGURO=%LOCALAPPDATA%\Mi-lista-IPTV\operacion\elcano_seguro.py"
if not exist "%ELCANO_SEGURO%" (
    echo ERROR: Falta el ejecutor seguro de Elcano. Las listas se conservan.
    exit /b 1
)
"%PYTHON%" -B "%ELCANO_SEGURO%" "%CD%"
exit /b %errorlevel%
