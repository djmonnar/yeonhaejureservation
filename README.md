# 연해주 예약 시스템 (아카이브)

> **2026-07-08부로 운영 종료.** 네이버 순위 트래커(naver repo)에서 분리해 보관용으로 남긴 코드입니다.
> 마지막 운영 데이터는 이 폴더의 `reservations-final-backup-20260708.json`(예약 1,015건),
> `naver_history-final-backup-20260708.json`(1,172건), `kakao_history-final-backup-20260708.json`(103건),
> 그리고 `reservations.db`에 있습니다 (전부 git 미포함, 로컬 보관).
> 다시 운영하려면 아래 배포 절차대로 올리면 됩니다.

네이버 순위 트래커에서 분리한 독립 예약 관리 서비스.

## 기능

- **예약 페이지** (`/reservation`, `/`) — 예약 추가·수정·확인 웹 페이지
- **사용 설명서** (`/manual`)
- **예약 REST API** (`/api/reservations` CRUD + bulk)
- **카카오 챗봇 스킬** (`/api/kakao/*`) — 카톡 메시지로 예약 등록/취소/조회
- **네이버 예약 Gmail 동기화** — 10분마다 네이버 예약 확정/취소/변경 메일을 읽어 DB 반영
- **백업** (`/api/backup`) — 예약 전체 JSON 다운로드

## 실행 (로컬)

```bash
pip install -r requirements.txt
# .env.example 참고해서 환경변수 설정 (RES_DB=reservations.db 로컬 권장)
python main.py
```

## Render 배포

1. 이 repo를 Render에 새 Web Service(Docker)로 연결 — `render.yaml` 참고
2. 환경변수 설정: `BASE_URL`(배포된 실제 주소), `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`
3. Disk 1GB를 `/app/data`에 마운트 (예약 DB 저장용)

## 기존 서버에서 데이터 이전

기존 통합 서버(naver-0zwy.onrender.com)에서 예약 데이터 가져오기:

```bash
# 1. 기존 서버에서 전체 예약 내려받기
curl https://naver-0zwy.onrender.com/api/reservations -o backup.json

# 2. 새 서버에 업로드
curl -X POST https://<새서비스주소>/api/reservations/bulk \
  -H "Content-Type: application/json" -d @backup.json
```

## 이전 후 바꿔야 할 것

- **카카오 i 오픈빌더** 스킬 서버 URL: `https://naver-0zwy.onrender.com/api/kakao/*` → 새 주소로 변경
- 즐겨찾기/공유된 예약 페이지 주소: `/reservation` 경로는 동일, 도메인만 변경
- 기존 트래커 서버의 Gmail 환경변수(`GMAIL_*`)는 새 서비스로 옮긴 뒤 기존 쪽에서 제거
