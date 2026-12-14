#!/usr/bin/env bash
# Installs only the built wheel into an empty environment and runs runtimes/smoke.py there.
#
#   runtimes/run.sh native [python]       a uv venv on this machine ("3.14t" runs with -X gil=0)
#   runtimes/run.sh docker <image> [platform]   a stock Python image, e.g. python:3.15-alpine
#   runtimes/run.sh lambda [python]       a bundle built with uv for x86-64 manylinux, run in
#                                         public.ecr.aws/lambda/python:<python>
#   runtimes/run.sh pyodide <pyodide version>   Pyodide in Node (needs node and npm)
#
# The wheel comes from dist/ (`uv build`); the golden vectors from tests/sdk-standard.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(dirname "$here")"
cd "$root"

wheel="$(ls dist/proofage-*.whl | head -n 1)"
[ -n "$wheel" ] || { echo "no wheel in dist/: run 'uv build' first" >&2; exit 1; }
mode="${1:?mode: native | docker | lambda | pyodide}"
shift

case "$mode" in
  native)
    python="${1:-3.14}"
    env_dir="$(mktemp -d)/venv"
    uv venv -q -p "$python" "$env_dir"
    if [ -x "$env_dir/Scripts/python.exe" ]; then py="$env_dir/Scripts/python.exe"; else py="$env_dir/bin/python"; fi
    uv pip install -q --python "$py" "$wheel" trio
    flags=(-I)
    case "$python" in *t) flags+=(-X gil=0);; esac
    "$py" "${flags[@]}" runtimes/smoke.py tests/sdk-standard/fixtures/hmac-vectors.json
    ;;
  docker)
    image="${1:?image}"
    platform="${2:-}"
    docker run --rm ${platform:+--platform "$platform"} -v "$root":/src:ro "$image" sh -c '
      set -e
      python -m venv /tmp/venv
      /tmp/venv/bin/pip install -q --disable-pip-version-check --only-binary=:all: /src/'"$wheel"' trio
      /tmp/venv/bin/python -I /src/runtimes/smoke.py /src/tests/sdk-standard/fixtures/hmac-vectors.json'
    ;;
  lambda)
    python="${1:-3.12}"
    bundle="$(mktemp -d)"
    uv pip install -q --target "$bundle" --python-platform x86_64-manylinux2014 \
      --python-version "$python" --only-binary :all: "$wheel" trio
    docker run --rm --platform linux/amd64 --entrypoint python \
      -e PYTHONPATH=/var/task -v "$bundle":/var/task:ro -v "$root":/src:ro \
      "public.ecr.aws/lambda/python:$python" /src/runtimes/smoke.py /src/tests/sdk-standard/fixtures/hmac-vectors.json
    ;;
  pyodide)
    version="${1:?pyodide version}"
    (cd runtimes/pyodide && npm install --silent --no-package-lock "pyodide@$version")
    python3 runtimes/server.py 0 >runtimes/.stand-in.log 2>&1 &
    server=$!
    trap 'kill $server 2>/dev/null || true' EXIT
    for _ in $(seq 1 50); do [ -s runtimes/.stand-in.log ] && break; sleep 0.1; done
    node runtimes/pyodide/run.mjs "$wheel" "http://127.0.0.1:$(head -n 1 runtimes/.stand-in.log)" \
      | grep -v -e "^Didn't find" -e "^Package .* loaded" -e "^Loading " -e "^Loaded "
    ;;
  *) echo "unknown mode $mode" >&2; exit 1;;
esac
