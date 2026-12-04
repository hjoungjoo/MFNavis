#!/usr/bin/env bash
# Runs only in the disposable candidate checkout. No system installation.
set -euo pipefail
candidate_dir="$(cd "$(dirname "$0")/.." && pwd)"
# The previous updater also exports MFNAVIS_REPO_DIR. Honor its installed venv
# on the first update to this version; the candidate has no venv of its own.
if [[ -z "${MFNAVIS_PYTHON:-}" && -x "${MFNAVIS_REPO_DIR:-$candidate_dir}/.venv-trixie/bin/python" ]]; then
    MFNAVIS_PYTHON="${MFNAVIS_REPO_DIR:-$candidate_dir}/.venv-trixie/bin/python"
fi
export MFNAVIS_PYTHON="${MFNAVIS_PYTHON:-python3}"
app_python="$MFNAVIS_PYTHON"
"$app_python" "$candidate_dir/scripts/check_runtime_dependencies.py" --repo "$candidate_dir"
"$app_python" "$candidate_dir/scripts/check_cedar_free.py" --repo "$candidate_dir"
bash "$candidate_dir/scripts/ensure_tetra3_link.sh" "$candidate_dir"
bash "$candidate_dir/scripts/setup_mfds.sh" --runtime
