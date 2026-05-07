from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import MAIN_DISPATCHER, CONFIG_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet
from ryu.topology import event
from ryu.topology.api import get_switch, get_link
import networkx as nx

LLDP_ETH_TYPE = 0x88cc


def sw(dpid):
    return ('sw', dpid)

class DynamicRouting(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(DynamicRouting, self).__init__(*args, **kwargs)
        self.net = nx.DiGraph()
        self.datapaths = {}

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        dp = ev.msg.datapath
        self.datapaths[dp.id] = dp
        parser = dp.ofproto_parser
        ofproto = dp.ofproto
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofproto.OFPP_CONTROLLER,
                                          ofproto.OFPCML_NO_BUFFER)]
        self.add_flow(dp, 0, match, actions)

    def add_flow(self, dp, priority, match, actions):
        parser = dp.ofproto_parser
        ofproto = dp.ofproto
        inst = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]
        mod = parser.OFPFlowMod(
            datapath=dp,
            priority=priority,
            match=match,
            instructions=inst,
            buffer_id=ofproto.OFP_NO_BUFFER,
        )
        dp.send_msg(mod)

    def _rebuild_switch_graph(self):
        switch_list = get_switch(self, None)
        switch_nodes = {sw(s.dp.id) for s in switch_list}

        for node in list(self.net.nodes):
            if isinstance(node, tuple) and node not in switch_nodes:
                self.net.remove_node(node)

        self.net.add_nodes_from(switch_nodes)

        for u, v in list(self.net.edges):
            if isinstance(u, tuple) and isinstance(v, tuple):
                self.net.remove_edge(u, v)

        links = get_link(self, None)
        for link in links:
            self.net.add_edge(sw(link.src.dpid), sw(link.dst.dpid), port=link.src.port_no)
            self.net.add_edge(sw(link.dst.dpid), sw(link.src.dpid), port=link.dst.port_no)

        self.logger.info('[TOPO] switch_nodes=%s links=%s all_edges=%s',
                         switch_nodes,
                         [(l.src.dpid, l.dst.dpid) for l in links],
                         list(self.net.edges(data='port')))

    @set_ev_cls(event.EventSwitchEnter)
    def switch_enter_handler(self, ev):
        self._rebuild_switch_graph()

    @set_ev_cls(event.EventSwitchLeave)
    def switch_leave_handler(self, ev):
        self.datapaths.pop(ev.switch.dp.id, None)
        self._rebuild_switch_graph()

    @set_ev_cls(event.EventLinkAdd)
    def link_add_handler(self, ev):
        self._rebuild_switch_graph()

    @set_ev_cls(event.EventLinkDelete)
    def link_delete_handler(self, ev):
        self._rebuild_switch_graph()

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def packet_in_handler(self, ev):
        msg = ev.msg
        dp = msg.datapath
        parser = dp.ofproto_parser
        ofproto = dp.ofproto

        in_port = msg.match['in_port']
        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)
        if eth is None:
            return

        if eth.ethertype == LLDP_ETH_TYPE:
            return

        src = eth.src
        dst = eth.dst
        dpid = sw(dp.id)

        self.net.add_node(src)
        self.net.add_edge(dpid, src, port=in_port)
        self.net.add_edge(src, dpid)

        self.logger.info('[PKT] dpid=%s in_port=%s src=%s dst=%s nodes=%s',
                         dpid, in_port, src, dst, list(self.net.nodes))

        if dst in self.net and nx.has_path(self.net, src, dst):
            computed_path = nx.shortest_path(self.net, src, dst)
            self.logger.info('[PATH] %s -> %s : %s', src, dst, computed_path)
            if dpid in computed_path:
                next_hop = computed_path[computed_path.index(dpid) + 1]
                out_port = self.net[dpid][next_hop]['port']
                self.logger.info('[ROUTE] dpid=%s next_hop=%s out_port=%s installing_flow=True',
                                 dpid, next_hop, out_port)
            else:
                self.logger.warning('[MISS] dpid=%s not found in path=%s FLOOD',
                                    dpid, computed_path)
                out_port = ofproto.OFPP_ALL
        else:
            self.logger.warning('[UNKNOWN] dst=%s in_graph=%s FLOOD',
                                dst, dst in self.net)
            out_port = ofproto.OFPP_ALL

        actions = [parser.OFPActionOutput(out_port)]

        if out_port != ofproto.OFPP_ALL:
            match = parser.OFPMatch(in_port=in_port, eth_dst=dst)
            self.add_flow(dp, 1, match, actions)

        data = msg.data if msg.buffer_id == ofproto.OFP_NO_BUFFER else None
        out = parser.OFPPacketOut(
            datapath=dp,
            buffer_id=msg.buffer_id,
            in_port=in_port,
            actions=actions,
            data=data,
        )
        dp.send_msg(out)
