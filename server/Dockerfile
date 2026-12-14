# InterviewBuddy 后端 API — local-first 单机部署
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    CLI_ARTIFACTS_DIR=/app/dist/cli-artifacts

# 轻量运行环境仅需 curl（容器健康检查）；已移除 rapidocr/opencv 与 eSpeak NG 重系统库
# 国内网络: deb.debian.org 不稳定, 切换到阿里云镜像源(失败自动回落官方源)
RUN (sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true) \
    && (apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*) \
    || ((sed -i 's|mirrors.aliyun.com|deb.debian.org|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true) \
    && apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*)

WORKDIR /app

COPY server/requirements-cloud.txt server/requirements.txt ./
# pip 同理走清华镜像(失败回落官方源)
RUN (pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt \
    || pip install -r requirements.txt)

COPY packages/codekit ./packages/codekit
COPY packages/cli ./packages/cli
RUN (pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --no-deps ./packages/codekit \
    || pip install --no-deps ./packages/codekit)

COPY server/app ./app
RUN python -m app.domains.devices.cli_artifacts --repo-root /app --output-dir /app/dist/cli-artifacts \
    && chmod -R a-w /app/dist/cli-artifacts \
    && rm -rf ./packages/codekit ./packages/cli
COPY packs ./packs
COPY server/migrations ./migrations
COPY server/migrate.py ./migrate.py
COPY server/migrate_secrets.py ./migrate_secrets.py
COPY server/provision_recovery_control.py ./provision_recovery_control.py
COPY server/validate_recovery.py ./validate_recovery.py
COPY server/bootstrap.py ./bootstrap.py
COPY server/personal_credentials.py ./personal_credentials.py
COPY server/token_lifecycle.py ./token_lifecycle.py

EXPOSE 8000

# 启动顺序: create_all(新库建全/老库补缺表) → 幂等 SQL 迁移(老库补列) → 种子(幂等) → uvicorn
CMD ["sh", "-c", "python personal_credentials.py check && python bootstrap.py && python migrate.py && python -m app.entrypoints.seed && exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 30"]
