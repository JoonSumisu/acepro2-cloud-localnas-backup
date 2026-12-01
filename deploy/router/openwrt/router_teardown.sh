#!/bin/bash
# Remove everything router_setup.sh added (keeps your other configuration).
#   ROUTER_SSH=root@192.168.1.1 ./router_teardown.sh
set -u
ssh ${SSH_OPTS:-} "${ROUTER_SSH:-root@192.168.1.1}" 'sh -s' <<'REMOTE'
ALIAS=$(uci -q get network.ap2alias.ipaddr)
for a in $(uci -q show dhcp | sed -n "s/^dhcp\.@dnsmasq\[0\]\.address='\/[^/]*\/\(.*\)'$/\1/p"); do
  [ "$a" = "$ALIAS" ] && uci del_list dhcp.@dnsmasq[0].address="$a" 2>/dev/null
done
rm -f /etc/nftables.d/20-ap2cloud.nft
ZONE=$(uci show firewall | sed -n "s/^firewall\.\(.*\)\.name='lan'$/\1/p" | head -1)
[ -n "$ZONE" ] && uci -q del_list firewall.$ZONE.network='ap2alias'
uci -q delete network.ap2alias
uci commit network; uci commit firewall; uci commit dhcp
/etc/init.d/network reload; /etc/init.d/firewall reload; /etc/init.d/dnsmasq restart
echo "removed alias $ALIAS"
REMOTE

