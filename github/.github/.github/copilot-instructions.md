## 기술 스택
- **Language**: Python 3.15
- **Framework**: Flask 3.1.0
- **Database / Backend**: Supabase
- **Frontend / Styling**: Bootstrap 5.3
- **Deployment**: Azure App Service B1

## 코딩 규칙
- **언어 및 스타일**:
  - 주석은 항상 **한국어**를 사용합니다.
  - 사용자 환경에 표시되는 에러 메시지는 **한국어**로 작성합니다.
  - 모든 HTML 및 UI 디자인에는 **Bootstrap 5 (5.3)** 스타일을 적용합니다.
- **환경 변수**:
  - 환경변수를 읽어올 때는 항상 `os.getenv()`를 사용합니다.
  - `.env` 파일을 코드 내에서 직접 참조하거나 하드코딩해서는 안 됩니다.
- **Supabase 연동**:
  - Supabase 클라이언트를 사용할 때는 항상 공식 라이브러리인 `supabase-py`를 사용합니다.
  - 직접적인 SQL 쿼리 실행(raw SQL)은 금지하며, 라이브러리가 제공하는 메서드를 활용하여 데이터 조작 및 조회를 수행합니다.
  - 사용자 소유 데이터는 `SUPABASE_PUBLISHABLE_KEY`와 해당 사용자의 Supabase access token(JWT)으로 조회·수정하고, RLS 정책으로 접근을 제어합니다.
  - 공개 데이터 요청은 publishable key와 공개 RLS 정책을 사용합니다. 로그인한 사용자의 JWT가 필요한 요청에는 해당 사용자의 JWT를 전달합니다.
  - JWT가 없거나 인증·RLS 오류가 발생해도 secret key로 대체하지 않습니다. 기존 인증 흐름과 토큰 전달·저장 방식을 확인하고, 보안 설계 변경이 필요하면 먼저 사용자에게 확인합니다.
  - Flask 기본 세션 쿠키는 서명되지만 암호화되지 않으므로 Supabase 토큰을 그대로 저장하지 않습니다. 토큰은 안전한 서버 측 저장 방식으로 관리합니다.
  - `SUPABASE_SECRET_KEY`는 RLS 우회가 실제로 필요한 신뢰된 서버 관리 작업에만 사용합니다. 클라이언트·브라우저 코드에 넣거나 로그에 기록하지 않습니다.
  - Supabase access/refresh token은 Flask-Session의 파일시스템 기반 서버 측 세션에 저장합니다. 브라우저 쿠키에는 세션 ID만 저장하고 JWT를 직접 넣지 않습니다. 세션 저장 경로는 SESSION_FILE_DIR 환경변수로 설정하며 os.getenv()로 읽습니다. 저장소는 소스 저장소 밖에 두고, 파일 접근 권한을 제한합니다.
  - Azure App Service에서는 임시 디렉터리가 아닌 지속 가능한 경로를 설정합니다. 파일시스템 세션은 인스턴스 간 공유되지 않으므로 여러 인스턴스로 확장하기 전에는 사용자에게 확인합니다.
  