#!/usr/bin/env bash
# run.sh | bash | управления циклом: авторег -> ingest -> пул
D="$(cd "$(dirname "$0")" && pwd)"
case "${1:-pool}" in
  reg)    shift; cd "$D/autoreg" && exec "$D/venv/bin/python" -B autoreg.py "$@" ;;
  reg12)  cd "$D/autoreg" && exec "$D/venv/bin/python" -B autoreg.py --count 12 --conc 2 --headless "$@" ;;
  ingest) cd "$D" && exec "$D/venv/bin/python" ingest_keys.py ;;
  pool)   cd "$D/pool" && exec "$D/venv/bin/python" -B xingchi_pool.py \
            --db "$D/data/client.sqlite3" --group 3 --model gpt-6.3-astra \
            --proxy http://127.0.0.1:7890 --port 8799 --probe --retries 3 --merge "$@" ;;
  *) echo "usage: run.sh reg|reg12|ingest|pool [args]" ;;
esac
