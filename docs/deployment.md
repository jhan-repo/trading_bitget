# 배포 가이드

## 현재 단계: PC 테스트

### 실행 방법 (Python 직접)
```bash
pip install -r requirements.txt
python main_gui.py   # GUI 런처 (권장)
# 또는
python main.py       # CLI 엔진
# → Streamlit 서버 자동 시작 → 브라우저 http://localhost:8501
```

### EXE 빌드 (Python 미설치 PC 배포용)
```bash
pip install -r requirements.txt
pip install pyinstaller
pyinstaller build_exe.spec
# → dist/BitgetBot/BitgetBot.exe 생성
```

`main_gui.py` / `utils/launcher.py` 역할:
1. 최초 실행 시 API 설정 다이얼로그 자동 표시
2. Streamlit 서버를 subprocess로 시작
3. tkinter 런처 창 표시 (브라우저를 닫아도 재접속 가능)
4. 프로세스 종료 시 Streamlit 서버도 함께 종료

### 런처 창 (tkinter)

```
┌────────────────────────────────────────┐
│  📈 Bitget 매매 봇                      │
│  Grid + Martingale 양방향 자동매매      │
│  🔒 API 설정: 저장됨                    │
│  엔진 실행 중...                        │
│  [▶ 시작] [🌐 브라우저 열기] [■ 중지]   │
│  [🔑 API 설정 변경]                     │
└────────────────────────────────────────┘
```

- **[▶ 시작]** (🔴 실운영 / 🟡 데모 패널 각각): 해당 인스턴스의 엔진 + Streamlit만 독립 기동 (실운영 :8501, 데모 :8502 — 동시 실행 가능)
- **[🌐 브라우저 열기]**: 탭을 닫았을 때 재오픈
- **[🔑 API 설정 변경]**: 기존 비밀번호 확인 후 API 키 변경
- **[■ 중지]**: 엔진 종료

### EXE 배포 패키지 구성
```
BitgetBot/                 ← dist/BitgetBot/ 폴더 전체 전달
├── BitgetBot.exe          # 메인 실행 파일
├── _internal/             # 런타임 (필수, 삭제 금지)
└── config/
    └── settings.yaml      # 기본 설정 (paper_mode: true 권장)
```

- API 키는 첫 실행 시 다이얼로그에서 입력 → `config/api_config.enc` 에 AES-256 암호화 저장
- `BitgetBot.exe`만 단독 배포하지 말 것 (`_internal/` 필수)

---

## 모의매매 배포 (타인 테스트)

1. `dist/BitgetBot/` 폴더 전체 전달
2. `settings.yaml`에서 `trading.paper_mode: true` 설정
3. 실제 주문 없이 가상 포지션으로 전략 검증
4. 텔레그램 설정은 각자 첫 실행/UI에서 입력

---

## VPS 클라우드 배포 (추후)

### 권장 환경
- Ubuntu 22.04 LTS, Python 3.11+
- RAM 2GB 이상 (Streamlit + 엔진)

### Docker Compose 실행
```bash
git clone <repo>
cd trading_bitget
cp config/settings.yaml.example config/settings.yaml  # 설정 편집
docker compose up -d
```

`docker-compose.yml` 구성:
```yaml
services:
  app:
    build: .
    ports:
      - "8501:8501"
    volumes:
      - ./config:/app/config
      - ./data:/app/data
    restart: unless-stopped

  nginx:
    image: nginx:alpine
    ports:
      - "443:443"
    volumes:
      - ./nginx.conf:/etc/nginx/nginx.conf
      - ./certs:/etc/nginx/certs
    depends_on: [app]
```

### nginx HTTPS 설정
```nginx
server {
    listen 443 ssl;
    ssl_certificate /etc/nginx/certs/cert.pem;
    ssl_certificate_key /etc/nginx/certs/key.pem;

    location / {
        proxy_pass http://app:8501;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

### Streamlit 인증 추가 (VPS)
```python
# ui/app.py
import streamlit_authenticator as stauth

authenticator = stauth.Authenticate(
    credentials=...,
    cookie_name="trading_bot",
    key="secret_key",
    cookie_expiry_days=1
)
authenticator.login()
```

### 업데이트 방법
```bash
git pull origin main
docker compose restart app
```
업데이트 서버 불필요 — git pull 후 재시작으로 충분

---

## 주요 라이브러리

```
ccxt[pro]>=4.0          # Bitget WebSocket + REST
streamlit>=1.30         # 대시보드 UI
plotly>=5.0             # 차트
aiosqlite>=0.19         # 비동기 DB
pandas>=2.0             # 데이터 처리
numpy>=1.24             # 계산
cryptography>=41.0      # API 키 암호화
python-telegram-bot>=20 # 텔레그램 (async)
streamlit-authenticator # VPS 인증 (선택)
pyinstaller>=6.0        # EXE 빌드 (선택)
```
