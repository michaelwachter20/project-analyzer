@echo off
rem Double-click this file to open Project Analyzer's window. It does what double-clicking "Project Analyzer.pyw" does,
rem for a PC where .pyw files don't open with Python (another program took the file type, or none was ever set).
rem
rem It starts the .pyw with the Python launcher's windowed pyw.exe, so no console stays open; the .pyw itself finds
rem Python 3.12 or newer and says in a message box if something stops it. Without the launcher it falls back to
rem pythonw.exe on PATH, then to Windows' own file association. This file must keep Windows (CRLF) line endings:
rem .gitattributes says so.

set "PYW=%~dp0Project Analyzer.pyw"

where pyw.exe >nul 2>nul
if %errorlevel%==0 (
  start "" pyw.exe "%PYW%"
  exit /b 0
)

where pythonw.exe >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw.exe "%PYW%"
  exit /b 0
)

start "" "%PYW%"
