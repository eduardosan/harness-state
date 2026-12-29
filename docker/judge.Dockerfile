FROM python:3.13-slim

ARG HARNESS_STATE_SPEC=.

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /opt/harness-state
COPY . /opt/harness-state

RUN uv pip install --system --no-cache "${HARNESS_STATE_SPEC}"

WORKDIR /workspace

ENTRYPOINT ["python", "-m", "harness_state.judge"]
