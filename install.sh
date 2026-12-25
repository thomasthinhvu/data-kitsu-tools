#!/usr/bin/env bash
set -euo pipefail

echo "======================================================"
echo "  Data Kitsu Tools (Rust + Tauri v2) - Setup & Build"
echo "======================================================"

OS="$(uname -s)"
if [ "$OS" = "Linux" ]; then
  echo "[1/3] Installing system dependencies for Tauri v2 (Linux)..."
  if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y build-essential curl wget file pkg-config libssl-dev \
      libwebkit2gtk-4.1-dev libgtk-3-dev libayatana-appindicator3-dev librsvg2-dev libxdo-dev
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y gcc-c++ curl wget file openssl-devel pkgconf-pkg-config \
      webkit2gtk4.1-devel gtk3-devel libappindicator-gtk3-devel librsvg2-devel
  elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -S --needed --noconfirm base-devel curl wget file openssl pkgconf \
      webkit2gtk-4.1 gtk3 libappindicator-gtk3 librsvg
  else
    echo "Unknown package manager. Please install webkit2gtk-4.1 and gtk3 dev packages manually."
  fi
elif [ "$OS" = "Darwin" ]; then
  echo "[1/3] Checking Xcode Command Line Tools (macOS)..."
  if ! xcode-select -p >/dev/null 2>&1; then
    xcode-select --install || true
    echo "Please complete Xcode Command Line Tools installation and re-run ./install.sh"
    exit 1
  fi
fi

if ! command -v cargo >/dev/null 2>&1; then
  echo "[2/3] Installing Rust toolchain via rustup..."
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
  # shellcheck disable=SC1091
  source "$HOME/.cargo/env"
else
  echo "[2/3] Rust toolchain found."
fi

echo "[3/3] Building DataKitsuTools (Release, optimized)..."
cargo build --release --manifest-path rust/Cargo.toml
mkdir -p dist_rust
cp rust/target/release/DataKitsuTools dist_rust/DataKitsuTools
echo "Done! Executable ready at: dist_rust/DataKitsuTools"
