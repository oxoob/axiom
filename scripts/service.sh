#!/usr/bin/env bash
# Control the server's LaunchAgent on the Plotter Host: service.sh start|stop|restart|status [FORCE=1]
source "$(dirname "$0")/lib.sh"

ACTION="${1:-}"
case "$ACTION" in
  start | stop | restart | status) ;;
  *)
    echo "usage: $0 start|stop|restart|status" >&2
    exit 2
    ;;
esac

info "$ACTION on $TARGET"
remote <<'EOF'
case "$ACTION" in
  start)
    service_start
    wait_healthy
    ;;
  stop)
    refuse_if_plotting "stop"
    service_stop
    say "stopped"
    ;;
  restart)
    refuse_if_plotting "restart"
    service_restart
    wait_healthy
    ;;
  status)
    if service_loaded; then
      launchctl print "$(launchd_domain)/$SERVICE_LABEL" \
        | grep -E '^[[:space:]]*(state|pid|last exit code) =' || true
    else
      say "service not loaded"
    fi
    if body="$(curl -fsS --max-time 3 "http://127.0.0.1:$AXIOM_PORT/api/status")"; then
      say "api/status: $body"
    else
      say "server not responding on port $AXIOM_PORT"
    fi
    ;;
esac
EOF
