@echo off
setlocal
chcp 65001 >nul
title Kasimov Taxi
pushd "%~dp0" || exit /b 1
if not exist "scripts\windows.sh" (
    echo Распакуйте весь ZIP в отдельную папку, затем откройте Start.cmd из неё.
    goto error
)
wsl.exe --exec bash -lc "exec bash scripts/windows.sh"
if errorlevel 1 goto error
popd
exit /b 0

:error
echo Проверьте WSL2 и дистрибутив Ubuntu по умолчанию. Инструкция в README.md.
pause
popd
exit /b 1
