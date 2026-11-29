#!/bin/zsh
set -eu
cd -- "${0:a:h}"
if [[ -x .venv/bin/python ]]; then
  python_bin=.venv/bin/python
else
  python_bin=python3
fi
"$python_bin" -m native.build_panel >/dev/null
exec /usr/bin/open "./Panel de poker.app"
