# VIBE-FASHION

Python 3.15과 Flask로 만든 한국어 패션 쇼핑몰 예제입니다. 앱 팩토리 패턴으로 앱을 만들고, 상품 검색, 카테고리 필터, 장바구니, SQLite 주문 저장을 제공합니다. Supabase 환경변수도 설정할 수 있으며, 현재 주문과 재고 데이터는 SQLite에 저장합니다.

## 시작하기

PowerShell에서 프로젝트 폴더를 열고 실행합니다.

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python app.py
```

`.env` 파일의 `SECRET_KEY`를 임의의 긴 문자열로 바꾼 뒤 `http://localhost:5000`을 여세요. SQLite 데이터베이스는 처음 실행할 때 `instance/vibe-fashion.sqlite`에 만들어집니다.

Windows에서는 가상환경과 의존성을 설치한 후 `start-server.bat`을 더블클릭해 서버를 실행할 수도 있습니다. 실행 창을 열어 둔 채 브라우저에서 `http://localhost:5000`을 열고, 종료하려면 실행 창에서 `Ctrl+C`를 누르세요.

## 폴더 구성

```text
app.py                  앱 팩토리와 앱 실행
routes/shop.py          상품, 장바구니, 주문 경로와 SQLite 처리
templates/              Flask/Jinja 화면
static/style.css        Bootstrap 보완 스타일
instance/               SQLite 데이터베이스
.env.example            로컬 환경변수 예시
```

## 배포 실행

Gunicorn을 지원하는 Linux 서버에서는 다음처럼 실행할 수 있습니다.

```bash
gunicorn app:app
```

데모 화면의 주문은 실제 결제를 진행하지 않습니다. `.env`에 실제 비밀키를 넣었다면 절대 공개 저장소에 올리지 마세요.

## 테스트

```powershell
python -m unittest discover -s tests -v
```

## 이메일 인증 설정

`.env`에 `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, 고정된 `SECRET_KEY`,
`SITE_URL`을 설정하세요. `SITE_URL` 기본값은 `http://localhost:5000`입니다.
운영 환경에서는 HTTPS 주소와 안전한 비밀키를 사용하세요.

Supabase Auth에서 이메일 가입과 이메일 확인을 활성화하고 이메일 템플릿의 기본
`{{ .ConfirmationURL }}`을 사용하세요. Supabase Site URL을 `SITE_URL`과 동일하게
설정하고 Redirect URLs에 `SITE_URL/auth/confirm`과
`SITE_URL/auth/reset-password`를 각각 허용하세요. 가입 또는 재설정을 시작한
브라우저와 이메일 링크를 여는 브라우저가 같아야 하며 접속 hostname도 `SITE_URL`과
같아야 합니다 (`localhost`와 `127.0.0.1`은 다릅니다).

PKCE verifier와 재설정 코드는 Flask의 서명된 브라우저 세션에 일시 보관되며
암호화되지는 않습니다. 운영 환경에서는 HTTPS를 사용하고 프록시와 웹 서버의
접근 로그에 인증 콜백의 쿼리 문자열이 기록되지 않도록 설정하세요.
`python app.py` 개발 서버는 두 콜백의 쿼리 문자열을 접근 로그에서 제외합니다.
이메일 발송과 실제 메일 수신은 Supabase 프로젝트에서 확인해야 합니다.
