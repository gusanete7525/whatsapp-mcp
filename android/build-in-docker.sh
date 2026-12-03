#!/usr/bin/env bash
# Compila la APK en un contenedor desechable (JDK 17 + Android SDK oficial + Gradle).
# Uso (en el VPS): bash android/build-in-docker.sh
# Firma: si existe /root/whatsapp-mcp-signing/release.p12 (+ password) se usa; si no, sale sin firmar.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
CACHE="${WMCP_BUILD_CACHE:-/opt/whatsapp-mcp-build}"
SIGN="${WMCP_SIGN_DIR:-/root/whatsapp-mcp-signing}"
VC="${WMCP_VERSION_CODE:-$(date -u +%y%m%d%H)}"
mkdir -p "$CACHE/dist"
SIGN_ARGS=()
if [ -f "$SIGN/release.p12" ]; then
  SIGN_ARGS=(-v "$SIGN:/sign:ro" -e WMCP_KEYSTORE_FILE=/sign/release.p12 -e WMCP_KEYSTORE_PASSWORD="$(cat "$SIGN/password")")
fi
docker run --rm --cpus 4 --memory 6g \
  -v "$SRC:/src:ro" -v "$CACHE:/cache" "${SIGN_ARGS[@]}" -e WMCP_VERSION_CODE="$VC" \
  eclipse-temurin:17-jdk bash -ec '
    export ANDROID_HOME=/cache/sdk GRADLE_USER_HOME=/cache/gradle-home
    command -v unzip >/dev/null || (apt-get -qq update && apt-get -qq install -y unzip >/dev/null)
    if [ ! -x /cache/sdk/cmdline-tools/latest/bin/sdkmanager ]; then
      mkdir -p /cache/sdk/cmdline-tools && cd /tmp
      curl -fsSLo clt.zip https://dl.google.com/android/repository/commandlinetools-linux-13114758_latest.zip
      unzip -q clt.zip && mv cmdline-tools /cache/sdk/cmdline-tools/latest
    fi
    yes | /cache/sdk/cmdline-tools/latest/bin/sdkmanager --licenses >/dev/null || true
    /cache/sdk/cmdline-tools/latest/bin/sdkmanager "platforms;android-36" "build-tools;36.0.0" >/dev/null
    if [ ! -x /cache/gradle-9.4.1/bin/gradle ]; then
      cd /tmp && curl -fsSLo g.zip https://services.gradle.org/distributions/gradle-9.4.1-bin.zip && unzip -q g.zip -d /cache
    fi
    rm -rf /tmp/build && cp -r /src /tmp/build && cd /tmp/build
    if [ -n "${WMCP_KEYSTORE_FILE:-}" ]; then TASK=assembleRelease; OUT=release; else TASK=assembleDebug; OUT=debug; fi
    /cache/gradle-9.4.1/bin/gradle --no-daemon -q $TASK
    APK=$(ls app/build/outputs/apk/$OUT/*.apk | head -1)
    /cache/sdk/build-tools/36.0.0/apksigner verify --print-certs "$APK" | head -3
    cp "$APK" /cache/dist/whatsapp-mcp-bridge.apk
    cd /cache/dist && sha256sum whatsapp-mcp-bridge.apk > whatsapp-mcp-bridge.apk.sha256 && cat whatsapp-mcp-bridge.apk.sha256
  '
echo "APK: $CACHE/dist/whatsapp-mcp-bridge.apk (versionCode $VC)"
