@echo off
cd /d "%~dp0"
setlocal
set "ELCANO_AUTOMATICO=0"
if /I "%~1"=="--automatico" (
    if not "%~2"=="" goto uso
    set "ELCANO_AUTOMATICO=1"
)
set "PYTHON=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not exist "%PYTHON%" set "PYTHON=python.exe"
set "ELCANO_SEGURO=%LOCALAPPDATA%\Mi-lista-IPTV\operacion\elcano_seguro.py"
if not exist "%ELCANO_SEGURO%" (
    echo ERROR: Falta el ejecutor seguro de Elcano. Las listas se conservan.
    set "ELCANO_EXIT=1"
    goto finalizar
)
if "%ELCANO_AUTOMATICO%"=="1" goto normal
if /I "%~1"=="--forzar-metadatos" goto metadatos
if not "%~1"=="" goto uso
:normal
"%PYTHON%" -B "%ELCANO_SEGURO%" "%CD%"
set "ELCANO_EXIT=%errorlevel%"
goto finalizar

:metadatos
if not "%~2"=="" goto uso
"%PYTHON%" -B "%ELCANO_SEGURO%" "%CD%" --forzar-metadatos
set "ELCANO_EXIT=%errorlevel%"
goto finalizar

:uso
echo Uso: ejecutar_y_subir.bat [--forzar-metadatos]
set "ELCANO_EXIT=2"
goto finalizar

:finalizar
if "%ELCANO_EXIT%"=="0" exit /b 0
echo.
echo Elcano termino con codigo %ELCANO_EXIT%.
exit /b %ELCANO_EXIT%
