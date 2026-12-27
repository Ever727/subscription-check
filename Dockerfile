FROM node:24-bookworm-slim AS assets
WORKDIR /build
COPY package.json pnpm-lock.yaml ./
RUN npm install -g pnpm@10.28.0 && \
    pnpm install --prod --frozen-lockfile --ignore-scripts --no-optional && \
    cp -RL node_modules/pdfjs-dist /pdfjs-dist && \
    test -s /pdfjs-dist/legacy/build/pdf.worker.mjs

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TRIAL_CONTAINER=1 \
    PUBLIC_USAGE_DB=/data/trial/usage.sqlite3
COPY requirements-public.txt ./
RUN pip install --no-cache-dir --only-binary=:all: -r requirements-public.txt
COPY --from=assets /pdfjs-dist /app/node_modules/pdfjs-dist
COPY app.py analysis_jobs.py conversations.py materials.py model_api.py model_manager.py model_profiles.py previews.py trial_server.py web_scope.py web_tools.py ./
COPY agent/*.py ./agent/
COPY agent/v3/*.py ./agent/v3/
COPY providers/*.py ./providers/
COPY storage/*.py ./storage/
COPY skills/v3 ./skills/v3
COPY web/*.js web/*.css web/*.svg web/index.html web/examples.json ./web/
COPY public_trial/*.py ./public_trial/
# A fresh Railway volume is mounted at runtime. Set up just its private
# subdirectory and drop privileges before importing application code.
CMD ["python", "-I", "/app/public_trial/container.py"]
