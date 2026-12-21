#!/usr/bin/env bash
# Меню Start.cmd в Ubuntu WSL2. Координаты передают отдельные сеансы симулятора.
set -euo pipefail
cd "$(dirname "$0")/.."
export STAND_NAME=kasimov-stand-defense
export CA_CERT="$HOME/.config/kasimov/$STAND_NAME/tls/ca.pem"

fail() {
  printf '%s\n' "$1" >&2
  exit 1
}

server() {
  command -v openssl >/dev/null || fail 'Установите OpenSSL в Ubuntu.'
  if ! docker compose version >/dev/null || ! docker info >/dev/null; then
    fail 'Запустите Docker и проверьте доступ к Docker Compose из Ubuntu.'
  fi
  bash scripts/stand.sh up
  printf 'Для браузера импортируйте публичный сертификат из файла\n'
  wslpath -w "$CA_CERT"
}

android_tools() {
  if [[ -f "$HOME/.config/kasimov/android.sh" ]]; then
    # shellcheck source=/dev/null
    source "$HOME/.config/kasimov/android.sh"
  fi
  command -v flutter >/dev/null || fail 'Для телефонов нужен Flutter в Ubuntu. См. README.md.'
  local sdk avds
  # shellcheck disable=SC2016 # Переменные PowerShell вычисляются в Windows.
  sdk=$(powershell.exe -NoProfile -NonInteractive -Command '
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
    if ($env:ANDROID_HOME) { $env:ANDROID_HOME }
    else { Join-Path $env:LOCALAPPDATA "Android\Sdk" }' | tr -d '\r')
  sdk=$(wslpath -u "$sdk")
  export ADB="$sdk/platform-tools/adb.exe"
  emulator="$sdk/emulator/emulator.exe"
  [[ -x "$ADB" && -x "$emulator" ]] || fail 'Проверьте Android SDK в Windows, нужны Platform Tools и Emulator.'
  avds=$("$emulator" -list-avds | tr -d '\r')
  for name in TaxiPassenger TaxiDriver; do
    grep -Fxq "$name" <<< "$avds" || fail "Создайте в Windows эмулятор $name. См. README.md."
  done
}

# Gradle и плагины Flutter работают с Linux-файлами даже при распаковке на диск C:.
prepare_apk() (
  cd mobile
  local output="$PWD/build/avd" work version
  work=$(mktemp -d)
  trap 'rm -rf -- "$work"' EXIT
  tar --sort=name --mtime=@0 --owner=0 --group=0 --exclude=.gradle --exclude=.kotlin \
    --exclude=local.properties --exclude=gradlew --exclude=gradlew.bat --exclude=gradle-wrapper.jar \
    --exclude=GeneratedPluginRegistrant.java --exclude=key.properties --exclude='*.keystore' \
    --exclude='*.jks' -cf "$work/source.tar" android lib tool pubspec.yaml pubspec.lock .flutter-version
  version=$(cat "$work/source.tar" "$CA_CERT" | sha256sum)
  if [[ -s "$output/demo/app-debug.apk" && -s "$output/demo/checksum" &&
        -f "$output/demo/source" && "$version" == "$(<"$output/demo/source")" ]]; then
    echo 'Используем подготовленный APK. Перед установкой проверим контрольную сумму.'
    exit 0
  fi
  echo 'Собираем приложение. В первый раз это может занять несколько минут.'
  mkdir "$work/mobile"
  cd "$work/mobile"
  tar -xf ../source.tar
  flutter pub get --offline --enforce-lockfile || flutter pub get --enforce-lockfile
  bash tool/avd.sh demo --prepare
  mkdir -p "$output"
  cp -R build/avd/demo "$output/"
  printf '%s\n' "$version" > "$output/demo/source"
)

boot() {
  local name=$1 port=$2 serial="emulator-$2" devices actual
  devices=$("$ADB" devices | tr -d '\r')
  if ! grep -q "^${serial}[[:space:]]" <<< "$devices"; then
    echo "Запуск $name на $serial…"
    "$emulator" -avd "$name" -port "$port" -no-snapshot </dev/null >/dev/null 2>&1 &
  fi
  for ((i=0; i<120; i++)); do
    if [[ $("$ADB" -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r') == 1 ]]; then
      actual=$("$ADB" -s "$serial" emu avd name | tr -d '\r' | sed -n '1p')
      [[ "$actual" == "$name" ]] || fail "Порт $port занят устройством $actual. Ожидалось $name."
      return
    fi
    sleep 2
  done
  fail "Не дождались Android на $name. Проверьте виртуализацию и свободную память."
}

case "${1:-}" in
  1|8)
    android_tools
    if [[ "$1" == 1 ]]; then server; fi
    [[ -s "$CA_CERT" ]] || fail 'Сначала запустите сервер через пункт 2.'
    prepare_apk
    "$ADB" start-server
    boot TaxiPassenger 5554
    boot TaxiDriver 5556
    bash mobile/tool/avd.sh demo --install
    ;;
  2) server ;;
  3)
    read -rp 'Номер запроса с экрана входа — ' number
    [[ "$number" =~ ^[1-9][0-9]*$ ]] || fail 'Введите только положительный номер запроса.'
    bash scripts/stand.sh code "$number"
    ;;
  4) bash scripts/stand.sh simulator --start lenina-3a --speed 15 ;;
  5) bash scripts/stand.sh simulator --start moskovskaya-67 --speed 15 ;;
  6) bash scripts/stand.sh status ;;
  7) bash scripts/stand.sh stop ;;
  '')
    while true; do
      printf '\nТакси в Касимове  ·  Windows\n'
      printf '%s\n' \
        '  1  Запустить сервер и оба телефона' \
        '  2  Запустить только сервер и диспетчерскую' \
        '  3  Получить код входа' \
        '  4  Основная машина · Ленина, 3А' \
        '  5  Свободная машина · Московская, 67' \
        '  6  Состояние сервера' \
        '  7  Остановить сервер с сохранением данных' \
        '  8  Запустить только телефоны' \
        '  0  Закрыть меню без остановки сервера'
      read -rp 'Введите номер и нажмите Enter — ' choice || exit 0
      case "$choice" in
        0) exit 0 ;;
        [1-8]) bash scripts/windows.sh "$choice" || echo 'Действие не завершено. Проверьте сообщение выше.' >&2 ;;
        *) echo 'Выберите номер от 0 до 8.' ;;
      esac
    done
    ;;
  *) exit 1 ;;
esac
