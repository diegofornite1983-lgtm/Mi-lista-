@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ELCANO_AUTOMATICO=0"
set "ELCANO_EXIT=1"
if /I "%~1"=="--automatico" set "ELCANO_AUTOMATICO=1"

cd /d "%~dp0" || goto error_carpeta
set "ELCANO_REPO=%CD%"
set "PYTHON=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not exist "%PYTHON%" set "PYTHON=python.exe"
set "ELCANO_SEGURO=%LOCALAPPDATA%\Mi-lista-IPTV\operacion\elcano_seguro.py"
if not exist "%ELCANO_SEGURO%" goto error_ejecutor

if not "%~2"=="" goto uso
if "%ELCANO_AUTOMATICO%"=="1" goto normal
if /I "%~1"=="--forzar-metadatos" goto metadatos
if not "%~1"=="" goto uso

:normal
echo === ELCANO - INICIANDO ACTUALIZACION ===
"%PYTHON%" -B "%ELCANO_SEGURO%" "%ELCANO_REPO%" 2>&1
set "ELCANO_EXIT=%errorlevel%"
goto finalizar

:metadatos
echo === ELCANO - REVISION DE METADATOS ===
"%PYTHON%" -B "%ELCANO_SEGURO%" "%ELCANO_REPO%" --forzar-metadatos 2>&1
set "ELCANO_EXIT=%errorlevel%"
goto finalizar

:error_carpeta
echo ERROR: No se puede abrir la carpeta del BAT.
goto finalizar

:error_ejecutor
echo ERROR: Falta el ejecutor seguro de Elcano. Las listas se conservan.
goto finalizar

:uso
echo Uso: ejecutar_y_subir.bat [--automatico ^| --forzar-metadatos]
set "ELCANO_EXIT=2"
goto finalizar

:finalizar
echo.
echo Codigo final: %ELCANO_EXIT%
if "%ELCANO_EXIT%"=="0" goto salida_correcta
echo El ciclo no ha finalizado correctamente.
echo Revisa el mensaje anterior y el estado de Elcano.
if "%ELCANO_AUTOMATICO%"=="0" pause
goto salir

:salida_correcta
echo El ejecutor ha terminado sin error.
echo Si ya habia otro ciclo activo, se conserva esa ejecucion.

:salir
endlocal & exit /b %ELCANO_EXIT%
