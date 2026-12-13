# The tools and packages the tests need, and a Postgres that runs inside the container: the code
# under test arrives on stdin, and there is no network.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ENV PYTHONDONTWRITEBYTECODE=1 UV_PROJECT_ENVIRONMENT=/usr/local UV_LINK_MODE=copy UV_NO_CACHE=1 PIP_ROOT_USER_ACTION=ignore
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    build-essential postgresql gettext git libmagic1 libcurl4 libxslt1.1 libgdk-pixbuf-2.0-0 liblcms2-2 libopenjp2-7 libtiff6 libwebp7 libpq5 \
    && rm -rf /var/lib/apt/lists/* && pip install -q --no-cache-dir "uv==0.13.5"
COPY pyproject.toml uv.lock /deps/
RUN cd /deps && uv sync --locked --no-install-project --group dev -q
# Saleor moved from orjson to meteorjson in December 2026: tasks from before that still import orjson.
RUN uv pip install --system -q 'orjson==3.11.9'
RUN useradd --create-home bench && install -d -o bench /work
ENV PATH=/usr/lib/postgresql/15/bin:$PATH DATABASE_URL=postgres://bench@127.0.0.1:5432/saleor SECRET_KEY=x
# Starts Postgres, then runs the command. Nothing here is worth keeping, so it never waits for the disk.
RUN printf '%s\n' '#!/bin/sh' \
    'pg_ctl -D "$HOME/pg" -w -l "$HOME/pg.log" -o "-k /tmp -c fsync=off -c synchronous_commit=off -c full_page_writes=off" start >/dev/null || { cat "$HOME/pg.log"; exit 126; }' \
    'exec "$@"' > /usr/local/bin/with-postgres && chmod +x /usr/local/bin/with-postgres
USER bench
RUN initdb -D "$HOME/pg" -A trust -U bench -E UTF8 --locale=C.UTF-8 >/dev/null
# Running every migration takes minutes, so the test database is made here once, from the pinned
# commit, and reused. A task whose tests need an older schema doesn't pass `bench verify`.
COPY --chown=bench . /home/bench/seed
RUN cd /home/bench/seed && with-postgres sh -c 'createdb -h 127.0.0.1 saleor && python -m pytest -n 0 --create-db --reuse-db -q -p no:cacheprovider saleor/core/tests/test_anonymize.py; code=$?; pg_ctl -D "$HOME/pg" -w stop >/dev/null; exit $code' \
    && rm -rf /home/bench/seed
WORKDIR /work
