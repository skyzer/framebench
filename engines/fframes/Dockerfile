# SPDX-License-Identifier: MIT
# Builds pinned Rust + fframes binary at image build time (NO specs/ copied at build; specs mounted :ro at run time).
FROM rust:1.85-bookworm@sha256:e51d0265072d2d9d5d320f6a44dde6b9ef13653b035098febd68cce8fa7c0bc4

RUN apt-get update && apt-get install -y --no-install-recommends \
    pkg-config nasm yasm clang libclang-dev ninja-build \
    ffmpeg libavcodec-dev libavformat-dev libavutil-dev libswscale-dev libswresample-dev \
    libx264-dev libopus-dev ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /adapter
COPY Cargo.toml Cargo.lock /adapter/
COPY src /adapter/src
RUN cargo build --release --locked
ENTRYPOINT ["/adapter/target/release/framebench-fframes-t1a"]
