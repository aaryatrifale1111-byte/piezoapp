@echo off
REM Builds dist\PiezoControl.exe  (run on your HOME laptop - needs internet once for PyInstaller)
cd /d "%~dp0"
echo.
echo === Python in use ===
python -c "import sys, struct; print(sys.version); print('bits:', struct.calcsize('P')*8)"
if errorlevel 1 (
  echo Python not found on PATH. Install Python 3.10+ from python.org ^(tick "Add to PATH"^).
  pause & exit /b 1
)
echo.
echo === Quick self-test (simulation) ===
python tests\test_simulation.py
if errorlevel 1 (
  echo Self-test FAILED - not building.
  pause & exit /b 1
)
echo.
echo === Installing PyInstaller and pyserial ===
python -m pip install --upgrade pyinstaller pyserial
echo.
echo === Building ===
python -m PyInstaller --noconfirm --clean --onefile --windowed --hidden-import serial --name PiezoControl PiezoControl.py
if errorlevel 1 ( echo BUILD FAILED & pause & exit /b 1 )
python -m PyInstaller --noconfirm --onefile --console --name listener listener.py
echo.
echo Done:  dist\PiezoControl.exe   and   dist\listener.exe
echo Copy both to the work PC (any folder). Settings + log are saved next to the EXE.
pause