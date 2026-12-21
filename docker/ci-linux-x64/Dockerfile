FROM ubuntu:24.04

ARG LLVM_HOST_TOOLS_URL="https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.6/LLVM-23.1.6-Linux-X64.tar.zst"
ARG LLVM_HOST_TOOLS_SHA256="59e14234f145927f982b50627e8bafaf2fca50151b7d973d6a0b40796ddcfe9a"
ARG KOVA_SDK_VERSION="llvm-23.1.6-sdk-v2"
ARG KOVA_SDK_URL="https://github.com/kova-pl/kova-toolchain/releases/download/llvm-23.1.6-sdk-v2/kova-toolchain-llvm-23.1.6-sdk-v2-linux-x86_64.tar.zst"
ARG KOVA_SDK_SHA256=""
ARG SCCACHE_VERSION="0.16.0"
ARG ORAS_VERSION="1.2.2"

LABEL org.opencontainers.image.source="https://github.com/kova-pl/kova-toolchain"
LABEL org.opencontainers.image.description="Pre-baked Ubuntu 24.04 CI image for Kova with Clang, Ninja, sccache, oras, and static Linux x86_64 SDK"
LABEL org.opencontainers.image.licenses="Apache-2.0 OR MIT"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        cmake \
        ninja-build \
        g++ \
        ccache \
        zstd \
        libsqlite3-dev \
        python3 \
        python3-venv \
        git \
        curl \
        ca-certificates \
        pkg-config \
        xz-utils \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    archive="/tmp/sccache.tar.gz"; \
    url="https://github.com/mozilla/sccache/releases/download/v${SCCACHE_VERSION}/sccache-v${SCCACHE_VERSION}-x86_64-unknown-linux-musl.tar.gz"; \
    curl --fail --silent --show-error --location --retry 3 "$url" --output "$archive"; \
    tar --extract --gzip --file "$archive" --strip-components=1 -C /usr/local/bin "sccache-v${SCCACHE_VERSION}-x86_64-unknown-linux-musl/sccache"; \
    rm -f "$archive"; \
    sccache --version

RUN set -eux; \
    archive="/tmp/oras.tar.gz"; \
    checksums="/tmp/oras-checksums.txt"; \
    base="https://github.com/oras-project/oras/releases/download/v${ORAS_VERSION}"; \
    curl --fail --silent --show-error --location --retry 3 "$base/oras_${ORAS_VERSION}_linux_amd64.tar.gz" --output "$archive"; \
    curl --fail --silent --show-error --location --retry 3 "$base/oras_${ORAS_VERSION}_checksums.txt" --output "$checksums"; \
    checksum="$(awk -v name="oras_${ORAS_VERSION}_linux_amd64.tar.gz" '$2 == name { print $1 }' "$checksums")"; \
    test -n "$checksum"; \
    echo "$checksum  $archive" | sha256sum -c -; \
    tar --extract --gzip --file "$archive" -C /usr/local/bin oras; \
    rm -f "$archive" "$checksums"; \
    oras version

RUN set -eux; \
    host_archive="/tmp/llvm-host-tools.tar.zst"; \
    curl --fail --silent --show-error --location --retry 3 "$LLVM_HOST_TOOLS_URL" --output "$host_archive"; \
    echo "$LLVM_HOST_TOOLS_SHA256  $host_archive" | sha256sum -c -; \
    mkdir -p /opt/kova-host-tools; \
    zstd --long=30 --decompress --stdout "$host_archive" | tar --extract --file - --strip-components=1 -C /opt/kova-host-tools; \
    test -x /opt/kova-host-tools/bin/clang; \
    rm -f "$host_archive"

RUN set -eux; \
    sdk_archive="/tmp/kova-sdk.tar.zst"; \
    curl --fail --silent --show-error --location --retry 3 "$KOVA_SDK_URL" --output "$sdk_archive"; \
    if [[ -n "$KOVA_SDK_SHA256" ]]; then \
        echo "$KOVA_SDK_SHA256  $sdk_archive" | sha256sum -c -; \
    else \
        curl --fail --silent --show-error --location --retry 3 "${KOVA_SDK_URL}.sha256" --output "${sdk_archive}.sha256"; \
        checksum="$(awk 'NR == 1 { print $1 }' "${sdk_archive}.sha256")"; \
        test -n "$checksum"; \
        echo "$checksum  $sdk_archive" | sha256sum -c -; \
    fi; \
    mkdir -p /opt/kova-sdk; \
    zstd --long=30 --decompress --stdout "$sdk_archive" | tar --extract --file - --strip-components=1 -C /opt/kova-sdk; \
    test -f /opt/kova-sdk/lib/cmake/llvm/LLVMConfig.cmake; \
    rm -f "$sdk_archive" "${sdk_archive}.sha256"

ENV KOVA_HOST_TOOLS_DIR=/opt/kova-host-tools \
    KOVA_SDK_DIR=/opt/kova-sdk \
    LLVM_ROOT=/opt/kova-sdk \
    KOVA_STATIC_TOOLCHAIN=ON \
    PATH=/opt/kova-host-tools/bin:/opt/kova-sdk/bin:${PATH}
