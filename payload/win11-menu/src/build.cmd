@echo off
setlocal
rem Rebuild AITerminalShellExt.dll & AITerminalMenuHost.exe using VS 2022 x64 Build Tools
if "%VSCMD_VER%"=="" (
  for %%P in (
    "C:\Program Files\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
    "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"
    "D:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
  ) do (
    if exist "%%~P" (
      call "%%~P" >nul
      goto :env_ready
    )
  )
  echo Please run from a Visual Studio x64 Native Tools Command Prompt.
  exit /b 1
)
:env_ready
pushd "%~dp0.."
cl /nologo /O2 /MT /W4 /WX /EHsc /DUNICODE /D_UNICODE /LD src\AITerminalShellExt.cpp /Fe:AITerminalShellExt.dll /link /DEF:src\AITerminalShellExt.def /OPT:REF /OPT:ICF
if errorlevel 1 exit /b 1
cl /nologo /O2 /MT /W4 /WX /DUNICODE /D_UNICODE src\AITerminalMenuHost.cpp /Fe:AITerminalMenuHost.exe /link /SUBSYSTEM:WINDOWS /OPT:REF /OPT:ICF
if errorlevel 1 exit /b 1
del /q AITerminalShellExt.obj AITerminalShellExt.lib AITerminalShellExt.exp AITerminalMenuHost.obj 2>nul
popd
echo Build succeeded.
