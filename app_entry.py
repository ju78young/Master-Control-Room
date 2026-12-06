"""PyInstaller 진입점.

`sdi_monitor/__main__.py`는 패키지 안에서 상대 import(`from .config import ...`)를 쓰므로
PyInstaller가 그 파일을 최상위 스크립트로 분석하면 실행 시 import가 깨진다.
묶을 때는 이 파일을 진입점으로 삼아 패키지 문맥을 그대로 유지한다.

    python -m PyInstaller SDI_Monitor.spec --noconfirm --clean
"""
from sdi_monitor.__main__ import main

if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()      # 묶은 실행 파일에서 pywebview·스레드 안전
    raise SystemExit(main())
