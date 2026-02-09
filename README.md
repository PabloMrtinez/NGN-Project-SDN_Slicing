SDN NETWORK SLICING AND ADMISSION CONTROL

# PROJECT OVERVIEW
This project implements a Software Defined Network (SDN) using the Ryu controller and Kathara network emulator. It demonstrates advanced networking concepts required for Next Generation Networks (NGN):

1. Dynamic Topology Discovery: Automatic detection of switches and links (LLDP).
2. Smart Traffic Slicing:
     TCP Traffic: Routed via high-bandwidth fiber links (High Cost, High Capacity).
     UDP/ICMP Traffic: Routed via low-latency radio links (Low Cost, Low Capacity).
3. Admission Control (QoS):
    The controller monitors link usage in real-time.
    New flows are rejected if the path does not have enough residual bandwidth.
    Prevents network saturation and guarantees Quality of Service for established flows.
----------------------------------------------------------------------------------------------------
# ARCHITECTURE AND TOPOLOGY
The network is generated programmatically using create_topology.py. We use an Extended Double Diamond topology to demonstrate routing across multiple hops.

Physical Constraints Simulated:
    FIBER Links (Top Path): 10 Mbps Capacity, 50ms Latency.
    RADIO Links (Bottom Path): 5 Mbps Capacity, 1ms Latency.

       [Fiber: 10Mbps, 50ms]           [Fiber: 10Mbps, 50ms]
      /---------------------\         /---------------------\
    S2                       S4 --- S5                       S7
   /  \                     /  \   /  \                     /  \
 H1 -- S1                     \ /     \ /                     -- H2
   \  /                     \  /   \  /                     \  /
    S3                       S4 --- S6                       S7
      \---------------------/         \---------------------/
       [Radio: 5Mbps, 1ms]             [Radio: 5Mbps, 1ms]
----------------------------------------------------------------------------------------------------
# FILE STRUCTURE
The project is organized as follows. ensure controller.py and dependencies are inside the shared directory.

├── create_topology.py      # Script to generate lab.conf and startups
├── README.md               # Project documentation
├── shared/                 # Shared folder (Mounted to /shared inside containers)
│   ├── controller.py       # The SDN Application (Ryu Logic)
│   ├── eventlet-*.whl      # Python dependency
│   └── networkx-*.whl      # Python dependency
├── lab.conf                # (Generated) Kathara topology file
└── *.startup               # (Generated) Configuration scripts
----------------------------------------------------------------------------------------------------
# STEP-BY-STEP SETUP
1. Prerequisites
    Kathara Network Emulator
    Docker
    Python 3 (with ryu and networkx)

2. Generate the Laboratory
We use a Python script to generate the lab.conf and startup scripts automatically. This ensures the topology is consistent and scalable.
# 1. Open the generator script
# Ensure MODE = 'extended' inside create_topology.py
# 2. Run the generator
python3 create_topology.py

3. Start the Network
kathara lstart
Note: This will start the topology selected in create_topology.py.

4. Start the SDN Controller
Open the terminal for c0 and run:
# Inside c0 terminal
ryu-manager --observe-links /shared/controller.py

Wait 5-10 seconds.
----------------------------------------------------------------------------------------------------
# DEMO SCENARIOS
    Preparation (Do this before starting)
Ensure the environment is clean and the controller is running.
1.	Terminal 1 (Controller - c0):
ryu-manager --observe-links /shared/controller.py

2.	Terminal 2 (Server - h2):
iperf3 -s

3.	Terminal 3 (Client - h1):
This is where you will run all commands.
________________________________________
    Test 1: Traffic Slicing (Routing)
Goal: Verify that different protocols automatically take different physical paths based on their needs.
A. Check Low Latency Slice (ICMP & UDP)
This slice uses the Radio Path (Bottom: S1 -> S3 -> S4 -> S6 -> S7).
1. Run Ping (ICMP):
ping -c 2 10.0.0.2
Expected Log (c0): [ACCEPTED] ICMP Path: [1, 3, 4, 6, 7]

2. Run Video Stream Simulation (UDP):
Note: We limit bandwidth to 0.4M to fit within the slice without saturation.
iperf3 -c 10.0.0.2 -u -b 0.4M -t 5
Expected Log (c0): [ACCEPTED] UDP (Low Latency) Path: [1, 3, 4, 6, 7]
B. Check High Bandwidth Slice (TCP)
This slice uses the Fiber Path (Top: S1 -> S2 -> S4 -> S5 -> S7).

3. Run File Transfer (TCP):
iperf3 -c 10.0.0.2 -t 5
Expected Log (c0): [ACCEPTED] TCP (High Bandwidth) Path: [1, 2, 4, 5, 7]
________________________________________
    Test 2: Admission Control (Security Demo)
Goal: Demonstrate that the controller blocks new flows when the network is full to protect Quality of Service (QoS).
The Scenario:
•	Link Capacity: 10 Mbps (Fiber).
•	Flow Demand: 4 Mbps per user.
•	Limit: 2 Users (8 Mbps) are fine. 3 Users (12 Mbps) will overflow.
Procedure (Run these fast in h1):
1. Start User A (Background):
iperf3 -c 10.0.0.2 -t 20 &
Log: [ACCEPTED] ... Reserved 4.0 Mbps

2. Start User B (Background):
iperf3 -c 10.0.0.2 -t 20 &
Log: [ACCEPTED] ... Reserved 4.0 Mbps (Total: 8.0/10)

3. Start User C (The Intruder):
Try to connect while A and B are still running.
iperf3 -c 10.0.0.2 -t 5
EXPECTED ERROR (c0):
[ERROR] Request DENIED for TCP. Link S1->S2 is FULL (8.0/10 Mbps)
Result: The third iperf will fail to connect or show a timeout, proving the network is protected.

# TROUBLESHOOTING
Issue: "Destination Host Unreachable".
    Solution: Wait 5 seconds for ARP and Topology discovery. Try pinging again. The controller needs to learn where h2 is attached before it can route packets.

Issue: Traffic goes through the wrong path.
    Solution: Ensure ADMISSION_CONTROL_ENABLED = True in controller.py and restart the Ryu controller.