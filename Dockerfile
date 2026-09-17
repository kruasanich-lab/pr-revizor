# syntax=docker/dockerfile:1

FROM python:3.12-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates curl git \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install --yes --no-install-recommends gh \
    && apt-get purge --yes curl \
    && apt-get autoremove --yes \
    && rm -rf /var/lib/apt/lists/*

# The reviewed repository is bind-mounted and owned by the host user.
RUN git config --system --add safe.directory '*' \
    && useradd --create-home --uid 1000 reviewer

WORKDIR /opt/pr-reviewer

# Dependencies are installed before the sources are copied, so code changes do not reinstall them.
COPY pyproject.toml README.md ./
RUN mkdir -p src/ru && pip install . && pip uninstall --yes ru-kruasanich-pr-reviewer

FROM base AS test

RUN pip install "pytest>=8" "ruff>=0.13" "mypy>=1.18" "types-PyYAML>=6"
COPY src ./src
COPY tests ./tests
COPY bin ./bin
RUN pip install --no-deps .
USER reviewer
# Quality gates: lint, formatting, strict typing, then tests.
CMD ["sh", "-c", "ruff check --no-cache . && ruff format --no-cache --check . && mypy --cache-dir=/tmp/mypy src && pytest -p no:cacheprovider"]

FROM base AS runtime

COPY src ./src
RUN pip install --no-deps . \
    && install --directory --owner reviewer --group reviewer /cache
USER reviewer
ENV PR_REVIEWER_HOME=/data \
    CACHE_DIR=/cache
WORKDIR /workspace
ENTRYPOINT ["pr-reviewer"]

# JDKs for --run-checks, in their own stage so that code changes do not download them again.
FROM debian:bookworm-slim AS jdks

ARG JDK_VERSIONS="17 21 25"

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates curl \
    && case "$(dpkg --print-architecture)" in amd64) jdk_arch=x64 ;; arm64) jdk_arch=aarch64 ;; *) exit 1 ;; esac \
    && for version in $JDK_VERSIONS; do \
        mkdir -p "/usr/lib/jvm/temurin-$version" \
        && curl -fsSL "https://api.adoptium.net/v3/binary/latest/$version/ga/linux/$jdk_arch/jdk/hotspot/normal/eclipse" \
            | tar -xz -C "/usr/lib/jvm/temurin-$version" --strip-components=1; \
    done

# Runtime with JDKs. Gradle finds toolchains in /usr/lib/jvm; the Gradle daemon runs on GRADLE_JAVA_VERSION,
# which every Gradle version from 8.5 to 9.x supports.
FROM runtime AS checks

ARG GRADLE_JAVA_VERSION=21

COPY --from=jdks /usr/lib/jvm /usr/lib/jvm
USER root
RUN install --directory --owner reviewer --group reviewer /gradle
USER reviewer
ENV JAVA_HOME=/usr/lib/jvm/temurin-${GRADLE_JAVA_VERSION} \
    GRADLE_USER_HOME=/gradle
