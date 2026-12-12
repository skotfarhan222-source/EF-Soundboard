@echo off
setlocal enabledelayedexpansion

echo ========================================================
echo   EF-soundboard - Windows EXE Build Script
echo ========================================================
echo.

cd /d "%~dp0"

set "PYTHON_EXE=.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" (
    echo [INFO] Virtual environment .venv belum ditemukan. Membuat .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Gagal membuat virtual environment. Pastikan Python 3.11+ sudah terpasang.
        pause
        exit /b 1
    )
    echo [INFO] Menginstal dependencies dari requirements.txt...
    "%PYTHON_EXE%" -m pip install --upgrade pip
    "%PYTHON_EXE%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Gagal menginstal dependencies.
        pause
        exit /b 1
    )
)

echo [1/3] Membersihkan folder build sebelumnya (mempertahankan dist\data)...
if exist "build" rmdir /s /q "build"
if exist "dist\EF-soundboard.exe" del /f /q "dist\EF-soundboard.exe"
if exist "dist\FarhanSoundboard.exe" del /f /q "dist\FarhanSoundboard.exe"

echo [2/3] Membangun EF-soundboard.exe menggunakan PyInstaller...
"%PYTHON_EXE%" -m PyInstaller --clean --noconfirm ef_soundboard.spec
if errorlevel 1 (
    echo.
    echo [ERROR] Build PyInstaller gagal! Periksa pesan error di atas.
    pause
    exit /b 1
)

echo [3/3] Verifikasi hasil build...
if exist "dist\EF-soundboard.exe" (
    echo.
    echo ========================================================
    echo   BUILD BERHASIL!
    echo   File EXE : %cd%\dist\EF-soundboard.exe
    echo ========================================================
    echo   Jalankan langsung EF-soundboard.exe tanpa IDE.
    echo   Folder "data\" akan otomatis dibuat di sebelah EXE.
    echo.
) else (
    echo [ERROR] File dist\EF-soundboard.exe tidak ditemukan.
    exit /b 1
)

endlocal
