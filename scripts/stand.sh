#!/usr/bin/env bash
# Отдельный учебный стенд. Секреты и сертификаты остаются вне Git.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

project=${STAND_NAME:-kasimov-stand}
[[ "$project" =~ ^kasimov-stand(-[a-z0-9-]+)?$ ]] || { echo 'Неверное имя стенда.' >&2; exit 1; }
export STAND_DIR="$HOME/.config/kasimov/$project"
# Не подхватываем адрес и секреты другого проекта из текущего терминала.
unset POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB AUTH_SECRET DATABASE_URL DEMO_OTP_PHONES DEMO_SIMULATOR
dc() {
  docker compose -p "$project" -f compose.yaml --env-file "$STAND_DIR/server.env" "$@"
}

initialize() (
  mkdir -p "$STAND_DIR"
  chmod 700 "$STAND_DIR"
  temp=$(mktemp -d "$STAND_DIR/init.XXXXXXXX")
  trap 'rm -rf -- "$temp"' EXIT
  if [[ ! -e "$STAND_DIR/server.env" ]]; then
    volume=$(docker volume ls -q --filter "label=com.docker.compose.project=$project" \
      --filter "label=com.docker.compose.volume=postgres_data")
    if [[ -n "$volume" ]]; then
      echo 'Найден том без настроек. Восстановите server.env или выберите другое имя стенда.' >&2
      exit 1
    fi
    password=$(openssl rand -hex 24)
    secret=$(openssl rand -hex 32)
    {
      echo POSTGRES_USER=taxi_demo
      echo POSTGRES_DB=kasimov_demo
      printf 'POSTGRES_PASSWORD=%s\n' "$password"
      printf 'AUTH_SECRET=%s\n' "$secret"
      echo 'DEMO_OTP_PHONES=["+70000000001","+70000000002","+70000000003","+70000000004","+70000000011"]'
      echo DEMO_SIMULATOR=true
    } > "$temp/server.env"
    mv "$temp/server.env" "$STAND_DIR/server.env"
  fi
  if [[ ! -d "$STAND_DIR/tls" ]]; then
    # В контейнер монтируется только комплект сервера. Ключ центра удаляется после подписи.
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 365 \
      -subj '/CN=Kasimov local CA' -addext 'basicConstraints=critical,CA:TRUE' \
      -addext 'keyUsage=critical,keyCertSign,cRLSign' -keyout "$temp/ca.key" -out "$temp/ca.pem"
    openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
      -subj '/CN=localhost' -keyout "$temp/server.key" -out "$temp/server.csr"
    openssl x509 -req -in "$temp/server.csr" -CA "$temp/ca.pem" -CAkey "$temp/ca.key" -CAcreateserial \
      -days 364 -out "$temp/server.pem" -extfile /dev/stdin <<'CERT'
basicConstraints=critical,CA:FALSE
subjectAltName=DNS:localhost,IP:127.0.0.1,IP:10.0.2.2
extendedKeyUsage=serverAuth
CERT
    rm "$temp/ca.key" "$temp/server.csr" "$temp/ca.srl"
    # UID контейнера отличается от UID владельца закрытого каталога стенда.
    mkdir -m 755 "$temp/tls"
    mv "$temp"/{server.key,server.pem,ca.pem} "$temp/tls/"
    chmod 444 "$temp"/tls/*
    mv "$temp/tls" "$STAND_DIR/tls"
  fi
  openssl verify -CAfile "$STAND_DIR/tls/ca.pem" -verify_ip 10.0.2.2 "$STAND_DIR/tls/server.pem"
)

case "${1:-}" in
  up)
    initialize
    dc config --quiet
    dc build api
    # Для повторного запуска без доступа к GHCR подходит только проверенный
    # linux/amd64 из закреплённого в data/osrm/Dockerfile манифеста.
    osrm=ghcr.io/project-osrm/osrm-backend:v6.0.0
    if [[ $(docker image inspect "$osrm" --format '{{.Id}}' 2>/dev/null) == \
        sha256:f4e258e56ca9796897e7ab3a364b9d90c2ed6c246866d17759a8bfc9518f6fb1 ]]; then
      dc build --build-arg OSRM_IMAGE="$osrm" osrm
    else
      dc build osrm
    fi
    dc stop worker api
    dc up -d --wait --no-build db osrm
    dc run --rm --no-deps -T api python -m scripts.prepare_demo
    dc up -d --wait --no-build api worker
    dc exec -T db psql -X -U taxi_demo -d kasimov_demo -Atc \
      "SELECT count(*) FROM pg_stat_activity WHERE application_name='taxi_listener' AND datname=current_database()" |
      grep -qx 1 || { echo 'Проверьте подписку API на уведомления.' >&2; exit 1; }
    echo 'Вход диспетчера — https://localhost:8443/dispatcher/login'
    echo "Публичный сертификат — $STAND_DIR/tls/ca.pem"
    ;;
  stop) dc stop worker api db osrm ;;
  status) dc ps ;;
  code) dc exec api python -m app.auth.demo "${2:?Нужен номер выдачи}" ;;
  simulator)
    shift
    dc exec api python -m scripts.simulator "$@" --api https://127.0.0.1:8000 --ca /tls/ca.pem
    ;;
  *) echo 'Запуск — bash scripts/stand.sh up|status|stop|code НОМЕР|simulator ПАРАМЕТРЫ' >&2; exit 1 ;;
esac
