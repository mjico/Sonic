#!/bin/bash
for ns in sw peer; do
  echo "== $ns"
  ip netns exec "$ns" ip -s link
done
echo "== lacp dump sw"
ip netns exec sw teamdctl PortChannel0001 state dump
