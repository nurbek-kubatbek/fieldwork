# Setup Guide

Requirements: **Python 3.11+** and **Poetry**

---

## 1. Install Python 3.11+

### macOS
```bash
brew install python@3.11
```
Or download from [python.org](https://www.python.org/downloads/).

### Windows
Download the installer from [python.org](https://www.python.org/downloads/).
During installation, check **"Add Python to PATH"**.

### Linux (Ubuntu/Debian)
```bash
sudo apt update
sudo apt install python3.11 python3.11-venv
```

---

## 2. Install Poetry

### macOS / Linux
```bash
curl -sSL https://install.python-poetry.org | python3 -
```
Then add Poetry to your PATH (add this line to `~/.zshrc` or `~/.bashrc`):
```bash
export PATH="$HOME/.local/bin:$PATH"
```
Reload your shell:
```bash
source ~/.zshrc   # or source ~/.bashrc
```

### Windows (PowerShell)
```powershell
(Invoke-WebRequest -Uri https://install.python-poetry.org -UseBasicParsing).Content | python -
```
Then add `%APPDATA%\Python\Scripts` to your system PATH.

Verify installation:
```bash
poetry --version
```

---

## 3. Clone the repo

```bash
git clone git@github.com:nurbek-kubatbek/fieldwork.git
cd fieldwork
```

---

## 4. Install dependencies

```bash
poetry install
```

---

## 5. Activate the virtual environment

### macOS / Linux
```bash
poetry shell
```

### Windows
```powershell
poetry shell
```

You're ready. Run any script from the repo root:
```bash
python cadastral/cadastr_parser.py
```