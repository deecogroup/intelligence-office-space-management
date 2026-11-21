#!/bin/sh
set -eu
api_url="${BASE_URL:-http://127.0.0.1:8000}"
smoke_dir="$(mktemp -d)"
trap 'rm -rf "$smoke_dir"' EXIT HUP INT TERM
email="curl-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')@example.com"

check_request() {
    expected="$1"
    method="$2"
    path="$3"
    if [ "$#" -eq 4 ]; then
        code="$(curl --silent --show-error --max-time 10 -o "$smoke_dir/body.json" \
            -w '%{http_code}' -X "$method" "$api_url$path" \
            -H 'Content-Type: application/json' -d "$4")"
    else
        code="$(curl --silent --show-error --max-time 10 -o "$smoke_dir/body.json" \
            -w '%{http_code}' -X "$method" "$api_url$path")"
    fi
    printf '%s %s → %s (expected %s)\n' "$method" "$path" "$code" "$expected"
    if [ "$code" != "$expected" ]; then
        cat "$smoke_dir/body.json"
        exit 1
    fi
}

check_request 200 GET /health
check_request 201 POST /api/v1/users "{\"email\":\"$email\",\"full_name\":\"Curl Smoke User\"}"
user_id="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["id"])' "$smoke_dir/body.json")"
check_request 200 GET "/api/v1/users/$user_id"
check_request 200 GET '/api/v1/users?limit=20&offset=0'
check_request 409 POST /api/v1/users "{\"email\":\"$email\",\"full_name\":\"Duplicate\"}"
check_request 422 POST /api/v1/users '{"email":"invalid","full_name":"Invalid Email"}'
check_request 404 GET /api/v1/users/2147483647
printf 'All 7 curl requests passed. Created local demo user ID %s.\n' "$user_id"
