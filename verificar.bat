@echo off
setlocal enabledelayedexpansion
title Verificador Normativo - SGSSS Colombia
color 0B
cd /d "%~dp0"

echo.
echo   ============================================
echo     VERIFICADOR NORMATIVO - SGSSS Colombia
echo   ============================================
echo.

REM --- Primera vez: crear entorno e instalar dependencias ---
if not exist ".venv" (
    echo   [Primera vez] Configurando entorno, esto puede tardar un minuto...
    echo.
    python -m venv .venv
    if errorlevel 1 (
        echo   ERROR: no se pudo crear el entorno virtual. Tienes Python instalado?
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet
    echo   Entorno listo.
    echo.
)

REM --- Verificar que existe .env configurado ---
if not exist ".env" (
    echo   No se encontro el archivo .env
    echo   Copia .env.example a .env y configura GOOGLE_CLOUD_PROJECT antes de continuar.
    echo.
    pause
    exit /b 1
)

REM --- Verificar credenciales de Google Cloud (ADC) ---
if not exist "%APPDATA%\gcloud\application_default_credentials.json" (
    echo   No se detectaron credenciales de Google Cloud.
    echo   Ejecuta primero en una terminal:  gcloud auth application-default login
    echo.
    pause
    exit /b 1
)

echo   Escribe una norma o pregunta para verificar.
echo   Escribe 'salir' para cerrar el programa.
echo.

:consulta
set "consulta="
set /p consulta="  Norma a verificar > "

if "!consulta!"=="" goto consulta
if /i "!consulta!"=="salir" goto fin

echo.
".venv\Scripts\python.exe" verificador.py "!consulta!"
echo.
echo   ----------------------------------------------
goto consulta

:fin
echo.
echo   Hasta luego.
timeout /t 2 >nul
endlocal
