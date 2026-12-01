#!/bin/bash
# Persist the fake-cloud redirect on an OpenWrt/fw4 router (verified on an OpenWrt 23.05 based system).
#
# What it does on the router:
#   1. adds a second LAN address ALIAS_IP on the LAN bridge (uci network.ap2alias, in the lan zone)
#   2. writes /etc/nftables.d/20-ap2cloud.nft: ALIAS_IP:443 -> BACKEND_IP:BACKEND_PORT (DNAT + SNAT)
#   3. points the camera's cloud hostname and your certificate hostname at ALIAS_IP (dnsmasq address=)
#   4. reloads network / firewall / dnsmasq and verifies the answer
#
# Configure via environment variables (defaults in brackets):
#   ROUTER_SSH    ssh target of the router            [root@192.168.1.1]
#   LAN_IFACE     bridge/interface of your LAN        [br-lan]
#   ALIAS_IP      free address on the LAN             [192.168.1.251]
#   BACKEND_IP    host running fake_cloud.py          [192.168.1.10]
#   BACKEND_PORT  https_port from config.json        [8443]
#   CERT_DOMAIN   hostname on your certificate       [] (required)
#   CLOUD_DOMAIN  hostname the camera calls          [service-cloud-test.insta360.com]
# Run it from a LAN machine: ROUTER_SSH=root@192.168.1.1 CERT_DOMAIN=cam.example.com BACKEND_IP=192.168.1.10 ./router_setup.sh
set -eu
ROUTER_SSH=${ROUTER_SSH:-root@192.168.1.1}
LAN_IFACE=${LAN_IFACE:-br-lan}
ALIAS_IP=${ALIAS_IP:-192.168.1.251}
BACKEND_IP=${BACKEND_IP:?set BACKEND_IP}
BACKEND_PORT=${BACKEND_PORT:-8443}
CERT_DOMAIN=${CERT_DOMAIN:?set CERT_DOMAIN (hostname on your certificate)}
CLOUD_DOMAIN=${CLOUD_DOMAIN:-service-cloud-test.insta360.com}

# ssh options: add -o StrictHostKeyChecking=no or use an SSH key; do not put passwords in this script.
ssh ${SSH_OPTS:-} "$ROUTER_SSH" LAN_IFACE="$LAN_IFACE" ALIAS_IP="$ALIAS_IP" BACKEND_IP="$BACKEND_IP" BACKEND_PORT="$BACKEND_PORT" CERT_DOMAIN="$CERT_DOMAIN" CLOUD_DOMAIN="$CLOUD_DOMAIN" 'sh -s' <<'REMOTE'
set -e
NETMASK=$(ip -4 addr show dev "$LAN_IFACE" | awk '/inet /{print $2}' | head -1 | cut -d/ -f2)
case "$NETMASK" in 8) NM=255.0.0.0;; 16) NM=255.255.0.0;; *) NM=255.255.255.0;; esac

# 1. alias address on the LAN bridge, member of the lan firewall zone
uci -q batch <<UCI
set network.ap2alias=interface
set network.ap2alias.device="$LAN_IFACE"
set network.ap2alias.proto='static'
set network.ap2alias.ipaddr="$ALIAS_IP"
set network.ap2alias.netmask="$NM"
set network.ap2alias.defaultroute='0'
UCI
ZONE=$(uci show firewall | sed -n "s/^firewall\.\(.*\)\.name='lan'$/\1/p" | head -1)
[ -n "$ZONE" ] || { echo "no lan firewall zone found"; exit 1; }
uci -q show firewall.$ZONE.network | grep -q ap2alias || uci add_list firewall.$ZONE.network='ap2alias'

# 2. nftables redirect (fw4 includes /etc/nftables.d/*.nft inside table inet fw4)
mkdir -p /etc/nftables.d
sed -e "s/ALIAS_IP/$ALIAS_IP/g" -e "s/BACKEND_IP/$BACKEND_IP/g" -e "s/BACKEND_PORT/$BACKEND_PORT/g" -e "s/br-lan/$LAN_IFACE/g" > /etc/nftables.d/20-ap2cloud.nft <<'NFT'
chain dstnat {
    iifname "br-lan" ip daddr ALIAS_IP tcp dport 443 dnat ip to BACKEND_IP:BACKEND_PORT
}
chain srcnat {
    oifname "br-lan" ip daddr BACKEND_IP tcp dport BACKEND_PORT snat ip to ALIAS_IP
}
NFT

# 3. DNS: both names the camera will use -> ALIAS_IP
uci -q show dhcp | grep -q "address='/\$CLOUD_DOMAIN/" || uci add_list dhcp.@dnsmasq[0].address="/$CLOUD_DOMAIN/$ALIAS_IP"
uci -q show dhcp | grep -q "address='/\$CERT_DOMAIN/" || uci add_list dhcp.@dnsmasq[0].address="/$CERT_DOMAIN/$ALIAS_IP"
uci commit network
uci commit firewall
uci commit dhcp

# 4. apply + verify
/etc/init.d/network reload
/etc/init.d/firewall reload
/etc/init.d/dnsmasq restart
sleep 2
echo "alias: $(ip -4 addr show dev "$LAN_IFACE" | grep -c "$ALIAS_IP")"
echo "nft: $(nft list chain inet fw4 dstnat | grep -c "$ALIAS_IP") dstnat rule(s)"
echo "dns: $(nslookup "$CLOUD_DOMAIN" 127.0.0.1 | awk '/^Address /{print $2}' | tail -1)"
REMOTE
echo
echo "Now test from any LAN host (expect a JSON 404 from the fake cloud):"
echo "  curl -sk --resolve $CLOUD_DOMAIN:443:$ALIAS_IP https://$CLOUD_DOMAIN/cloud/service/camera/upload/config"

