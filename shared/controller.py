from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER
from ryu.controller.handler import set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types, ipv4, tcp, udp, icmp, arp
from ryu.topology import event
from ryu.topology.api import get_switch, get_link
import networkx as nx
import time

# Variable to enable/disable admission control logic. If False, the controller will not chack bandwidth constraints.
ADMISSION_CONTROL_ENABLED = True 

# Demand simulated by flow (Mbps)
FLOW_DEMAND = {
    'TCP': 4.0,   # Netcat/Iperf
    'UDP': 0.5,   # Streaming UDP
    'ICMP': 0.1   # Pings
}

# --- PHYSICAL LAYER SIMULATON ---
INFRASTRUCTURE_DB = {
    # --- DIAMOND 1 ---
    (1, 2): {'type': 'FIBER', 'bw_cost': 1, 'lat_cost': 50, 'capacity': 10},
    (2, 4): {'type': 'FIBER', 'bw_cost': 1, 'lat_cost': 50, 'capacity': 10},
    (1, 3): {'type': 'RADIO', 'bw_cost': 100, 'lat_cost': 1, 'capacity': 5},
    (3, 4): {'type': 'RADIO', 'bw_cost': 100, 'lat_cost': 1, 'capacity': 5},
    
    # --- DIAMOND 2 ---
    (4, 5): {'type': 'FIBER', 'bw_cost': 1, 'lat_cost': 50, 'capacity': 10},
    (5, 7): {'type': 'FIBER', 'bw_cost': 1, 'lat_cost': 50, 'capacity': 10},
    (4, 6): {'type': 'RADIO', 'bw_cost': 100, 'lat_cost': 1, 'capacity': 5},
    (6, 7): {'type': 'RADIO', 'bw_cost': 100, 'lat_cost': 1, 'capacity': 5},
}

class SmartSlicingController(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(SmartSlicingController, self).__init__(*args, **kwargs) # Initialize the RyuApp
        self.net = nx.DiGraph() # Graph directed because we want to differentiate direction of links for port numbers and costs
        self.hosts = {} # Key: MAC address, Value: (dpid, port)
        self.inter_switch_ports = set() # To differentiate host ports from inter-switch ports
        self.arp_history = {} # To avoid ARP floods: Key: (src_mac, dpid, ethertype), Value: timestamp of last seen
        self.link_usage = {} # Key: (src_dpid, dst_dpid), Value: current bandwidth used in Mbps

    # --- 1. TOPOLOGY DISCOVERY ---
    @set_ev_cls([event.EventSwitchEnter, event.EventLinkAdd])
    def get_topology_data(self, ev):
        # 1. Add Switches
        switch_list = get_switch(self, None)
        switches = [s.dp.id for s in switch_list]
        self.net.add_nodes_from(switches)
        
        # 2. Add Links consulting the "Infrastructure Database"
        links_list = get_link(self, None)
        for link in links_list:
            src = link.src.dpid
            dst = link.dst.dpid
            
            # Look if the link has defined properties in our INFRASTRUCTURE DB
            link_props = INFRASTRUCTURE_DB.get((src, dst)) or INFRASTRUCTURE_DB.get((dst, src))
            
            if link_props:
                w_bw = link_props['bw_cost']
                w_lat = link_props['lat_cost']
                l_type = link_props['type']
            else:
                # If it is an unknown link (e.g. connection to Host), default values
                w_bw = 10
                w_lat = 10
                l_type = "DEFAULT"

            # Add edges in both directions with the same cost (assuming symmetric links) but keeping port info for each direction
            self.net.add_edge(src, dst, port=link.src.port_no, bw_cost=w_bw, lat_cost=w_lat, link_type=l_type)
            self.net.add_edge(dst, src, port=link.dst.port_no, bw_cost=w_bw, lat_cost=w_lat, link_type=l_type)
            
            self.inter_switch_ports.add((src, link.src.port_no))
            self.inter_switch_ports.add((dst, link.dst.port_no))

    # --- 2. INITIAL CONFIGURATION ---
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        datapath = ev.msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofproto.OFPP_CONTROLLER, ofproto.OFPCML_NO_BUFFER)]
        self.add_flow(datapath, 0, match, actions)

    def add_flow(self, datapath, priority, match, actions, buffer_id=None):
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        inst = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]
        if buffer_id:
            mod = parser.OFPFlowMod(datapath=datapath, buffer_id=buffer_id, priority=priority, match=match, instructions=inst)
        else:
            mod = parser.OFPFlowMod(datapath=datapath, priority=priority, match=match, instructions=inst)
        datapath.send_msg(mod)

    # --- 3. LOGIC OF ROUTING ---
    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _packet_in_handler(self, ev):
        msg = ev.msg
        datapath = msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        in_port = msg.match['in_port']
        dpid = datapath.id 

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocols(ethernet.ethernet)[0]
        
        if eth.ethertype == ether_types.ETH_TYPE_LLDP or eth.ethertype == ether_types.ETH_TYPE_IPV6:
            return

        src = eth.src
        dst = eth.dst

        # --- A. LEARNING ---
        if src not in self.hosts:
            if (dpid, in_port) not in self.inter_switch_ports:
                self.hosts[src] = (dpid, in_port)

        # --- B. ARP HANDLING ---
        if dst == 'ff:ff:ff:ff:ff:ff' or dst not in self.hosts:
            packet_signature = (src, dpid, eth.ethertype)
            # If the packet has been seen...
            if packet_signature in self.arp_history:
                # ... and it was in the last 2 seconds, ignore to avoid ARP flood
                if time.time() - self.arp_history[packet_signature] < 2:
                    return
            # If it is a new ARP or it was seen more than 2 seconds ago, flood and update history
            self.arp_history[packet_signature] = time.time()
            actions = [parser.OFPActionOutput(ofproto.OFPP_FLOOD)]
            out = parser.OFPPacketOut(datapath=datapath, buffer_id=msg.buffer_id, in_port=in_port, actions=actions, data=msg.data)
            datapath.send_msg(out)
            return

        # --- C. SLICING & ADMISSION CONTROL ---
        dst_dpid, dst_port = self.hosts[dst]
        
        pkt_tcp = pkt.get_protocol(tcp.tcp)
        pkt_udp = pkt.get_protocol(udp.udp)
        pkt_icmp = pkt.get_protocol(icmp.icmp)

        weight_metric = None 
        slice_desc = "Standard"
        ip_proto = None
        required_bw = 0.0
        
        # Flag: Is it a new packet that needs to reserve resources?
        needs_reservation = False

        l4_src = None # Variable to save the original source port (TCP or UDP)
        if pkt_tcp:
            weight_metric = 'bw_cost'
            slice_desc = "TCP (High Bandwidth)"
            ip_proto = 6
            required_bw = FLOW_DEMAND['TCP']
            l4_src = pkt_tcp.src_port
            # Only reserve if it is a new TCP flow (SYN and not ACK), otherwise it is an existing flow that has already been accepted.
            if (pkt_tcp.bits & tcp.TCP_SYN) and not (pkt_tcp.bits & tcp.TCP_ACK):
                needs_reservation = True
                
        elif pkt_udp:
            weight_metric = 'lat_cost'
            slice_desc = "UDP (Low Latency)"
            ip_proto = 17
            required_bw = FLOW_DEMAND['UDP']
            l4_src = pkt_udp.src_port
            needs_reservation = True 
            
        elif pkt_icmp:
            weight_metric = 'lat_cost'
            slice_desc = "ICMP"
            ip_proto = 1
            required_bw = FLOW_DEMAND['ICMP']
            needs_reservation = True

        try:
            # 1. CALCULATE ROUTE using Dijkstra with the appropriate metric (if defined, otherwise default to hop count)
            if weight_metric:
                path = nx.shortest_path(self.net, dpid, dst_dpid, weight=weight_metric)
            else:
                path = nx.shortest_path(self.net, dpid, dst_dpid)

            # 2. ADMISSION CONTROL (If it is activated and is an IP packet that requires reservation)
            if ADMISSION_CONTROL_ENABLED and ip_proto and needs_reservation:
                is_ingress_switch = False
                # Check if the current switch is the ingress one for this flow (where we should apply the reservation). If not, it means that the flow has already been accepted in a previous hop and we can skip the admission control
                if src in self.hosts:
                    ingress_dpid, _ = self.hosts[src]
                    if dpid == ingress_dpid:
                        is_ingress_switch = True
                if is_ingress_switch:
                    can_allocate = True
                    fail_reason = ""
                    
                    # Check capacity throughout all the path
                    for i in range(len(path)-1):
                        u, v = path[i], path[i+1]
                        
                        # Get the real capacity from de DB (or default 1000)
                        link_info = INFRASTRUCTURE_DB.get((u, v)) or INFRASTRUCTURE_DB.get((v, u))
                        capacity = link_info['capacity'] if link_info else 1000
                        
                        # Get current usage (default 0)
                        used = self.link_usage.get((u, v), 0.0)
                        
                        if used + required_bw > capacity:
                            can_allocate = False
                            fail_reason = f"Link S{u}->S{v} is FULL ({used}/{capacity} Mbps)"
                            break
                
                    if can_allocate:
                        # Reserve (Sum to current usage)
                        for i in range(len(path)-1):
                            u, v = path[i], path[i+1]
                            if (u,v) not in self.link_usage: self.link_usage[(u,v)] = 0.0
                            if (v,u) not in self.link_usage: self.link_usage[(v,u)] = 0.0
                            self.link_usage[(u,v)] += required_bw
                            self.link_usage[(v,u)] += required_bw # Bidirectional reservation for simplicity
                            
                        print(f"[ACCEPTED] {slice_desc} Path: {path}. Reserved {required_bw} Mbps.")
                    else:
                        # DENY Request
                        print(f"[ERROR] Request DENIED for {slice_desc}. {fail_reason}")
                        return # DROP THE PACKET
                else:
                    # If it is not the ingress switch but it is an IP packet that requires reservation, it means that the flow has already been accepted.
                    pass
                    print(f"[DEBUG] Forwarding existing flow via S{dpid}")

            
            # If the admission control is not activated or does not require reservation (intermediate packets), only log
            elif ip_proto and needs_reservation:
                print(f"[FORWARD] {slice_desc} Path: {path} (No Admission Control)")

        except nx.NetworkXNoPath:
            print(f"[ERROR] No path found for {slice_desc} from S{dpid} to S{dst_dpid}")
            return

        # 3. INSTALL RULES
        # If we get here, it means that the packet was accepted (or did not require reservation).
        next_dpid = path[1] if len(path) > 1 else None
        if next_dpid:
            out_port = self.net[dpid][next_dpid]['port']
        else:
            out_port = dst_port

        actions = [parser.OFPActionOutput(out_port)]

        # Install flow with higher priority for the specific traffic (matching IP protocol) to avoid re-processing in the future
        if ip_proto:
            # If we have L4 info (TCP/UDP), we can create a more specific match to avoid affecting other flows of the same type.
            if l4_src:
                if ip_proto == 6: # TCP
                    match = parser.OFPMatch(in_port=in_port, eth_dst=dst, eth_src=src, eth_type=0x0800, ip_proto=ip_proto, tcp_src=l4_src)
                elif ip_proto == 17: # UDP
                    match = parser.OFPMatch(in_port=in_port, eth_dst=dst, eth_src=src, eth_type=0x0800, ip_proto=ip_proto, udp_src=l4_src)
            else:
                # Fallback for ICMP or others
                match = parser.OFPMatch(in_port=in_port, eth_dst=dst, eth_src=src, eth_type=0x0800, ip_proto=ip_proto)
                
            self.add_flow(datapath, 1, match, actions, msg.buffer_id)
        
        if msg.buffer_id == ofproto.OFP_NO_BUFFER:
            out = parser.OFPPacketOut(datapath=datapath, buffer_id=msg.buffer_id, in_port=in_port, actions=actions, data=msg.data)
            datapath.send_msg(out)