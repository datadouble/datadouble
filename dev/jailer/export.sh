#!/bin/sh
# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

# Build Jailer's data model of the Compose Sakila, then export sakila.jm's
# rows as JSON, unsorted (Sakila's reference cycles have no insert order), into
# /jailer-out for the comparison test. Jailer collects keys in an embedded
# database, so nothing is written to the source.
#
# `docker compose up --wait` starts the tests once every service is healthy,
# and a service without a health check counts as healthy as soon as it runs.
# So the container stays up after the export and is healthy only once `done`
# exists; otherwise the test can read the volume while Jailer is still
# writing it.
set -eu
cd /opt/jailer
driver=com.mysql.cj.jdbc.Driver
url=jdbc:mysql://mysql:3306/sakila
jar=lib/mysql-connector-java-8.0.21.jar
out=/jailer-out
mkdir -p "$out"
rm -f "$out/done"
sh jailer.sh build-model -schema sakila "$driver" "$url" datadouble datadouble -jdbcjar "$jar" \
    -datamodel "$out/datamodel"
sh jailer.sh export sakila.jm "$driver" "$url" datadouble datadouble -jdbcjar "$jar" \
    -datamodel "$out/datamodel" -e "$out/export.json" -format JSON -no-sorting \
    -scope LOCAL_DATABASE
cp sakila.jm "$out/sakila.jm"
touch "$out/done"
trap 'exit 0' TERM INT
sleep infinity &
wait
