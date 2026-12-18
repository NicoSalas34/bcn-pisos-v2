#!/usr/bin/env bash
# Builds android/build/bcn-pisos.apk without Gradle: aapt2, javac, d8, apksigner (Android SDK).
# Needs the SDK in ~/Android/Sdk (or $ANDROID_HOME) with a platform and build-tools:
#   sdkmanager "platforms;android-36" "build-tools;36.1.0"
# The signing key is made once in android/cle/: keep it, Android only installs an update
# signed with the same key.
set -euo pipefail
cd "$(dirname "$0")"

SDK="${ANDROID_HOME:-$HOME/Android/Sdk}"
BT="$(ls -d "$SDK"/build-tools/* | sort -V | tail -1)"
JAR="$(ls -d "$SDK"/platforms/android-* | sort -V | tail -1)/android.jar"
VERSION_CODE=$(( 30000000 + ($(date +%s) - $(date -d 2026-01-01 +%s)) / 60 ))   # minutes: each build installs over the previous one
VERSION_NAME="2.0 ($(date +%d/%m/%Y))"
T=build/tmp

rm -rf "$T"
mkdir -p "$T/gen" "$T/classes" "$T/dex"

echo "Ressources…"
"$BT/aapt2" compile --dir res -o "$T/res.zip"
"$BT/aapt2" link -I "$JAR" --manifest AndroidManifest.xml -o "$T/base.apk" --java "$T/gen" \
    --min-sdk-version 26 --target-sdk-version 34 \
    --version-code "$VERSION_CODE" --version-name "$VERSION_NAME" "$T/res.zip"

echo "Compilation Java…"
javac --release 11 -encoding UTF-8 -nowarn -Xlint:-options -classpath "$JAR" -d "$T/classes" \
    $(find src "$T/gen" -name '*.java')

echo "Dex…"
"$BT/d8" --release --min-api 26 --lib "$JAR" --output "$T/dex" $(find "$T/classes" -name '*.class')

cp "$T/base.apk" "$T/unsigned.apk"
(cd "$T/dex" && zip -q ../unsigned.apk classes.dex)
"$BT/zipalign" -f -p 4 "$T/unsigned.apk" "$T/aligned.apk"

if [ ! -f cle/app.jks ]; then
    echo "Clé de signature (une seule fois)…"
    mkdir -p cle
    chmod 700 cle
    head -c 24 /dev/urandom | base64 | tr -d '/+=' > cle/motdepasse
    chmod 600 cle/motdepasse
    keytool -genkeypair -keystore cle/app.jks -alias bcnpisos -keyalg RSA -keysize 3072 \
        -validity 20000 -dname "CN=bcn-pisos" \
        -storepass "$(cat cle/motdepasse)" -keypass "$(cat cle/motdepasse)" >/dev/null 2>&1
fi

"$BT/apksigner" sign --ks cle/app.jks --ks-pass file:cle/motdepasse --ks-key-alias bcnpisos \
    --out build/bcn-pisos.apk "$T/aligned.apk"
"$BT/apksigner" verify build/bcn-pisos.apk
rm -rf "$T"
echo "OK : $(pwd)/build/bcn-pisos.apk ($(du -k build/bcn-pisos.apk | cut -f1) Ko, version $VERSION_CODE)"
