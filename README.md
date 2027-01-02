# AI API 검증 도구

등록해 둔 API 키를 다시 입력하지 않고, OpenAI / OpenRouter / Anthropic / Gemini / OpenAI 호환(커스텀 base_url)
제공자를 같은 UI에서 **키 검증 · 실제 호출 · 비용/속도 측정 · 이력 확인** 하는 도구입니다.

## 구성

```
main.py                 FastAPI 앱 + 엔드포인트
database.py             SQLite 엔진 / 세션
models.py               ApiKey, CallLog
crypto.py               Fernet 양방향 암호화 + 마스킹
pricing.py              제공자·모델 단가 + 비용 계산
providers/              BaseProvider + OpenAI / Anthropic / Gemini / 커스텀
static/index.html       UI (키 관리 · 테스트 · 이력)
verifier.db             실행 시 자동 생성 (SQLite)
```

## 실행 (로컬 프로그램)

Windows에서 `run_app.cmd` 를 실행하거나 바탕화면의 `AI API 검증 도구` 바로가기를 누르면
가상환경 확인 후 서버를 켜고 브라우저로 http://127.0.0.1:8010 을 엽니다.

직접 실행하려면:

```bash
py -3.14 -m venv .venv
./.venv/Scripts/python -m pip install -r requirements.txt
./.venv/Scripts/python -m uvicorn main:app --host 127.0.0.1 --port 8010
```

데이터는 같은 폴더의 `verifier.db`(SQLite)에 저장됩니다.

## RouterPlus

RouterPlus 게이트웨이(`https://api.routerplus.com/v1`)를 제공자 `routerplus` 로 사용할 수 있습니다.
API 키는 UI의 키 관리 화면에서 등록합니다.
테스트 호출 전에 https://app.routerplus.com/console/billing 에서 최소 $25 를 직접 충전하세요
(RouterPlus 가 첫 $100 까지 같은 금액을 지원합니다). 429 `insufficient_quota` 는 재시도하지 않고
충전 안내를 반환합니다.

## SECRET_KEY

키는 Fernet 으로 암호화되어 `verifier.db` 에 저장됩니다. 마스터 키는 `SECRET_KEY`
환경변수에서 HKDF 로 유도합니다.

```bash
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
```

`SECRET_KEY` 가 없으면 로컬 `.secret_key` 파일을 1회 자동 생성해 사용합니다(개발용).
**SECRET_KEY 를 잃으면 저장된 키를 복호화할 수 없습니다.** 운영 환경에서는 시크릿 매니저에 보관하세요.

## API 요약

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | `/meta` | 제공자 라벨·모델 카탈로그·기본 base_url |
| GET | `/settings` | UI 설정 조회 (활성 탭·테스트 입력값·키 등록 폼) |
| PUT | `/settings` | UI 설정 저장 (API 키 원문은 저장하지 않음) |
| GET | `/openrouter/free-models` | OpenRouter 무료 모델 실시간 목록(10분 캐시, 종류 태그·코딩 여부 포함) |
| GET | `/openrouter/coding-models` | OpenRouter 무료 모델 중 코딩 모델만 추린 목록 |
| GET | `/openrouter/free-limit?key_id=N` | 선택한 OpenRouter 키의 오늘 무료 모델 사용/한도/남은 횟수 |
| GET | `/model-limit?key_id=N&model=...` | 모델별 최대 출력 토큰(OpenRouter/Gemini 실시간, 그 외 정적 표) |
| GET | `/openrouter/admin/status` | OpenRouter 관리자 키 연결 상태 |
| PUT | `/openrouter/admin/key` | OpenRouter 관리자(Management) 키 검증 후 암호화 저장 |
| DELETE | `/openrouter/admin/key` | 저장된 관리자 키 삭제 |
| GET | `/openrouter/admin/credits` | OpenRouter 계정 크레딧 조회 |
| GET | `/openrouter/admin/keys` | OpenRouter 계정 API 키 목록 |
| POST | `/openrouter/admin/keys` | OpenRouter API 키 생성 후 앱 키로 저장 |
| DELETE | `/openrouter/admin/keys/{hash}` | OpenRouter 계정 API 키 삭제 |
| GET | `/keys` | 등록 키 목록(마스킹) |
| POST | `/keys` | 키 등록 (label, provider, api_key, base_url, model, is_default) |
| PATCH | `/keys/{id}` | 라벨·base_url·기본 모델·기본키 수정 |
| DELETE | `/keys/{id}` | 키 삭제 |
| POST | `/keys/{id}/verify` | 키 유효성 검증 |
| POST | `/test` | 호출 테스트(토큰·비용·지연·이력 저장) |
| POST | `/test/stream` | SSE 스트리밍 호출 |
| GET | `/history?limit=50` | 호출 이력 |

스트리밍 호출은 제공자 응답에 토큰 사용량이 없어 이력에 토큰/비용이 0으로 기록됩니다.
