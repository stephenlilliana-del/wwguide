@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
where python >nul 2>nul
if errorlevel 1 goto missing_python
python -m wwguide %*
set "rc=%errorlevel%"
goto finish

:missing_python
echo 找不到 Python。请安装 Python 并将 python.exe 加入 PATH。
set "rc=1"

:finish
if not "%rc%"=="0" if "%~1"=="" pause
popd
endlocal & exit /b %rc%
