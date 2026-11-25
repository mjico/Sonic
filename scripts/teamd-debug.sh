#!/bin/bash
set -x
ip netns exec sw timeout 3 teamd -g -l stderr -t PortChannel0001 -c '{"device":"PortChannel0001","runner":{"name":"lacp","active":true,"fast_rate":true}}' || true
echo EXIT:$?
