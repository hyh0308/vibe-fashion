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

`.env` 파일의 `SECRET_KEY`를 임의의 긴 문자열로 바꾼 뒤 `http://127.0.0.1:5000`을 여세요. SQLite 데이터베이스는 처음 실행할 때 `instance/vibe-fashion.sqlite`에 만들어집니다.

Windows에서는 가상환경과 의존성을 설치한 후 `start-server.bat`을 더블클릭해 서버를 실행할 수도 있습니다. 실행 창을 열어 둔 채 브라우저에서 `http://127.0.0.1:5000`을 열고, 종료하려면 실행 창에서 `Ctrl+C`를 누르세요.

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
