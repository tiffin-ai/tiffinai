# Only the tools and packages the tests need: the code under test arrives on stdin.
# Everything is pinned: the base image by digest, packages by date.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore PYTHONPATH=/work/src
RUN pip install -q "uv<1" && uv pip install -q --system --no-cache --exclude-newer 2026-12-12 \
    "blinker>=1.9.0" "click>=8.1.3" "itsdangerous>=2.2.0" "jinja2>=3.1.2" "markupsafe>=2.1.1" "werkzeug>=3.1.0" \
    "asgiref>=3.2" "pytest==9.*" python-dotenv
RUN useradd --create-home bench && install -d -o bench /work
USER bench
WORKDIR /work
