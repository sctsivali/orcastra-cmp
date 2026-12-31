#!/bin/bash
# `snap set` with values that cannot work, against a running dashboard, and then with ones that do.
# usage: settings-test.sh   (root; the snap is installed and up)
. "$(dirname "$0")/lib.sh"
up
nginx_pid() { cat "$C/run/nginx.pid"; }
before="$(nginx_pid)"

python3 -m http.server 7443 --bind 127.0.0.1 >/dev/null 2>&1 &
other=$!
trap 'kill $other 2>/dev/null' EXIT
sleep 1

echo "== refused, and the dashboard goes on"
refused() { # SETTING VALUE REASON
  local said code=0
  said="$(snap set orcastra "$1=$2" 2>&1)" || code=$?
  if [ "$code" != 0 ] && grep -qi -- "$3" <<<"$said"; then pass "$1=$2"; else fail "$1=$2" "exit $code: $(tail -n 3 <<<"$said" | tr '\n' ' ')"; fi
}
refused host 'nama:8443' 'https-port'
refused host '-rf' 'DNS name'
refused host '....' 'DNS name'
refused host '999.999.1.1' 'IPv4'
refused host ':::' 'IPv6'
refused host 'https://dashboard.example.com' 'https://'
refused host 'a b' 'DNS name'
refused host 'fe80::1' 'link-local'
for port in 334 335 336 337; do refused https-port "$port" 'Orcastra itself'; done
refused https-port 7443 'another program'
refused https-port 0 'between 1 and 65535'
refused https-port 65536 'between 1 and 65535'
refused https-port 'x' 'between 1 and 65535'
refused console-host '10.0.0.5' 'DNS name'
is "nginx never restarted" "$before" "$(nginx_pid)"
answers && pass "the dashboard answers" || fail "the dashboard answers"
is "no refused value was kept" "6969" "$(snap get orcastra https-port)"
is "no host was kept" "" "$(snap get orcastra host 2>/dev/null)"

echo "== a certificate of the operator's own that does not fit its key"
cp -a "$C/certs" /tmp/certs.kept
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -keyout /tmp/other.key -out /tmp/other.crt -subj /CN=other 2>/dev/null
cp /tmp/other.key "$C/certs/server.key"; touch "$C/certs/custom"
refused host 'dashboard.example.com' 'nginx would not start'
answers && pass "the dashboard answers" || fail "the dashboard answers"
rm -rf "$C/certs"; mv /tmp/certs.kept "$C/certs"

echo "== accepted"
works() { # SETTING=VALUE... ; then PORT and what the redirect has to start with
  local port="$1" url="$2"; shift 2
  snap set orcastra "$@" || { fail "$*" "refused"; return; }
  within 90 redirects "$port" "$url" && pass "$*: browsers go to $url" || fail "$*" "redirect: $(location "$port")"
}
# Asked for by another name: the dashboard keeps a request to 127.0.0.1 on 127.0.0.1.
location() { curl -sk --max-time 5 -H "Host: elsewhere.example.org:$1" -o /dev/null -w '%{redirect_url}' "https://127.0.0.1:$1/dashboard"; }
redirects() { [[ "$(location "$1")" == "$2/"* ]]; }
san() { echo | openssl s_client -connect "127.0.0.1:$1" 2>/dev/null | openssl x509 -noout -ext subjectAltName | tail -1; }
works 6969 https://dashboard.example.com:6969 host=dashboard.example.com
has "its certificate names it" 'DNS:dashboard.example.com' "$(san 6969)"
long="$(printf 'a%.0s' {1..61}).$(printf 'b%.0s' {1..61}).$(printf 'c%.0s' {1..61}).example.com"
works 6969 "https://$long:6969" "host=$long"
# Some runners have a proxy of their own on 443, which the snap is right to refuse.
port=443 shown=""
if ss -ltnH 'sport = :443' | grep -q .; then
  refused https-port 443 'another program'
  echo "  SKIP  https-port=443: $(ss -ltnpH 'sport = :443' | awk '{print $4, $6}' | head -1)"
  port=8445 shown=":8445"
fi
works "$port" "https://203.0.113.7$shown" host=203.0.113.7 "https-port=$port"
has "its certificate names it" 'IP Address:203.0.113.7' "$(san "$port")"
works "$port" "https://[fd00:1::5]$shown" host=fd00:1::5
if [ -e /proc/net/if_inet6 ]; then
  is "it listens on IPv6" 200 "$(curl -gsk -o /dev/null -w '%{http_code}' "https://[::1]:$port/healthz")"
fi
works 6969 https://dashboard.example.com:6969 host=dashboard.example.com https-port=6969 console-host=console.example.com
code() { curl -sk -o /dev/null -w '%{http_code}' --resolve "$1:6969:127.0.0.1" "https://$1:6969$2"; }
is "the console name serves the console page" 200 "$(code console.example.com /console-launch)"
is "and nothing else" 404 "$(code console.example.com /auth/signin)"
is "the dashboard is still there" 200 "$(code dashboard.example.com /auth/signin)"
has "the certificate names both" 'dashboard.example.com.*console.example.com' "$(san 6969)"
has "console links open there" '^PUBLIC_DASHBOARD_URL=https://console.example.com:6969$' \
  "$(tr '\0' '\n' <"/proc/$(pgrep -of 'uvicorn app.main:app')/environ")"
snap set orcastra console-host= && within 90 bash -c "[ \$(curl -sk -o /dev/null -w '%{http_code}' --resolve console.example.com:6969:127.0.0.1 https://console.example.com:6969/auth/signin) = 200 ]" \
  && pass "without the setting the name is nothing special" || fail "console-host= clears it"
snap unset orcastra host
own="$(ip -4 -o route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
within 90 redirects 6969 "https://$own:6969" && pass "unset: back to the host's own address" || fail "unset host"

echo "== the setting stays the same: nothing restarts"
up; before="$(nginx_pid)"; snap set orcastra https-port=6969; sleep 3; is "nginx goes on" "$before" "$(nginx_pid)"
finish
