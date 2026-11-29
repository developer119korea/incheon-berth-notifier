# 인천항 선석배정 디스코드 알림봇

인천항 컨테이너 통합정보의 선석배정현황을 조회하여, **실행일의 다음날** 접안 대상 선박을 디스코드 웹훅으로 자동 알리는 Python 스크립트입니다.

<img width="808" height="1086" alt="image" src="https://github.com/user-attachments/assets/e892a72e-efb7-4c66-b460-83f4638ad502" />


## 주요 기능

- 인천항 선석배정현황 텍스트 목록 조회
- 터미널별 선박 정보 분류
  - 선광, 한진, E1, 국제, 인천
- 선사명, 선박명, 항차, 선석, 접안·출항 예정시각, 양적하 수량 표시
- 디스코드 메시지 길이 제한에 따른 자동 분할 전송
- 실행일 지정 및 실행일 다음날 선석배정 현황 드라이런 지원
- 상세 정보표를 보조 파싱 수단으로 사용

## 출력 예시

실행일이 `2026-11-29`이면 조회일은 다음날인 `2026-11-30`이며, 디스코드 메시지 헤더와 필터링 기준에도 조회일이 사용됩니다.

```text
**[인천항 선석배정현황 | 2026-11-30 (Mon)]** — 총 9척

**[국제 터미널]** (2척)
• **[3선석]** **위동항운** (NEW GOLDEN BRIDGE IX) · `NGBN-002 0002/0003`
   접안: `2026-11-28 23:59` | 출항: `(예정) 2026-11-29 17:00` | 양하 0 / 적하 0
```

## 요구사항

- Python 3.10 이상 권장
- macOS 또는 기타 POSIX 환경
- 디스코드 Incoming Webhook URL
- 인터넷 연결

사용 라이브러리:

- `requests`
- `beautifulsoup4`

## 설치

### 1. 저장소 이동 및 가상환경 생성

```bash
cd /Users/XXXX/projects/incheon-berth-notifier
python3 -m venv .venv
source .venv/bin/activate
```

### 2. 의존성 설치

```bash
pip install -r requirements.txt
```

## 디스코드 웹훅 설정

디스코드 서버의 채널 설정에서 다음 순서로 웹훅을 생성합니다.

1. 채널 설정을 엽니다.
2. **연동** 또는 **웹훅** 메뉴로 이동합니다.
3. 새 웹훅을 만들고 웹훅 URL을 복사합니다.

환경변수로 다음과 같이 설정합니다.

```bash
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/웹훅_ID/웹훅_토큰"
```

영구적으로 설정하려면 `.env.example`을 참고하여 프로젝트 루트에 `.env` 파일을 만들 수 있습니다.

```dotenv
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/웹훅_ID/웹훅_토큰
```

> 주의: 실제 웹훅 URL은 GitHub 등 공개 저장소에 커밋하지 마세요.

지원되는 환경변수 이름은 다음과 같습니다.

- `DISCORD_WEBHOOK_URL`
- `MESSENGER_WEBHOOK_URL`
- `WEBHOOK_URL`

우선순위는 위 목록의 순서입니다.

## 실행 방법

가상환경을 활성화한 후 실행합니다.

```bash
source .venv/bin/activate
python berth_notifier.py
```

이 명령은 실행 당시의 한국 표준시 날짜를 **실행일**로 사용하고, 해당 실행일의 다음날 선석배정 현황을 조회한 뒤 디스코드에 메시지를 발송합니다.

예를 들어 2026-11-29에 실행하면 조회일은 2026-11-30입니다.

### 특정 실행일 지정

실행일을 인자로 전달할 수 있습니다. 전달한 날짜의 다음날 선석배정 현황이 조회됩니다.

```bash
python berth_notifier.py 2026-11-29
```

날짜 형식은 반드시 `YYYY-MM-DD`입니다. 위 예시는 실행일이 `2026-11-29`이고 조회일이 `2026-11-30`인 경우입니다.

### 드라이런

웹훅으로 메시지를 발송하지 않고 터미널에서 미리 확인할 수 있습니다.

```bash
python berth_notifier.py --dry-run
```

특정 날짜와 함께 사용할 수도 있습니다.

```bash
python berth_notifier.py --dry-run 2026-11-29
```

### 로그 제한 실행

일반 정보 로그를 제외하려면 `--quiet` 옵션을 사용합니다.

```bash
python berth_notifier.py --dry-run --quiet 2026-11-29
```

전체 실행 옵션은 다음과 같이 조합할 수 있습니다.

```text
python berth_notifier.py [YYYY-MM-DD] [--dry-run] [--quiet]
```

## 조회 및 필터링 규칙

스크립트는 실행일의 다음날을 선석배정 조회일로 설정하고, 인천항 선석배정 텍스트 목록을 조회합니다. 예를 들어 실행일이 `2026-11-29`이면 조회일은 `2026-11-30`입니다.

다음날 조회일 하루 동안 접안 중이거나 접안 예정인 선박을 다음 조건으로 포함합니다.

- 접안 시각이 조회일 시작 시각보다 이전이거나 조회일 당일인 선박
- 출항 시각이 조회일 시작 시각 이후이거나 출항 시각을 알 수 없는 선박

수식으로 표현하면 다음과 같습니다.

```text
조회일 00:00 ≤ 접안 시각 < 조회일 다음날 00:00
출항 시각 > 조회일 00:00 또는 출항 시각 없음
```

터미널 순서는 다음과 같습니다.

```text
선광 → 한진 → E1 → 국제 → 인천
```

선사명은 `tds[9]` 또는 목록 표의 항차를 키로 상세 정보표와 매칭하여 가져오며, 값을 확인할 수 없으면 `선사미상`으로 표시합니다.

## macOS 정기 실행 예시

매일 오전 8시에 드라이런 없이 실행하려면 `crontab`을 사용할 수 있습니다.

```bash
crontab -e
```

다음 설정을 추가합니다.

```cron
0 8 * * * cd /Users/cho/projects/incheon-berth-notifier && ./.venv/bin/python berth_notifier.py >> /tmp/incheon-berth-notifier.log 2>&1
```

디스코드 웹훅 URL은 셸 프로세스에도 환경변수로 전달되어야 합니다. macOS 서비스 실행 환경에 따라 웹훅 URL을 셸 설정 또는 crontab에 명시해야 합니다.

## 문제 해결

### 웹훅 환경변수가 없다는 오류

다음 명령으로 환경변수가 설정됐는지 확인합니다.

```bash
printf '%s\n' "$DISCORD_WEBHOOK_URL"
```

URL이 출력되지 않으면 새 터미널에서 다시 설정하거나 `.env` 로딩 방식을 추가해야 합니다.

### 선박이 조회되지 않음

다음 드라이런으로 실행일 및 실행일 다음날 조회일과 파싱 결과를 확인합니다.

```bash
python berth_notifier.py --dry-run --quiet 2026-11-29
```

현재 시간을 실행일로 사용하고 다음날 선석배정 현황을 조회하려면 날짜 인자를 생략합니다.

```bash
python berth_notifier.py --dry-run
```

### 인천항 웹페이지 구조 변경

외부 웹사이트의 테이블 구조가 변경되면 다음 상수를 확인해야 합니다.

- `URL`: 선석배정 텍스트 목록 URL
- `tds[9]`: 선사명 위치
- `tds[3]`: 항차 위치
- `tds[5]`: 선박명 및 Bitt 위치

## 프로젝트 구조

```text
.
├── berth_notifier.py  # 페이지 조회, 파싱, 필터링, 디스코드 전송
├── requirements.txt   # Python 의존성
├── .env.example       # 환경변수 예시
└── README.md          # 프로젝트 사용 문서
```

## 주의사항

- 디스코드 웹훅 URL은 비밀 값입니다.
- 인천항 웹페이지의 구조나 항목명은 변경될 수 있습니다.
- 실행 전 항상 `--dry-run`으로 조회 결과를 확인하는 것을 권장합니다.
