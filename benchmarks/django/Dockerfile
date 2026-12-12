# Only the tools and packages the tests need: the code under test arrives on stdin.
# Everything is pinned: the base image by digest, packages by date.
# Left out of Django's own list: what needs a browser, a server or a compiler. Those tests skip themselves.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore PYTHONPATH=/work
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends gettext && rm -rf /var/lib/apt/lists/*
RUN pip install -q "uv<1" && uv pip install -q --system --no-cache --exclude-newer 2026-12-12 \
    "aiosmtpd>=1.4.5" "asgiref>=3.13" "argon2-cffi>=23.1.0" "bcrypt>=4.1.1" "docutils>=0.22" "geoip2>=4.8.0" "jinja2>=2.11.0" \
    "numpy>=1.26.0" "Pillow>=10.1.0" "pymemcache>=3.4.0" "PyYAML>=6.0.2" "redis>=5.1.0" "sqlparse>=0.5.0" "tblib>=3.0.0" tzdata
RUN useradd --create-home bench && install -d -o bench /work
USER bench
WORKDIR /work
