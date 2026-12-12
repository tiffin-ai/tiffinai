# Only the tools and packages the tests need: the code under test arrives on stdin.
# Everything is pinned: the base image by digest, packages by date.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
RUN pip install -q "uv<1" && uv pip install -q --system --no-cache --exclude-newer 2026-12-03 \
    "django>=6.0,<6.1" "pytest==9.*" "pytest-django>=4.5.2,<5" "pytest-cov==7.*" "dj-database-url>=3.1.0" "importlib-metadata<10" \
    django-filter "django-guardian>=2.4.0,<3.6" "inflection==0.5.1" legacy-cgi "markdown>=3.3.7" "psycopg[binary]>=3.1.8" \
    "pygments==2.21.*" "pyyaml>=5.3.1,<6.1" requests uritemplate
RUN useradd --create-home bench && install -d -o bench /work
USER bench
WORKDIR /work
