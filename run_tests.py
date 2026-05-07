#!/usr/bin/env python3
"""Run all test plan steps: ping, iperf, flow dump, traceroute."""

import os
import time
from mininet.net import Mininet
from mininet.node import RemoteController, OVSKernelSwitch
from mininet.link import TCLink
from mininet.log import setLogLevel, info
from topo import CustomTopo


def wait_for_controller(net, host_a, host_b, timeout=30, interval=2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        loss = net.ping([host_a, host_b], timeout=1)
        if loss == 0.0:
            return True
        info(f'  Controller not ready yet (loss={loss}%), retrying...\n')
        time.sleep(interval)
    return False


def run():
    setLogLevel('info')

    net = Mininet(
        topo=CustomTopo(),
        controller=RemoteController('c0', ip='127.0.0.1', port=6633),
        switch=OVSKernelSwitch,
        link=TCLink,
        autoSetMacs=True,
    )
    net.start()

    try:
        h1, h2 = net.get('h1', 'h2')
        info('\n=== Waiting for controller to discover topology ===\n')
        ready = wait_for_controller(net, h1, h2, timeout=30, interval=2)
        if not ready:
            info('ERROR: controller did not become ready within 30s — aborting.\n')
            return

        # Test 1: ping all hosts
        info('\n=== Test 1: Ping All ===\n')
        result = net.pingAll()
        info(f'Packet loss: {result}%\n')

        info('\n=== Priming routes h2 -> h1 ===\n')
        h2.cmd('ping -c2 -W1 10.0.0.1')
        time.sleep(1)

        info('\n=== Test 2: iPerf Throughput (h1 -> h2) ===\n')
        h2.cmd('iperf -s -p 5001 &')
        time.sleep(1)
        h1.cmdPrint('iperf -c 10.0.0.2 -p 5001 -t 5')
        h2.cmd('kill %iperf')

        # Test 3: flow rules installed on each switch
        info('\n=== Test 3: Flow Rules Per Switch ===\n')
        for sw in ['s1', 's2', 's3']:
            info(f'\n--- {sw} ---\n')
            os.system(f'ovs-ofctl dump-flows {sw}')

        time.sleep(2)

        # Test 4: path verification
        info('\n=== Test 4: Path Verification (traceroute h1 -> h2) ===\n')
        h1.cmdPrint('traceroute -n 10.0.0.2')

    finally:
        net.stop()


if __name__ == '__main__':
    run()
