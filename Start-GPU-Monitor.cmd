@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 goto try_python
py -3 "vesper_gpu.py" --open %*
goto finished
:try_python
where python >nul 2>&1
if errorlevel 1 goto missing_python
python "vesper_gpu.py" --open %*
goto finished
:missing_python
echo Python 3.9 or newer is required. Install Python from https://www.python.org/downloads/
echo Then run this launcher again. No pip packages are needed.
:finished
echo.
pause
