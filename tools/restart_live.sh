#!/bin/sh
# Restart the live daemon safely (state is persisted; idempotency keys make this safe) and keep the Mac awake for it.
cd "$(dirname "$0")/.." || exit 1
touch run/STOP
while pgrep -f "swarm.daemon" >/dev/null; do sleep 1; done
rm -f run/STOP
(nohup .venv/bin/python -m swarm.daemon --live >> run/live.out 2>&1 &)
sleep 3
PID=$(pgrep -f "swarm.daemon" | head -1)
(nohup caffeinate -dimsu -w "$PID" >/dev/null 2>&1 &)
echo "daemon pid $PID"
