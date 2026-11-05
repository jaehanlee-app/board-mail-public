# board-mail 서버 — 시놀로지 NAS(Container Manager) 등 도커 호스트용 대안.
# 저장소 루트에서:  docker build -f deploy/nas/Dockerfile -t board-mail:local .
# 표준 라이브러리만 쓰므로 pip 설치가 없다.
# Docker Hub 가 막히면: --build-arg BASE=public.ecr.aws/docker/library/python:3.12-slim
ARG BASE=python:3.12-slim
FROM ${BASE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    TZ=Asia/Seoul \
    BOARD_MAIL_DB=/data/board-mail.sqlite3 \
    BOARD_MAIL_PORT=8787

WORKDIR /app
COPY server/ /app/server/
COPY tools/ /app/tools/
COPY deploy/nas/entrypoint.sh /app/entrypoint.sh
# web/ 은 있으면 같이(폰 웹). 없어도 빌드되게 늘 있는 파일 하나를 같이 넣었다가 지운다.
COPY deploy/nas/Dockerfile web* /app/web/
RUN rm -f /app/web/Dockerfile && mkdir -p /data && chmod +x /app/entrypoint.sh

VOLUME ["/data"]
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:%s/v0/health'%os.environ.get('BOARD_MAIL_PORT','8787'),timeout=4)" || exit 1
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["server"]
