@echo off
rem Gera dist\MigradorGdoor.exe (precisa de Python + "pip install pyinstaller").
cd /d "%~dp0"
py -m PyInstaller --noconfirm --clean --onefile --console ^
  --name MigradorGdoor ^
  --add-data "templates;templates" ^
  --add-data "static;static" ^
  --collect-submodules firebirdsql ^
  app.py
if errorlevel 1 (
  echo.
  echo Falhou ao gerar o exe.
  pause
  exit /b 1
)
if exist mapeamento_estoque.json copy /y mapeamento_estoque.json dist\ >nul
echo.
echo Pronto: dist\MigradorGdoor.exe
pause
