import os

# --- SCALABILITY CONFIGURATION ---
# If we put 'simple', create a diamond of 4 (H1->S1->[S2/S3]->S4->H2).
# If we put 'extended', create a double diamond of 6 switches (H1->S1->[S2/S3]->S4->[S5/S6]->S7->H2).
MODE = 'extended' 

lab_conf = []
startups = {}

# Topology definition
if MODE == 'simple':
    switches = ['s1', 's2', 's3', 's4']
    # DIAMOND TOPOLOGY
    links = [('h1','s1','A'), ('s1','s2','B'), ('s1','s3','C'), 
             ('s2','s4','D'), ('s3','s4','E'), ('s4','h2','F')]
elif MODE == 'extended':
    switches = ['s1', 's2', 's3', 's4', 's5', 's6', 's7']
    # DOUBLE DIAMOND TOPOLOGY
    links = [
        ('h1', 's1', 'A'),
        ('s1', 's2', 'B'), ('s1', 's3', 'C'), # First Diamond split
        ('s2', 's4', 'D'), ('s3', 's4', 'E'), # First Diamond join
        ('s4', 's5', 'F'), ('s4', 's6', 'G'), # Second Diamond split
        ('s5', 's7', 'H'), ('s6', 's7', 'I'), # Second Diamond join
        ('s7', 'h2', 'J')
    ]

hosts = ['h1', 'h2', 'c0']
all_nodes = switches + hosts

# Initialize structures
for node in all_nodes:
    startups[node] = []
    lab_conf.append(f"{node}[image]=kathara/sdn")

# --- GENERATE LAB.CONF ---
# Automatic asignation of interfaces
ifaces = {node: 0 for node in all_nodes}

for (node1, node2, domain) in links:
    eth1 = ifaces[node1]
    eth2 = ifaces[node2]
    lab_conf.append(f"{node1}[{eth1}]={domain}")
    lab_conf.append(f"{node2}[{eth2}]={domain}")
    ifaces[node1] += 1
    ifaces[node2] += 1

# Mgmt Conection (Controller)
# All the switches conected to the M domain with the controller
lab_conf.append("c0[0]=M")
for sw in switches:
    eth = ifaces[sw]
    lab_conf.append(f"{sw}[{eth}]=M")
    ifaces[sw] += 1

# --- GENERATE STARTUPS ---
# 1. Hosts Configuration
# H1
startups['h1'].append("ip address add 10.0.0.1/24 dev eth0")
startups['h1'].append("ip route add default via 10.0.0.254 dev eth0") 
# H2
startups['h2'].append("ip address add 10.0.0.2/24 dev eth0")
startups['h2'].append("ip route add default via 10.0.0.254 dev eth0") 

# 2. Switches Configuration
i = 1
for sw in switches:
    mgmt_eth = ifaces[sw] - 1 # The last interface is the management one
    dpid = "{:016x}".format(i)
    
    cmds = [
        f"ip address add 192.168.0.{10+i}/24 dev eth{mgmt_eth}", # IP Mgmt
        "/usr/share/openvswitch/scripts/ovs-ctl start", # Start OVS
        "ovs-vsctl add-br br0", # Create OVS bridge
        f"ovs-vsctl set bridge br0 other-config:datapath-id={dpid}", # Set DPID
        "ovs-vsctl set-controller br0 tcp:192.168.0.10:6653", # Set controller (C0)
        "ovs-vsctl set-fail-mode br0 secure" # Set fail mode to secure (drop packets if controller is unreachable)
    ]
    
    # Add data ports to the bridge (all of them but the last which is mgmt)
    for eth in range(mgmt_eth):
        cmds.append(f"ovs-vsctl add-port br0 eth{eth}") # Add port to OVS
        cmds.append(f"ifconfig eth{eth} up") # Make sure the port is up
        # S3 y S6 are RADIO -> 5 Mbps. The rest is FIBER -> 10 Mbps.
        bw = "5mbit" if sw in ['s3', 's6'] else "10mbit"
        # Limit rate and burst
        cmds.append(f"tc qdisc add dev eth{eth} root tbf rate {bw} burst 10k latency 50ms")
    
    startups[sw].extend(cmds)
    i += 1

# 3. Controller Configuration (C0)
startups['c0'].append("ip address add 192.168.0.10/24 dev eth0") # IP Mgmt
startups['c0'].append("/etc/init.d/ssh start") # Start SSH server for remote access if needed
# Install eventlet forcing compatibility with the system
startups['c0'].append("echo 'Applying dependencies patch...'")
startups['c0'].append("pip install ryu --break-system-packages")
startups['c0'].append("pip install /shared/eventlet-0.33.3-py2.py3-none-any.whl --break-system-packages")
# Install networkx if available
startups['c0'].append("pip install /shared/networkx*.whl --break-system-packages || true")
# Apply patches for compatibility with Python 3.11 and latest dependencies (eventlet, ryu, dnspython)
startups['c0'].append("sed -i 's/collections.MutableMapping/collections.abc.MutableMapping/' /usr/local/lib/python3.11/dist-packages/dns/namedict.py")
startups['c0'].append("sed -i \"s/from eventlet.wsgi import ALREADY_HANDLED/ALREADY_HANDLED = []/\" /usr/local/lib/python3.11/dist-packages/ryu/app/wsgi.py")

# ---  WRITE FILES ---
with open("lab.conf", "w") as f:
    f.write("\n".join(lab_conf))

for node, lines in startups.items():
    with open(f"{node}.startup", "w") as f:
        f.write("#!/bin/bash\n")
        f.write("\n".join(lines))

print(f"Laboratory generated in mode: {MODE}")
print("Execute 'kathara lstart' to start the lab.")