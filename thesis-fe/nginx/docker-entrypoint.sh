#!/bin/sh
set -e

PORT="${PORT:-$DEFAULT_PORT}"

envsubst '${PORT}' < /etc/nginx/templates/default.conf.template > /etc/nginx/conf.d/default.conf

echo "Starting Nginx on port $PORT"
exec nginx -g 'daemon off;'