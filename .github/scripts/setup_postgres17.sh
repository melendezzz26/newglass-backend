#!/usr/bin/env bash
set -euo pipefail

bin=/usr/lib/postgresql/17/bin
if ! [[ -x "$bin/postgres" && -x "$bin/initdb" && -x "$bin/pg_ctl" ]] ||
        ! "$bin/postgres" --version | grep -E '^postgres \(PostgreSQL\) 17\.12( |$)'; then
    if ! grep -Rqs 'apt.postgresql.org/pub/repos/apt' /etc/apt/sources.list /etc/apt/sources.list.d; then
        key=$(mktemp)
        trap 'rm -f -- "$key"' EXIT
        curl --fail --silent --show-error --retry 3 -o "$key" https://www.postgresql.org/media/keys/ACCC4CF8.asc
        gpg --batch --show-keys --with-colons "$key" | grep 'B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8'
        sudo install -m 0644 "$key" /usr/share/keyrings/newglass-postgresql-pgdg.asc
        source /etc/os-release
        printf 'deb [signed-by=/usr/share/keyrings/newglass-postgresql-pgdg.asc] https://apt.postgresql.org/pub/repos/apt %s-pgdg main\n' "$VERSION_CODENAME" |
            sudo tee /etc/apt/sources.list.d/newglass-postgresql-pgdg.list >/dev/null
    fi
    sudo apt-get -o Acquire::Retries=3 update
    version=$(apt-cache madison postgresql-17 | awk '$3 ~ /^17\.12-/ && !found++ {print $3}')
    test -n "$version"
    sudo apt-get -o Acquire::Retries=3 install -y "postgresql-17=$version" "postgresql-client-17=$version"
fi
"$bin/postgres" --version | grep -E '^postgres \(PostgreSQL\) 17\.12( |$)'
test -x "$bin/initdb" && test -x "$bin/pg_ctl"
printf 'NEWGLASS_TEST_PG_BIN=%s\n' "$bin" >>"$GITHUB_ENV"
