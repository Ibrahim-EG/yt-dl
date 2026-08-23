#!/usr/bin/env python3
"""
Automated installer for yt-dl on Termux.
Creates virtual environment and installs all dependencies.
"""

import os
import sys
import subprocess
import shutil
from pathlib import Path


def run_command(cmd, description):
    """Run a shell command and handle errors."""
    print(f"\n[*] {description}...")
    try:
        result = subprocess.run(cmd, shell=True, check=True)
        print(f"[✓] {description} completed successfully")
        return True
    except subprocess.CalledProcessError as e:
        print(f"[✗] Error during {description}: {e}")
        return False


def main():
    print("=" * 50)
    print("  yt-dl Installer for Termux")
    print("=" * 50)
    
    home_dir = Path.home()
    venv_path = home_dir / ".venv"
    requirements_file = home_dir / "requirements.txt"
    
    # Step 1: Check if ffmpeg is installed
    print("\n[1] Checking for ffmpeg...")
    result = subprocess.run("which ffmpeg > /dev/null 2>&1", shell=True)
    if result.returncode != 0:
        print("[!] ffmpeg not found. Installing...")
        if not run_command("pkg install -y ffmpeg", "Installing ffmpeg"):
            print("[✗] Failed to install ffmpeg. Please install manually: pkg install ffmpeg")
            sys.exit(1)
    else:
        print("[✓] ffmpeg is already installed")
    
    # Step 2: Check if Python is installed
    print("\n[2] Checking for Python...")
    result = subprocess.run("which python > /dev/null 2>&1", shell=True)
    if result.returncode != 0:
        print("[!] Python not found. Installing...")
        if not run_command("pkg install -y python", "Installing Python"):
            print("[✗] Failed to install Python. Please install manually: pkg install python")
            sys.exit(1)
    else:
        print("[✓] Python is already installed")
    
    # Step 3: Create virtual environment
    print("\n[3] Setting up virtual environment...")
    if venv_path.exists():
        print(f"[!] Virtual environment already exists at {venv_path}")
        response = input("Do you want to recreate it? (y/n): ").strip().lower()
        if response == 'y':
            print("Removing existing virtual environment...")
            shutil.rmtree(venv_path)
            if not run_command(f"python -m venv {venv_path}", "Creating virtual environment"):
                print("[✗] Failed to create virtual environment")
                sys.exit(1)
        else:
            print("[*] Keeping existing virtual environment")
    else:
        if not run_command(f"python -m venv {venv_path}", "Creating virtual environment"):
            print("[✗] Failed to create virtual environment")
            sys.exit(1)
    
    # Step 4: Upgrade pip
    python_exec = venv_path / "bin" / "python"
    pip_exec = venv_path / "bin" / "pip"
    
    print("\n[4] Upgrading pip...")
    run_command(f"{pip_exec} install --upgrade pip", "Upgrading pip")
    
    # Step 5: Install requirements
    if requirements_file.exists():
        print("\n[5] Installing dependencies from requirements.txt...")
        if not run_command(f"{pip_exec} install -r {requirements_file}", "Installing dependencies"):
            print("[✗] Failed to install dependencies")
            sys.exit(1)
    else:
        print(f"\n[!] requirements.txt not found at {requirements_file}")
        print("[*] Skipping dependency installation")
    
    # Step 6: Create convenience command
    print("\n[6] Creating convenience command...")
    termux_bin = Path("/data/data/com.termux/files/usr/bin")
    if termux_bin.exists():
        alias_file = home_dir / ".bashrc"
        alias_command = f'alias ytdl="source {venv_path}/bin/activate && python {home_dir}/audio.py"'
        
        if alias_file.exists():
            with open(alias_file, 'a') as f:
                if alias_command not in open(alias_file).read():
                    f.write(f"\n# yt-dl alias\n{alias_command}\n")
                    print(f"[✓] Added 'ytdl' alias to ~/.bashrc")
                else:
                    print("[✓] 'ytdl' alias already exists in ~/.bashrc")
        else:
            with open(alias_file, 'w') as f:
                f.write(f"# yt-dl alias\n{alias_command}\n")
            print(f"[✓] Created alias in ~/.bashrc")
    
    # Summary
    print("\n" + "=" * 50)
    print("  Installation Complete! ✓")
    print("=" * 50)
    print(f"\nTo use yt-dl:")
    print(f"  1. Activate the virtual environment:")
    print(f"     source {venv_path}/bin/activate")
    print(f"\n  2. Run the tool:")
    print(f"     python {home_dir}/audio.py")
    print(f"\n  OR use the quick alias (after reloading ~/.bashrc):")
    print(f"     source ~/.bashrc")
    print(f"     ytdl")
    print(f"\nDependencies installed:")
    print(f"  - yt-dlp (YouTube downloader)")
    print(f"  - mutagen (metadata/tag management)")
    print(f"  - rich (enhanced CLI output)")
    print(f"\nAll files are in: {home_dir}")
    print("=" * 50 + "\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n[!] Installation cancelled by user.")
        sys.exit(0)
