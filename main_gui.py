"""
main_gui.py — GUI 런처 엔트리포인트
  python main_gui.py  로 실행

내부적으로 utils/launcher.py 의 tkinter 창을 엽니다.
  - 최초 실행 시 API 설정 다이얼로그 자동 표시
  - [▶ 시작] → 엔진 + Streamlit 기동
  - [🌐 브라우저 열기] → http://localhost:8501
"""
from utils.launcher import main

if __name__ == "__main__":
    main()
