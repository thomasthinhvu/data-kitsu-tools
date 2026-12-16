@echo off
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
cd /d "%~dp0rust"
echo Running Data Kitsu Tools (Rust Release)...
cargo run --release
if errorlevel 1 (
    echo.
    echo [ERROR] App exited with code %errorlevel%.
    pause
)
