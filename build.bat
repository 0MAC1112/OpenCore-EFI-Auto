@echo off
chcp 65001 >nul
setlocal
set PYTHON=python
if exist "C:\Users\Administrator\AppData\Local\Programs\Python\Python311\python.exe" set PYTHON=C:\Users\Administrator\AppData\Local\Programs\Python\Python311\python.exe

%PYTHON% -m pip install --upgrade pyinstaller
if errorlevel 1 goto :fail

%PYTHON% -m PyInstaller --noconfirm --clean --onefile --windowed --name OpenCore-EFI-Auto ^
  --hidden-import tkinter --hidden-import tkinter.ttk --hidden-import tkinter.filedialog ^
  --hidden-import tkinter.messagebox --hidden-import tkinter.scrolledtext ^
  --distpath dist --workpath build --specpath . src\oc_efi_auto.py
if errorlevel 1 goto :fail

echo.
echo 构建完成：dist\OpenCore-EFI-Auto.exe
pause
exit /b 0

:fail
echo 构建失败，请检查上方错误信息。
pause
exit /b 1