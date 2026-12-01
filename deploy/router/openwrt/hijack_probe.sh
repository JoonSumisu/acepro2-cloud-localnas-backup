#!/bin/bash
# Observation only (phase 1 of the write-up): point the camera's cloud hostname at PROBE_IP and
# capture what it does, WITHOUT a server. Tells you which hostnames/IPs/ports it contacts.
#   ROUTER_SSH=root@192.168.1.1 PROBE_IP=192.168.1.250 CAMERA_IP=192.168.1.180 ./hijack_probe.sh on|off|pull
# on   : add a dnsmasq address= line for the hostname, start tcpdump on the router
# off  : remove the line, stop tcpdump
# pull : scp the capture back (./probe443.pcap) - then tools/parse_clienthello.py shows the ClientHello
# OpenWrt has no timeout(1) and background processes die with the ssh session unless started with setsid/nohup.
set -u
R="${ROUTER_SSH:-root@192.168.1.1}"
PROBE_IP=${PROBE_IP:?}
CAMERA_IP=${CAMERA_IP:-}
CAP=/tmp/probe443.pcap
FILTER="${CAMERA_IP:+host $CAMERA_IP and }tcp port 443"

hijack_on() {
  ssh ${SSH_OPTS:-} "$R" "PROBE_IP=$PROBE_IP FILTER=\"$FILTER\" CAP=$CAP sh -s" <<'REMOTE'
    grep -q service-cloud-test.insta360.com /etc/dnsmasq.conf || echo "address=/service-cloud-test.insta360.com/$PROBE_IP" >> /etc/dnsmasq.conf
    /etc/init.d/dnsmasq restart >/dev/null 2>&1
    pkill -f "tcpdump -i br-lan -w $CAP" 2>/dev/null || true
    rm -f "$CAP"
    (setsid nohup tcpdump -i br-lan -w "$CAP" -s 0 "$FILTER" >/tmp/probe443.out 2>&1 &)
    sleep 1; grep insta360 /etc/dnsmasq.conf; pgrep -f "tcpdump.*$CAP" >/dev/null && echo 'capture started'
REMOTE
}

hijack_off() {
  ssh ${SSH_OPTS:-} "$R" 'pkill -f "tcpdump -i br-lan -w /tmp/probe443.pcap" 2>/dev/null; sed -i "/service-cloud-test.insta360.com/d" /etc/dnsmasq.conf; /etc/init.d/dnsmasq restart >/dev/null 2>&1; echo "hijack lines left: $(grep -c insta360 /etc/dnsmasq.conf)"'
}

pull() { scp ${SSH_OPTS:-} "$R:$CAP" ./probe443.pcap && ls -la ./probe443.pcap; }

case "${1:-}" in
  on) hijack_on ;;
  off) hijack_off ;;
  pull) pull ;;
  *) echo "usage: $0 on|off|pull"; exit 1 ;;
esac

