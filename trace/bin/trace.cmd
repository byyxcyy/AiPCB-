@echo off
rem ==========================================================================
rem  Trace launcher for Windows  (v0.16 step 5)                  bin\trace.cmd
rem
rem  Same contract as the POSIX launcher bin/trace:
rem    * put <repo>\service on PYTHONPATH - no install step, no .pth files
rem    * run python -m tracelab.cli with every argument forwarded verbatim
rem    * return the CLI exit code unchanged (0 pass / 2 criteria failed /
rem      3 tool unavailable / 1 gate or usage error)
rem
rem  Why this file is ASCII-only: cmd.exe decodes batch files with the active
rem  console code page (often 936 or 1252), so Chinese text here would come out
rem  as mojibake. Python prints the Chinese output itself (PEP 528 writes
rem  UTF-16 through the console API), so nothing is lost.
rem
rem  NOT VERIFIED ON A REAL WINDOWS MACHINE - review-level acceptance only.
rem  See design doc 07 (v0.16 step 5) and ADR-035. First run on a real box:
rem      bin\trace.cmd doctor --json
rem ==========================================================================
setlocal

rem ---- repo layout: resolve ..\ once, so a relative cwd cannot mislead -----
set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"
set "SERVICE=%ROOT%\service"
if not exist "%SERVICE%\tracelab\cli.py" goto :missing_repo

rem ---- interpreter: TRACE_PYTHON, then "py -3", then python, then python3 --
rem The 3.9 gate is really run (not parsed): a stub like the Microsoft Store
rem alias answers "not found" only when something is executed.
set "GATE=import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"
if defined TRACE_PYTHON goto :try_env
goto :try_py

:try_env
rem strip caller quotes first (set "X=%Y:"=%" is the standard idiom), then add
rem exactly one pair: quoting a path with spaces must not become "C:\a b\py.exe
set "PY=%TRACE_PYTHON:"=%"
set "PY="%PY%""
%PY% -c "%GATE%" >nul 2>nul
if errorlevel 1 goto :bad_env
goto :run

:try_py
where py >nul 2>nul
if errorlevel 1 goto :try_python
py -3 -c "%GATE%" >nul 2>nul
if errorlevel 1 goto :try_python
set "PY=py -3"
goto :run

:try_python
where python >nul 2>nul
if errorlevel 1 goto :try_python3
python -c "%GATE%" >nul 2>nul
if errorlevel 1 goto :try_python3
set "PY=python"
goto :run

:try_python3
where python3 >nul 2>nul
if errorlevel 1 goto :no_python
python3 -c "%GATE%" >nul 2>nul
if errorlevel 1 goto :no_python
set "PY=python3"
goto :run

rem ---- run ----------------------------------------------------------------
:run
if defined PYTHONPATH goto :prepend
set "PYTHONPATH=%SERVICE%"
goto :exec

:prepend
set "PYTHONPATH=%SERVICE%;%PYTHONPATH%"

:exec
rem UTF-8 mode: redirected output stays writable even for the few non-GBK
rem glyphs in reports (the console path uses WriteConsoleW anyway).
set "PYTHONUTF8=1"
%PY% -m tracelab.cli %*
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%

rem ---- failures map to exit code 3 = "tool unavailable", never to 0 --------
:missing_repo
echo x Trace repo is incomplete: missing %SERVICE%\tracelab\cli.py
echo   Run this from a checkout of the Trace repository ^(bin\trace.cmd lives in it^).
exit /b 3

:no_python
echo x Python 3.9+ not found ^(tried TRACE_PYTHON, py -3, python, python3^).
echo   Install Python 3.9+ from https://www.python.org/downloads/windows/
echo   or set TRACE_PYTHON to the interpreter, then re-run this command.
exit /b 3

:bad_env
echo x TRACE_PYTHON="%TRACE_PYTHON%" is not a Python 3.9+ interpreter.
echo   Fix it or unset it ^(an explicit setting is never silently ignored^).
exit /b 3
