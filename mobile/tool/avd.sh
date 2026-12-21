#!/usr/bin/env bash
# Сборка для двух Android Emulator на ПК. Сервер и AVD запускаются отдельно.
set -euo pipefail

fail() {
  printf '%s\n' "$1" >&2
  exit 1
}

mode=${1:-}
action=${2-}
[[ "$mode" =~ ^(check|study|demo)$ && ($# == 1 || ($# == 2 && "$action" =~ ^--(prepare|install)$)) ]] ||
  fail 'Запуск из mobile — bash tool/avd.sh check|study|demo [--prepare|--install]'
adb=${ADB:-adb}
if [[ "$action" != --prepare ]]; then
  command -v "$adb" >/dev/null || fail 'Укажите путь к adb или adb.exe в переменной ADB.'
fi
[[ -r "${CA_CERT:-}" ]] || fail 'Укажите в CA_CERT путь к публичному сертификату центра в формате PEM.'
openssl x509 -in "$CA_CERT" -checkend 0 -noout >/dev/null || fail 'Проверьте срок действия сертификата.'
ca=$(openssl x509 -in "$CA_CERT" -outform PEM | base64 -w0)

cd "$(dirname "$0")/.."
devices=(emulator-5554)
names=(TaxiPassenger)
flags=(--dart-define="CA_BASE64=$ca")
if [[ "$mode" == study ]]; then
  changes=$(git status --porcelain)
  [[ -z "$changes" ]] || fail 'Для измерений нужна чистая копия выбранной ревизии.'
  revision=$(git rev-parse HEAD)
  flags+=(--dart-define="STUDY_REVISION=$revision")
else
  devices+=(emulator-5556)
  names+=(TaxiDriver)
  if [[ "$mode" == demo ]]; then
    flags+=(--dart-define=MODEL_MOVEMENT=true --dart-define=ACCELERATED=true)
  fi
fi

check_emulators() {
  local i serial name
  for i in "${!devices[@]}"; do
    serial=${devices[i]}
    name=$("$adb" -s "$serial" emu avd name | tr -d '\r' | sed -n '1p') ||
      fail "Проверьте запуск ${names[i]} на $serial."
    [[ "$name" == "${names[i]}" ]] || fail "На $serial ожидался ${names[i]}, получен $name."
    [[ $("$adb" -s "$serial" shell getprop sys.boot_completed | tr -d '\r') == 1 ]] ||
      fail "Дождитесь загрузки Android на $name."
    [[ $("$adb" -s "$serial" shell getprop ro.product.cpu.abi | tr -d '\r') == x86_64 ]] ||
      fail "Для $name нужен образ x86_64."
  done
}

# При раздельном запуске сверяем сам APK, режим, сертификат и ревизию V06.
prepared="$PWD/build/avd/$mode"
fingerprint() {
  { printf '%s\n' "$mode" "${flags[@]}"; cat "$prepared/app-debug.apk"; } | sha256sum
}

if [[ "$action" == --install ]]; then
  apk="$prepared/app-debug.apk"
  [[ -s "$apk" && -s "$prepared/checksum" && "$(fingerprint)" == "$(<"$prepared/checksum")" ]] ||
    fail "Нет подходящей сборки. Выполните bash tool/avd.sh $mode --prepare."
else
  if [[ "$action" == --prepare ]]; then
    mkdir -p "$prepared"
    : > "$prepared/checksum"
  else
    check_emulators
  fi
  flutter build apk --debug --no-pub --target-platform=android-x64 "${flags[@]}"
  apk="$PWD/build/app/outputs/flutter-apk/app-debug.apk"
  [[ -s "$apk" ]] || fail 'Flutter не создал APK.'
  if [[ "$action" == --prepare ]]; then
    cp "$apk" "$prepared/app-debug.apk"
    fingerprint > "$prepared/checksum"
    printf 'Сборка готова. После загрузки Android выполните bash tool/avd.sh %s --install\n' "$mode"
    exit 0
  fi
fi
if [[ "$adb" == *.exe ]]; then
  apk=$(wslpath -w "$apk")
fi

# За время сборки состав устройств мог измениться.
check_emulators
for serial in "${devices[@]}"; do
  "$adb" -s "$serial" install -r "$apk"
  # При холодной загрузке Android иногда перестаёт ждать раньше первого кадра.
  for attempt in 1 2; do
    status=$("$adb" -s "$serial" shell am start -W -n ru.kasimov.kasimov_taxi/.MainActivity |
      tr -d '\r' | sed -n 's/^Status: //p')
    [[ "$status" == ok ]] && break
    [[ "$status" == timeout && "$attempt" == 1 ]] || fail "Проверьте запуск приложения на $serial."
    printf 'Android не успел подтвердить запуск на %s. Повторим через 5 секунд.\n' "$serial" >&2
    sleep 5
    check_emulators
  done
  printf 'Приложение запущено на %s.\n' "$serial"
done
