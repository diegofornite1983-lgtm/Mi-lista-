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
if /I "%~1"=="--forzar-metadatos" goto metadatos
if not "%~1"=="" goto uso
"%PYTHON%" -B "%ELCANO_SEGURO%" "%CD%"
exit /b %errorlevel%

:metadatos
if not "%~2"=="" goto uso
"%PYTHON%" -B "%ELCANO_SEGURO%" "%CD%" --forzar-metadatos
exit /b %errorlevel%

:uso
echo Uso: ejecutar_y_subir.bat [--forzar-metadatos]
exit /b 2
