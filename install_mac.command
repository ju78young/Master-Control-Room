#!/bin/bash
cd "$(dirname "$0")" || exit 1
PY=python3
if ! command -v $PY >/dev/null 2>&1; then
  echo "Python 3.10 이상이 필요합니다. https://www.python.org/downloads/macos/ 또는 brew install python"
  read -r -p "Enter 키를 누르면 닫힙니다." _
  exit 1
fi
if [ ! -d ".venv" ]; then $PY -m venv .venv; fi
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt || {
  echo "패키지 설치 실패 — 네트워크를 확인하세요."
  read -r -p "Enter 키를 누르면 닫힙니다." _
  exit 1
}
chmod +x start_mac.command
echo "설치 완료. start_mac.command 를 더블클릭하세요."
read -r -p "Enter 키를 누르면 닫힙니다." _
