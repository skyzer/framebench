# SPDX-License-Identifier: Apache-2.0
# Image contains ONLY generic Playwright + Chromium + FFmpeg toolchain (NO specs/ copied at image build).
FROM mcr.microsoft.com/playwright:v1.58.0-noble@sha256:35c7d48b4ccaf3aca5018f5f1bf7f50c7da7d61d176c530741f4f2e9ca336c34

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /adapter
COPY package.json package-lock.json /adapter/
RUN PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --omit=dev
COPY render.mjs /adapter/render.mjs
ENTRYPOINT ["node", "/adapter/render.mjs"]
