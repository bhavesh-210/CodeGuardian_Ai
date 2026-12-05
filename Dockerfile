# CodeGuardian web app as a hosted service (Render, see render.yaml; or any Docker host).
#   docker build -t codeguardian . && docker run -p 7860:7860 -e GEMINI_API_KEY=... -e CG_ACCESS_CODE=... codeguardian
# Secrets (GEMINI_API_KEY, CG_ACCESS_CODE) come from the host's settings, never from this file.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PYTHONUNBUFFERED=1 PYTHONPATH=/home/user/app \
    CG_HOSTED=1 CG_MAX_RUNS=2 CG_WORKSPACE=/tmp/codeguardian_runs \
    GEMINI_MODEL=gemini-3.5-flash,gemini-3.5-flash-lite,gemini-3.8-flash
WORKDIR /home/user/app

COPY --chown=user requirements.txt ./
RUN pip install --no-cache-dir --user -r requirements.txt \
    && git config --global user.name "CodeGuardian" \
    && git config --global user.email "codeguardian@localhost" \
    && git config --global init.defaultBranch main
# run from this folder, so the app finds the sample projects next to its code
COPY --chown=user codeguardian ./codeguardian
COPY --chown=user examples ./examples

EXPOSE 7860
# hosts like Render pass the port in $PORT
CMD ["sh", "-c", "exec python -m codeguardian.web --host 0.0.0.0 --port ${PORT:-7860} --no-browser"]
