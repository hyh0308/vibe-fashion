# VIBE-FASHION

Python 3.15과 Flask로 만든 한국어 패션 쇼핑몰 예제입니다. 상품 검색과 로그인 기반
장바구니·주문을 제공하며, 회원 데이터는 Supabase의 사용자 JWT와 RLS로 접근합니다.
기존 SQLite 주문은 별도 보관하며 새 화면에서 조회하지 않습니다.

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
routes/shop.py          상품, 장바구니, 주문 경로와 기존 SQLite 보관
routes/session.py       서버 측 브라우저 세션 저장소
supabase/migrations/    Supabase 주문 처리 마이그레이션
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

결제 화면은 토스페이먼츠 테스트 키로 동작하며 실제 결제를 진행하지 않습니다. 시크릿 키와 Supabase 서버 키를 브라우저, 소스 코드, 로그 또는 공개 저장소에 노출하지 마세요.

## 테스트

```powershell
python -m unittest discover -s tests -v
```

## 관리자 대시보드

`/admin`은 `profiles.role`이 `admin`인 계정만 접근할 수 있습니다. 관리자는 로그인 후
마이페이지의 **관리자 대시보드** 버튼으로 이동할 수 있습니다. 전체 통계는
`supabase/migrations/202612300004_admin_dashboard.sql`을 해당 Supabase DB에 적용한
후 조회할 수 있습니다. 이 마이그레이션은 일반 사용자의 프로필 수정 권한을
이름과 전화번호로 제한하며, 관리자 여부를 DB에서도 확인합니다. 적용 전에 기존
관리자 권한이 올바르게 부여되었는지 확인하세요. 기존 관리자 권한은 자동으로
회수하지 않습니다.

오늘은 한국 시간의 주문 생성일 기준입니다. 상품 관리(`/admin/products`)에는
`supabase/migrations/202612300005_admin_products.sql`이 추가로 필요합니다. 상품
재고는 모든 옵션 재고의 합계이며 가격은 기본가입니다. 주문·환불 관리 메뉴는 준비 중입니다.
신규 상품 등록에는 `supabase/migrations/202612300006_admin_create_product.sql`이
필요합니다. 등록된 상품은 옵션과 재고를 추가하기 전까지 구매할 수 없습니다.

## 이메일 인증 설정

`.env`에 `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, 고정된 `SECRET_KEY`,
`SITE_URL`을 설정하세요. `SITE_URL` 기본값은 `http://localhost:5000`입니다.
운영 환경에서는 HTTPS 주소와 안전한 비밀키를 사용하세요.
로컬에서는 시작 스크립트가 안내하는 `http://localhost:5000` 주소로 접속하세요.
`127.0.0.1`로 접속하면 OAuth 콜백의 브라우저 세션과 달라 로그인이 실패할 수 있습니다.

Supabase Auth에서 이메일 가입과 이메일 확인을 활성화하고 이메일 템플릿의 기본
`{{ .ConfirmationURL }}`을 사용하세요. Supabase Site URL을 `SITE_URL`과 동일하게
설정하고 Redirect URLs에 `SITE_URL/auth/confirm`과
`SITE_URL/auth/reset-password`를 각각 허용하세요. 가입 또는 재설정을 시작한
브라우저와 이메일 링크를 여는 브라우저가 같아야 하며 접속 hostname도 `SITE_URL`과
같아야 합니다 (`localhost`와 `127.0.0.1`은 다릅니다).

PKCE verifier와 재설정 코드는 서버 세션에 암호화해 일시 보관합니다.
운영 환경에서는 HTTPS를 사용하고 프록시와 웹 서버의 접근 로그에 인증 및 결제
콜백의 쿼리 문자열이 기록되지 않도록 설정하세요. `python app.py` 개발 서버는
인증 및 결제 콜백의 쿼리 문자열을 접근 로그에서 제외합니다.
이메일 발송과 실제 메일 수신은 Supabase 프로젝트에서 확인해야 합니다.

## 소셜 로그인 및 세션 저장소

브라우저 쿠키에는 임의의 세션 식별자만 저장하며 HttpOnly와 SameSite=Lax를
사용합니다. `SITE_URL`이 HTTPS이면 Secure도 설정합니다. Supabase access/refresh
토큰과 나머지 브라우저 세션 데이터는 서버에서 암호화해 저장합니다. access 토큰
만료 시 refresh 토큰을 갱신하고, 갱신이 실패하면 세션을 삭제하고 재로그인을
요청합니다. 세션의 만료 기간은 30일이며 갱신 시 연장될 수 있습니다. 만료 파일은
다음 로그인 때 정리됩니다.
암호화 키는 고정된 `SECRET_KEY`에서 파생되므로 이를 변경하면 다시 로그인해야 합니다.

로컬에서는 `instance/auth-sessions`를, Azure App Service에서는 인스턴스의
임시 디렉터리를 사용합니다. 현재 저장소는 **단일 인스턴스**와 신뢰할 수 있는
로컬 파일 잠금을 전제로 합니다. Azure에서 인스턴스를 재시작하면 세션이 사라져
다시 로그인해야 할 수 있습니다. 다중 인스턴스에서는 공유 세션 저장소로 교체해야
하며 SQLite 잠금에 의존하는 네트워크 파일 공유를 사용하지 마세요.
`AUTH_SESSION_DIR`로 경로를 변경할 수 있으며 웹에서 접근할 수 없고 신뢰할 수
있는 앱 관리자만 접근할 수 있어야 합니다.

Supabase의 Azure 제공자를 활성화하고 Entra 앱 등록의 웹 리디렉션 URI에
Supabase의 OAuth Callback URL을 등록하세요. Supabase Redirect URLs에도
`SITE_URL/auth/callback`을 추가하세요. 이메일 로그인이 필요한 Microsoft 계정을
사용해야 합니다. Kakao 제공자에는 카카오 앱의 REST API 키와 해당 키의
클라이언트 시크릿을 설정하고, 카카오 앱의 Redirect URI에는 Supabase OAuth
Callback URL을 등록하세요.

로그아웃은 Supabase의 기본 전역 로그아웃을 사용하므로 다른 기기의 Supabase
세션도 종료됩니다. 운영 서버와 프록시는 `/auth/callback`의 쿼리 문자열도
접근 로그에 기록하지 않도록 설정하세요.

## 장바구니와 주문 배포

운영 계정으로 토스 테스트 결제 화면만 체험하려면 앱 DB 주소가 운영 DB 주소와 일치하고,
테스트 DB 주소는 운영 DB와 달라야 합니다. `TOSS_CLIENT_KEY`와
`TOSS_SECRET_KEY`에는 같은 세트의 주문서형 테스트 키(`test_gck_`, `test_gsk_`)를
사용하세요. 이 경로는 토스 테스트 승인만 수행하며 실제 주문, 재고, 장바구니를
변경하지 않습니다. 테스트 결제 결과는 현재 브라우저 세션에서만 확인할 수 있습니다.
이 기능을 끄려면 `TOSS_DEMO_CHECKOUT_ENABLED=false`로 설정하세요.

더미 결제는 별도 테스트 Supabase DB에서 사용할 수 있습니다. 테스트 DB에 필요한
기본 테이블과 데이터를 준비하고 `supabase/migrations/202612290001_checkout.sql`,
`supabase/migrations/202612290002_checkout_memo.sql`,
`supabase/migrations/202612290003_create_pending_order.sql`,
`supabase/migrations/202612290004_test_payment_guard.sql`,
`supabase/migrations/202612290005_disable_legacy_checkout.sql`,
`supabase/migrations/202612300002_toss_test_payment.sql`,
`supabase/migrations/202612300003_finalize_toss_payment.sql`을 순서대로 적용하세요.
이 마이그레이션은 테스트 DB 전용입니다. 운영 DB에는 적용하지 마세요.
`SUPABASE_URL` 및 `CHECKOUT_TEST_SUPABASE_URL`을 테스트 DB 주소로,
`CHECKOUT_PRODUCTION_SUPABASE_URL`을 다른 운영 DB 주소로 설정하세요. 별도 테스트
앱의 서버 환경변수 `CHECKOUT_TEST_SECRET_KEY`에 해당 테스트 프로젝트의 서버 전용
서비스 역할 키를, `TOSS_CLIENT_KEY`와 `TOSS_SECRET_KEY`에는 개발자센터의 테스트 키를 설정해야
결제 버튼이 활성화됩니다. 앱은 `test_`로 시작하는 토스 키만 허용합니다. 키는 RLS를 우회하거나
결제를 승인할 수 있으므로 소스 코드, 브라우저, 로그 또는 공개 저장소에 노출하면 안 됩니다.
운영 서버에 테스트 키를 설정하지 마세요. 설정이 누락되거나 세 주소의 구성이 올바르지 않으면
결제가 차단됩니다. 테스트 결제 화면에는 토스 결제 어드민의 `DEFAULT` 결제 UI와 `AGREEMENT`
약관 UI가 렌더링되어, 카카오페이 등 해당 결제 UI에 설정된 결제수단을 선택할 수 있습니다.
결제수단은 토스페이먼츠 계약과 결제 어드민 설정에 따라 달라집니다. 결제 승인 후 주문 처리에 실패하면 서버가 결제 취소를 요청합니다. 취소 결과도
확인되지 않으면 다시 결제하지 말고 관리자가 토스페이먼츠와 DB 상태를 확인해야 합니다. 테스트 주문도
테스트 DB의 재고와 장바구니를 변경합니다. 결제 승인 후 서버는 `finalize_toss_payment` RPC로
주문·상품 재고·장바구니 변경을 하나의 DB 트랜잭션으로 처리합니다. 기존 SQLite 주문은 사용자 소유자
정보가 없어 자동 이전하지 않습니다.

장바구니와 주문에는 로그인이 필요하고, 상품에는 재고가 있는 옵션이 있어야 합니다.
`POST /order/create`는 `name`, `phone`, `address`를 JSON 또는 폼으로 받으며
로그인과 CSRF 토큰을 요구합니다. 테스트 DB에서 사용자 JWT와 RLS로 장바구니와
배송 정보를 검증하고 금액이 0인 pending 주문과 현재 가격의 상품 내역을 한
트랜잭션으로 생성합니다. 이 API는 재고 차감·장바구니 삭제·결제를 하지 않습니다.
주문서 제출은 결제 대기 주문을 만든 뒤 토스페이먼츠 테스트 결제 UI를 표시합니다. 구매자가
결제수단을 선택하고 결제를 요청해야 승인 리다이렉트로 이동합니다. 서버는 본인 주문과 주문 금액을
다시 확인하고 토스페이먼츠 승인 API를 호출합니다. 기존 pending 테스트 주문은 주문 상태 화면의
결제 재진행 링크 또는 CSRF 토큰을 포함한 `POST /order/<order_id>/pay`로 이어서 진행할 수
있습니다. 서버는 본인 주문과
장바구니·상품·가격·재고를 다시 검증한 다음에만 서버 전용 키를 사용합니다.
결제 승인 후 `finalize_toss_payment`가 주문 소유자·주문 상품·결제 금액을 검증하고 재고 차감,
해당 장바구니 삭제, `paid` 상태 저장을 하나의 트랜잭션으로 실행합니다. 테스트 키를 사용하므로
실제 청구는 없습니다.
주문 상태 화면 `/order/complete/<order_id>`에서는 로그인한 본인의 주문만 조회하며,
상태 배지와 주문 당시의 상품 내역, 배송지 및 금액을 보여 줍니다. 처리 중인
pending 주문은 완료된 주문으로 표시하지 않습니다.
테스트 DB에 한해 마이페이지에서 `미결제 → 결제완료 → 상품 준비중 → 배송중 → 배송완료`
상태를 순서대로 진행하고, 환불 내역에서 요청된 환불을 완료 처리할 수 있습니다.
실제 결제·배송·환불은 수행하지 않습니다. 이 기능은 테스트 DB 주소가
운영 DB 주소와 다르고 `CHECKOUT_TEST_SECRET_KEY`가 설정된 경우에만 노출됩니다.

운영 DB에서 모의 결제 주문을 받으려면, 운영 DB의 기존 스키마와 권한을
확인한 뒤 `202612290006_unpaid_orders.sql`을 적용하고 운영 앱에서
`CHECKOUT_PRODUCTION_SUPABASE_URL`을 운영 DB 주소로,
`CHECKOUT_UNPAID_ENABLED`를 `true`로, `CHECKOUT_UNPAID_SECRET_KEY`를
해당 운영 프로젝트의 서버 전용 서비스 역할 키로 설정하세요. 앱의 `SUPABASE_URL`이
운영 DB 주소와 다르거나 필요한 설정이 없으면 주문은 차단됩니다. 키는 서버의 안전한
환경변수에만 저장하며 브라우저나 저장소에 노출하면 안 됩니다.
모의 결제 주문은 실제 재고와 장바구니를 변경하지만 실제 결제는 하지 않습니다.
성공한 신규 주문은 `paid` 상태로 저장하지만 `paid_at`은 설정하지 않습니다.
기존 `unpaid` 주문은 변경하지 않습니다. 주문 기능을 끄려면 `CHECKOUT_UNPAID_ENABLED`를
제거하거나 `false`로 설정하세요.
이 모의 결제 설정만으로는 쇼핑몰의 주문서 결제가 활성화되지 않습니다. 주문서에서는 토스 테스트
키와 격리된 테스트 DB가 모두 준비되어야 하며, 실제 승인 확인 없이 주문을 결제 완료로 처리하지 않습니다.

토스 승인과 DB 트랜잭션은 분산 트랜잭션이 아닙니다. DB 최종화가 실패하면 서버가 토스 결제를
취소하고, DB 또는 취소 응답이 불확실하면 주문을 다시 결제하지 말고 관리자가 토스와 DB 상태를
확인해야 합니다. `finalize_toss_payment` 내부에서는 재고 차감·장바구니 삭제·주문 완료가
원자적으로 커밋되거나 모두 롤백됩니다. 사용자당 pending 주문을 하나로 제한합니다.
`POST /cart/add`는 로그인 세션과 CSRF 토큰을 요구하며 `option_id`와 `quantity`를
JSON 또는 폼으로 받습니다. JSON 요청은 `X-CSRF-Token` 헤더를 사용합니다. 같은
옵션의 수량은 누적되며, 한 옵션은 장바구니에 최대 99개까지 담을 수 있습니다.
`PATCH /cart/<cart_id>`는 같은 인증·CSRF 방식으로 변경할 `quantity`를 JSON 또는
폼으로 받아 본인 장바구니의 수량을 바꾸고 새 `subtotal`을 반환합니다.
`DELETE /cart/<cart_id>`는 같은 인증·CSRF 방식으로 본인의 상품만 삭제합니다.
장바구니 화면의 수량 버튼은 PATCH를 사용하며, 품절·판매 중지 상품이 있으면
삭제할 때까지 주문할 수 없습니다. 주문 화면은 `/order/checkout`에서 열 수 있습니다.
장바구니는 재고를 예약하지 않으므로 주문할 때 재고를 다시 확인합니다.

마이페이지에서는 본인 프로필을 수정하고 본인의 주문, 상품 및 환불 신청 내역을 볼 수 있습니다.
결제 완료·상품 준비중·배송중·배송완료 주문에 환불 신청 버튼이 표시됩니다. 환불 신청은
상품 금액 전액을 기준으로 하며, 상품불량과 배송오류에만 배송비를 포함합니다. 신청 모달의
예상 금액은 표시 시점의 주문 정보를 기준으로 하며 최종 금액은 서버에서 다시 계산합니다.
신청 접수 후 서버 처리가 실패하면 마이페이지에서 저장된 신청을 다시 처리할 수 있습니다.
환불 내역에는 신청일, 주문번호, 금액, 환불 진행중·완료·반려 상태가 표시됩니다. 실제 결제
취소나 환불은 실행하지 않습니다.
환불 신청을 사용하려면 `supabase/migrations/202612290007_refund_requests.sql`과
`supabase/migrations/202612290008_refund_calculation.sql`,
`supabase/migrations/202612300001_refund_paid_orders.sql`을 순서대로 적용해야 합니다.
이메일 인증이 연결된 계정은 현재 비밀번호를 확인한 후 새 비밀번호로 변경할 수
있습니다. 소셜 인증만 연결된 계정에는 비밀번호 변경 양식이 표시되지 않습니다.

상품 상세의 색상 목록에는 `supabase/migrations/20261229044137_product_colors.sql`
뷰가 필요합니다. 앱을 배포하기 전에 해당 마이그레이션을 적용해야 합니다.
`GET /api/products/<product_id>/sizes?color=색상`은 옵션 ID, 사이즈, 재고,
추가 금액과 추가 금액을 포함한 단가(`unit_price`, 문자열)를 반환합니다.
