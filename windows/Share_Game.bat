@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Fighting Force Recompiled - share the game
rem ------------------------------------------------------------------------
rem The host runs this once after Setup.bat has built the game. It packs the
rem built game into one ZIP for the friends (tools\ff_share_game.py): they
rem extract it, start Play.bat and choose their own disc. Nothing is built
rem or installed on their PCs.
rem
rem Why: every PC in a match must run the very same game file, and two
rem builds are never the same file. So the friends play the host's build.
rem After building again (a newer ZIP, Setup.bat), share again.
rem
rem Works from the install folder's windows\ and from the top of the
rem players' ZIP (then it uses C:\RecompDev\FightingForceRecomp, or FF_DIR).
rem ------------------------------------------------------------------------

set "FF=%~dp0.."
if exist "%~dp0..\tools\ff_share_game.py" goto :have_folder
set "FF=C:\RecompDev\FightingForceRecomp"
if defined FF_DIR set "FF=%FF_DIR%"
:have_folder
cd /d "%FF%" 2>nul
if errorlevel 1 goto :no_folder
if not exist "tools\ff_share_game.py" goto :no_folder

set "PYCMD="
if exist "python\python.exe" set PYCMD="%CD%\python\python.exe"
if defined PYCMD goto :py_ok
py -3 --version >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if defined PYCMD goto :py_ok
python --version >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if not defined PYCMD goto :no_python
:py_ok

echo.
echo   Packing the built game for your friends ...
echo.
%PYCMD% tools\ff_share_game.py
if errorlevel 1 goto :failed
echo.
echo   The ZIP is in "%CD%\dist". This folder opens now.
start "" explorer "%CD%\dist"
echo.
pause
exit /b 0

:no_folder
echo   No built game found in "%FF%".
echo   Run Setup.bat first (it builds the game there), then this file again.
echo.
pause
exit /b 1

:no_python
echo   Python was not found. Run Setup.bat first: it brings its own Python.
echo.
pause
exit /b 1

:failed
echo.
echo   Packing stopped: the lines above say why. Copy them and send them to
echo   whoever helps you.
echo.
pause
exit /b 1
