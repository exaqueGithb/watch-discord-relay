# watch-discord-relay

갤럭시 워치 크롬처럼 화면이 작고 브라우저 로그인이 번거로운 기기에서 디스코드 채널을 보고,
바로 답장까지 보낼 수 있게 만든 초경량 중계 서버입니다.

하나의 프로세스가 두 가지를 같이 합니다.

- **디스코드 봇**: 지정한 서버의 텍스트 채널을 읽고, 웹에서 보낸 내용을 대신 전송합니다.
- **웹 서버**: 4자리 PIN으로 잠긴 워치용 한 페이지를 제공합니다.

```
워치 크롬  ⇄  watch-discord-relay (봇 + 웹)  ⇄  디스코드 채널
```

## 기능

- 4자리 PIN 로그인 (성공 시 30일 유지, 재입력 없음)
- 봇이 들어가 있는 서버의 읽기 가능한 텍스트 채널 목록에서 선택
- 최근 메시지 30개 표시, 3초마다 새 메시지만 받아오기
- 위로 스크롤하면 이전 메시지 더 불러오기
- 입력창에서 바로 채널에 전송
- `/health` 상태 확인 (호스팅 잠들기 방지용)
- 다크 테마, 큰 글씨, 둥근 워치 화면에서도 잘리지 않는 레이아웃

## 준비물

1. 디스코드 봇 토큰
2. 봇이 초대된 서버(채널 보기 · 메시지 보내기 · 메시지 기록 읽기 권한)
3. 24시간 돌릴 곳 (Render, Koyeb 같은 무료 웹 호스팅)

### 봇 만들기

1. <https://discord.com/developers/applications> → **New Application**
2. **Bot** 탭 → **Message Content Intent** 켜기 (메시지 내용을 읽으려면 필수)
3. **Reset Token** → 토큰 복사 (한 번만 보이므로 안전한 곳에 보관)
4. **OAuth2 → URL Generator** 에서 `bot` 스코프를 고르고 아래 권한을 체크한 뒤 생성된 주소로 봇을 초대
   - View Channels, Send Messages, Read Message History
   - 권한 숫자: `68608`

   바로 쓸 수 있는 초대 주소 형식:

   ```
   https://discord.com/api/oauth2/authorize?client_id=CLIENT_ID&permissions=68608&scope=bot
   ```

   `CLIENT_ID` 는 **General Information** 의 Application ID 입니다.

## 환경변수

| 이름 | 필수 | 설명 |
| --- | --- | --- |
| `DISCORD_BOT_TOKEN` | O | 봇 토큰. 코드나 저장소에 절대 넣지 마세요. |
| `WATCH_PIN` | O | 웹 로그인용 4자리 PIN. 비워 두면 실행할 때 로그에 임시 PIN이 찍힙니다. |
| `DEFAULT_CHANNEL_ID` | X | 처음 열릴 채널 ID. 채널 우클릭 → ID 복사(개발자 모드 필요). |
| `PORT` | X | 웹 서버 포트. Render/Koyeb는 자동으로 넣어 줍니다. |
| `PING_URL` | X | 자기 공개 주소. 넣으면 10분마다 스스로 `/health`를 호출합니다. |

## 로컬에서 실행

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export DISCORD_BOT_TOKEN="봇 토큰"
export WATCH_PIN="1234"
export DEFAULT_CHANNEL_ID="채널 ID"

python app.py
```

브라우저에서 <http://localhost:8080> 을 열고 PIN을 입력합니다.
같은 와이파이의 워치에서는 `http://PC-IP:8080` 으로 접속할 수 있습니다.

## 배포 (Render 무료 플랜)

1. 이 저장소를 GitHub에 올린 상태에서 <https://render.com> → **New → Web Service** → 저장소 선택
2. 설정
   - Runtime: **Python**
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python app.py`
   - Instance Type: **Free**
   - Health Check Path: `/health`
3. **Environment** 에 `DISCORD_BOT_TOKEN`, `WATCH_PIN`, (선택) `DEFAULT_CHANNEL_ID` 입력
4. 배포가 끝나면 `https://<서비스이름>.onrender.com` 주소가 나옵니다. 워치 크롬에서 열고 PIN 입력.

`render.yaml` 이 저장소에 있으므로 **New → Blueprint** 로도 같은 설정을 한 번에 만들 수 있습니다.

### Koyeb 대안

`Dockerfile` 이 포함되어 있어 Koyeb에서 **Dockerfile** 빌드를 고르고 같은 환경변수만 넣으면 됩니다.
무료 인스턴스는 슬립되므로 아래 UptimeRobot 설정을 같이 해 두세요.

## 24시간 유지 (UptimeRobot)

Render 무료 웹 서비스는 15분 동안 요청이 없으면 잠들고, 다음 접속에 30초쯤 걸립니다.

1. <https://uptimerobot.com> 가입 → **Add New Monitor**
2. Monitor Type: **HTTP(s)**
3. URL: `https://<서비스이름>.onrender.com/health`
4. Interval: **5 minutes**

`PING_URL` 환경변수에 같은 주소를 넣어 두면 UptimeRobot 없이도 스스로 깨어 있습니다.
(UptimeRobot 쪽이 더 확실합니다.)

## 워치에서 쓰기

1. 워치 크롬에서 배포 주소 접속
2. PIN 입력 → 채널 선택
3. 메시지 확인, 입력창에 쓰고 `↑` 로 전송

홈 화면에 추가해 두면 다음부터는 바로 열립니다.

## API

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| `GET` | `/` | 워치용 페이지 |
| `GET` | `/health` | 상태 확인 |
| `POST` | `/api/login` | `{"pin":"1234"}` → 세션 토큰 |
| `POST` | `/api/logout` | 세션 종료 |
| `GET` | `/api/state` | 봇 상태와 채널 목록 |
| `GET` | `/api/messages?channel=ID&after=ID` | 메시지 조회 (`before`로 이전 메시지) |
| `POST` | `/api/send` | `{"channel":"ID","content":"내용"}` |

세션 토큰은 `wr_session` 쿠키 또는 `X-Watch-Token` 헤더로 보냅니다.

## 주의사항

- **봇 토큰은 절대 저장소에 올리지 마세요.** 호스팅의 환경변수로만 넣습니다. 토큰이 노출되면 Developer Portal에서 바로 Reset 하세요.
- PIN을 아는 사람은 그 채널에 글을 쓸 수 있습니다. PIN은 주기적으로 바꾸는 편이 좋습니다.
- 세션은 메모리에 저장되므로 서버가 재시작되면 다시 로그인해야 합니다.
- 봇은 서버 채널만 중계합니다. 개인 DM은 읽을 수 없습니다.
- 디스코드 API 제한 때문에 3초 간격 폴링을 사용합니다. 여러 명이 동시에 열어도 부담이 적습니다.
