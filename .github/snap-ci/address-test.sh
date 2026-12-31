#!/bin/bash
# The dashboard follows the network without a restart by hand (B1). The snap asks the kernel which
# address it would use towards 192.0.2.1, so a route to that documentation network through a dummy
# card stands in for the default route, and the host's own network is left alone.
# usage: address-test.sh   (root; the snap is installed and up, no host set)
. "$(dirname "$0")/lib.sh"
card() { # ADDRESS, or nothing for "no network"
  ip link add orca-dummy type dummy 2>/dev/null; ip link set orca-dummy up
  ip addr flush dev orca-dummy; ip route del unreachable 192.0.2.0/24 2>/dev/null; ip -6 route del unreachable 2001:db8::/32 2>/dev/null
  case "${1:-}" in
    '') ip route add unreachable 192.0.2.0/24; ip -6 route add unreachable 2001:db8::/32 ;;
    *:*) ip -6 addr add "$1/64" dev orca-dummy nodad; ip route add unreachable 192.0.2.0/24; ip -6 route add 2001:db8::/32 dev orca-dummy src "$1" ;;
    *) ip addr add "$1/24" dev orca-dummy; ip route add 192.0.2.0/24 dev orca-dummy src "$1"; ip -6 route add unreachable 2001:db8::/32 ;;
  esac
}
clean() { ip link del orca-dummy; ip route del unreachable 192.0.2.0/24; ip -6 route del unreachable 2001:db8::/32; } 2>/dev/null
trap clean EXIT
location() { curl -sk --max-time 5 -H 'Host: elsewhere.example.org' -o /dev/null -w '%{redirect_url}' https://127.0.0.1:6969/dashboard; }
goes_to() { [[ "$(location)" == "https://$1:6969/"* ]] && grep -qF "$2" <<<"$(san)"; }
san() { echo | openssl s_client -connect 127.0.0.1:6969 2>/dev/null | openssl x509 -noout -ext subjectAltName | tail -1; }
follows() { # WHAT URL-HOST SAN
  local from=$SECONDS
  if within 150 goes_to "$2" "$3"; then pass "$1 (after $((SECONDS - from)) s)"; else fail "$1" "$(location) / $(san)"; fi
}
starts() { systemctl show snap.orcastra.nginx.service -p ExecMainStartTimestampMonotonic --value; }

echo "== a first start before the network is up"
snap stop orcastra >/dev/null 2>&1; rm -f "$C/.address" "$C/certs/.host" "$C/certs/server.crt"; card
snap start orcastra; up
has "it has nothing better than loopback" '^[0-9]+ https://127.0.0.1:6969$' "$(cat "$C/run/nginx.state")"
card 198.51.100.5
follows "the network comes: redirect and certificate follow" 198.51.100.5 'IP Address:198.51.100.5'
up
echo "== the address changes under a running dashboard"
card 198.51.100.9
follows "redirect and certificate follow" 198.51.100.9 'IP Address:198.51.100.9'
is "the command line says the same" https://198.51.100.9:6969 "$(orcastra.url)"
up
echo "== a second address appears, for example a VPN: nothing moves"
before="$(starts)"
ip addr add 203.0.113.1/24 dev orca-dummy; ip route replace 192.0.2.0/24 dev orca-dummy src 203.0.113.1
sleep 75
is "nginx was not restarted" "$before" "$(starts)"
goes_to 198.51.100.9 198.51.100.9 && pass "browsers still go to the address they know" || fail "browsers still go to the address they know" "$(location)"
echo "== a boot before the network of a host that had an address"
snap stop orcastra >/dev/null 2>&1; card; snap start orcastra; up
goes_to 198.51.100.9 198.51.100.9 && pass "it starts with the last good address" || fail "it starts with the last good address" "$(location)"
before="$(starts)"; card 198.51.100.9; sleep 50
is "the same address comes back: nothing restarts" "$before" "$(starts)"
if [ -e /proc/net/if_inet6 ]; then
  echo "== a host with IPv6 only"
  card fd77::5
  follows "redirect and certificate follow" '[fd77::5]' 'IP Address:FD77:0:0:0:0:0:0:5'
  is "nginx listens there" 200 "$(curl -gsk --max-time 5 -o /dev/null -w '%{http_code}' 'https://[fd77::5]:6969/healthz')"
fi
echo "== back on the host's own network"
clean; trap - EXIT
own="$(ip -4 -o route get 192.0.2.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
follows "redirect and certificate follow" "$own" "IP Address:$own"
up
finish
