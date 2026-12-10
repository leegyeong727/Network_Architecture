# 스마트 캠퍼스 IoT — FastAPI 앱 이미지
# python:3.12-slim 은 amd64 · arm64(M1 이후 맥) 모두 지원한다. 시뮬레이터와 같은 베이스라 내려받기도 한 번이면 된다.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# root 가 아닌 사용자로 실행한다. /data 는 compose 의 named volume(appdata)이 붙는 자리 —
# 볼륨을 처음 만들 때 이미지의 소유자 정보가 복사되므로 미리 만들어 둔다.
RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown app:app /data
USER app

EXPOSE 8000
# 0.0.0.0 으로 bind 해야 컨테이너 밖(포트 공개)에서 접속할 수 있다. 접근 로그는 끈다(SSE 주소의 토큰 노출 방지 · 소음).
# --timeout-graceful-shutdown 3: SSE 연결이 열려 있으면 uvicorn 이 종료 신호(SIGTERM)를 받고도 연결이 닫히길 무한정 기다린다.
#   그러면 docker 가 10초 뒤 강제 종료(SIGKILL)해 마지막 DB 쓰기 · MQTT 정상 종료가 실행되지 않는다 → 3초 뒤 연결을 끊고 정리한다.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-graceful-shutdown", "3"]
