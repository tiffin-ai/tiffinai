# Only the tools and packages the tests need: the code under test arrives on stdin.
# Everything is pinned: the base image by digest, packages by the project's own uv.lock.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore PYTHONPATH=/work
COPY pyproject.toml uv.lock /lock/
RUN pip install -q "uv==0.11.*" && cd /lock \
    && uv export -q --frozen --no-default-groups --group tests --all-extras --no-emit-project --no-hashes --python 3.13 -o /lock/requirements.txt \
    && uv pip install -q --system --no-cache -r /lock/requirements.txt && rm -r /lock
RUN useradd --create-home bench && install -d -o bench /work
USER bench
WORKDIR /work
