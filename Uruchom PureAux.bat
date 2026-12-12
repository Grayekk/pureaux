@echo off
cd /d "%~dp0"
rem Jesli jest zbudowany PureAux.exe - uruchom go (te same ustawienia co skrot na pulpicie).
if exist "dist\PureAux\PureAux.exe" (
  start "" "dist\PureAux\PureAux.exe"
  exit /b
)
python -c "import sounddevice, scipy, numpy, PIL" 2>nul || python -m pip install -r requirements.txt
start "" pythonw pureaux.py
