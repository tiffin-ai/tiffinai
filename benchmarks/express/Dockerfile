# Only the tools and packages the tests need: the code under test arrives on stdin.
# Everything is pinned: the base image by digest, packages by date. No package's install script runs.
FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202
# Node looks for packages in the folders above /work too, so they live in /node_modules.
COPY package.json /package.json
RUN cd / && npm install --before=2026-12-29 --ignore-scripts --no-audit --no-fund --no-package-lock --loglevel=error \
    && rm /package.json && useradd --create-home bench && install -d -o bench /work
USER bench
WORKDIR /work
