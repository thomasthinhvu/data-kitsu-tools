@echo off
setlocal EnableDelayedExpansion
title Data Kitsu Tools - Windows Installer & Builder
echo ======================================================
echo   Data Kitsu Tools (Rust + Tauri v2) - Windows Setup
echo ======================================================

where cargo >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [1/3] Rust toolchain not found. Attempting install via winget...
    where winget >nul 2>&1
    if %ERRORLEVEL% EQU 0 (
        winget install -e --id Rustlang.Rustup --accept-source-agreements --accept-package-agreements
        set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
    ) else (
        echo Please install Rust from https://rustup.rs and re-run install.bat
        exit /b 1
    )
) else (
    echo [1/3] Rust toolchain found.
)

echo [2/3] Building DataKitsuTools.exe (Release, optimized)...
cargo build --release --manifest-path rust\Cargo.toml
if %ERRORLEVEL% NEQ 0 (
    echo Build failed! Ensure Visual Studio C++ Build Tools (MSVC) and WebView2 Runtime are installed.
    exit /b 1
)

if not exist dist_rust mkdir dist_rust
copy /Y rust\target\release\DataKitsuTools.exe dist_rust\DataKitsuTools.exe >nul
echo [3/3] Done! Executable ready at: dist_rust\DataKitsuTools.exe
pause
