import json
import threading
import unittest
import urllib.error
import urllib.request

from adapter import (
    EXPORT_TIMEOUT, HORIZON, MAX_CLIENTS, MAX_RECORDS, RETENTION, SETTLE,
    Aggregator, apply_metrics, make_server, metric_sums, poll_metrics,
)


MAP = {"wan": 2, "vlans": {"1": 11, "100": 100, "200": 200, "300": 300, "400": 400}}
NOW = 1_800_000_000
# A flow that ends SETTLE + 30 s before the query time lies fully in the settled window.
QUERY = NOW + SETTLE + 30
START_AT = NOW - 1000


def flow(ingress, egress, src, dst, count=7_500_000, sequence=1, **extra):
    """A 30 s flow that ends at NOW. 7.5 MB in 30 s is 2 Mbit/s over the flow, 1 Mbit/s over 60 s."""
    record = {
        "type": "IPFIX", "sequence_num": sequence, "sampling_rate": 0,
        "bytes": count, "in_if": ingress, "out_if": egress,
        "src_addr": src, "dst_addr": dst, "src_port": 50000, "dst_port": 443, "proto": "TCP",
        "flow_start_ms": (NOW - 30) * 1000, "flow_end_ms": NOW * 1000,
    }
    record.update(extra)
    return json.dumps({k: v for k, v in record.items() if v is not None or k in extra})


def agg(validated=True):
    return Aggregator(MAP, validated=validated, started=START_AT)


class AdapterTest(unittest.TestCase):
    def test_wan_direction_and_local_exclusion(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        a.ingest(flow(2, 100, "8.8.8.8", "192.168.100.60", sequence=2), NOW)
        a.ingest(flow(100, 400, "192.168.100.60", "192.168.40.5", sequence=3), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["vlans"]["100"], {"download": 1.0, "upload": 1.0})
        self.assertEqual(result["vlans"]["400"], {"download": 0.0, "upload": 0.0})
        self.assertEqual(result["top_clients"][0]["ip"], "192.168.100.60")
        self.assertEqual(result["top_upload_clients"][0]["ip"], "192.168.100.60")
        self.assertEqual(result["traffic_scope"], "internet")
        self.assertEqual(result["granularity"], "client_ip")
        self.assertEqual(result["coverage"], "ok")

    def test_nat_download_gets_client_from_post_nat_destination(self):
        a = agg()
        a.ingest(flow(2, 100, "8.8.8.8", "192.168.178.2", post_nat_dst_addr="192.168.100.60"), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["top_clients"][0]["ip"], "192.168.100.60")
        self.assertEqual(result["vlans"]["100"]["download"], 1.0)
        self.assertEqual(result["coverage"], "ok")

    def test_absent_empty_and_zero_nat_forms_are_accepted(self):
        for form in (None, "", "0.0.0.0", "::"):
            with self.subTest(form=form):
                a = agg()
                extra = {} if form is None else {"post_nat_dst_addr": form}
                a.ingest(flow(2, 100, "8.8.8.8", "192.168.100.60", **extra), NOW)
                self.assertEqual(a.snapshot(QUERY)["top_clients"][0]["ip"], "192.168.100.60")
        a = agg()
        a.ingest(flow(2, 100, "8.8.8.8", "192.168.178.2", post_nat_dst_addr=None), NOW)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "vlan_only")

    def test_upload_prefers_source_then_post_nat_source(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.178.2", "8.8.8.8", post_nat_src_addr="192.168.100.61"), NOW)
        self.assertEqual(a.snapshot(QUERY)["top_upload_clients"][0]["ip"], "192.168.100.61")

    def test_duplicate_and_missing_identity(self):
        a = agg()
        row = flow(2, 300, "8.8.8.8", "192.168.178.2")
        a.ingest(row, NOW)
        a.ingest(row, NOW + 1)
        result = a.snapshot(QUERY)
        self.assertEqual(result["vlans"]["300"]["download"], 1.0)
        self.assertEqual(result["top_clients"], [])
        self.assertEqual(result["coverage"], "vlan_only")
        self.assertEqual(result["granularity"], "vlan")
        self.assertEqual(result["top_upload_clients"], [])

    def test_two_different_flows_in_one_message_both_count(self):
        a = agg()
        # Same sequence number and times. Only the ports differ.
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", src_port=50001), NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", src_port=50002), NOW)
        self.assertEqual(a.snapshot(QUERY)["vlans"]["100"]["upload"], 2.0)

    def test_received_time_does_not_change_duplicate_key(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", time_received_ns=1), NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", time_received_ns=2), NOW)
        self.assertEqual(a.snapshot(QUERY)["vlans"]["100"]["upload"], 1.0)

    def test_ipv6_client_and_router_traffic(self):
        a = agg()
        a.ingest(flow(400, 2, "2001:db8:400::12", "2606:4700::1111"), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["top_upload_clients"][0]["ip"], "2001:db8:400::12")
        self.assertEqual(result["coverage"], "ok")
        # A link-local address is not a client identity.
        a.ingest(flow(400, 2, "fe80::1", "2606:4700::1111", sequence=2), NOW)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "vlan_only")

    def test_router_originated_flow_stays_ok(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        a.ingest(flow(0, 2, "203.0.113.5", "9.9.9.9", sequence=2), NOW)
        a.ingest(flow(2, 0, "8.8.8.8", "203.0.113.5", sequence=3), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["unattributed"], {"download": 1.0, "upload": 1.0})
        self.assertEqual(result["unmapped_interfaces"], [])
        self.assertEqual(result["coverage"], "ok")
        self.assertEqual(result["errors"], 0)

    def test_uptime_times_and_wrap(self):
        init = (NOW - 100_000) * 1000
        end_up = (NOW * 1000 - init)
        row = dict(system_init_ms=init, flow_start_uptime_ms=end_up - 30_000, flow_end_uptime_ms=end_up,
                   flow_start_ms=0, flow_end_ms=0)
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", **row), NOW)
        self.assertEqual(a.snapshot(QUERY)["vlans"]["100"]["upload"], 1.0)
        # The router uptime is more than 2**32 ms. The exported counters have wrapped.
        init = (NOW - 5_000_000) * 1000
        full = NOW * 1000 - init
        wrap = 2**32
        end_up = full % wrap
        self.assertLess(end_up, full)
        row = dict(system_init_ms=init, flow_start_uptime_ms=(end_up - 30_000) % wrap, flow_end_uptime_ms=end_up,
                   flow_start_ms=None, flow_end_ms=None)
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", **row), NOW)
        self.assertEqual(a.errors, 0)
        self.assertEqual(a.snapshot(QUERY)["vlans"]["100"]["upload"], 1.0)
        # The start counter wraps between start and end.
        end_up = 10_000
        row = dict(system_init_ms=NOW * 1000 - end_up, flow_start_uptime_ms=wrap - 20_000, flow_end_uptime_ms=end_up,
                   flow_start_ms=None, flow_end_ms=None)
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", **row), NOW)
        self.assertEqual(a.errors, 0)
        self.assertEqual(a.snapshot(QUERY)["vlans"]["100"]["upload"], 1.0)

    def test_missing_times_are_an_error(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", flow_start_ms=None, flow_end_ms=None), NOW)
        self.assertEqual(a.errors, 1)
        a.note_export(NOW)
        self.assertEqual(a.snapshot(NOW + 1)["coverage"], "incomplete")

    def test_short_flow_counts_as_one_second(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=7_500_000, flow_start_ms=NOW * 1000), NOW)
        self.assertEqual(a.snapshot(NOW + SETTLE + 1)["vlans"]["100"]["upload"], 1.0)

    def test_fault_clears_after_horizon(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        a.ingest("{bad", NOW)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "incomplete")
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", sequence=9, src_port=1), NOW + HORIZON)
        self.assertEqual(a.snapshot(NOW + HORIZON + 1)["coverage"], "ok")

    def test_warm_up(self):
        a = Aggregator(MAP, validated=True, started=NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        self.assertEqual(a.snapshot(NOW + HORIZON - 1)["coverage"], "warming_up")
        a.note_export(NOW + HORIZON)
        self.assertEqual(a.snapshot(NOW + HORIZON)["coverage"], "ok")

    def test_no_export_and_unverified(self):
        a = agg()
        self.assertEqual(a.snapshot(NOW)["coverage"], "no_export")
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        self.assertEqual(a.snapshot(NOW + EXPORT_TIMEOUT)["coverage"], "ok")
        self.assertEqual(a.snapshot(NOW + EXPORT_TIMEOUT + 1)["coverage"], "no_export")
        self.assertEqual(Aggregator(MAP, started=START_AT).snapshot(NOW)["coverage"], "unverified")

    def test_local_traffic_counts_as_export_liveness(self):
        a = agg()
        a.ingest(flow(100, 400, "192.168.100.60", "192.168.40.5"), NOW)
        result = a.snapshot(NOW + 1)
        self.assertEqual(result["coverage"], "ok")
        self.assertEqual(result["source_age_seconds"], 1.0)

    def test_late_export_in_settled_window(self):
        a = agg()
        # Exported 25 s after the end. The lag from the flow start is 55 s, inside SETTLE.
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW + 25)
        result = a.snapshot(QUERY)
        self.assertEqual(result["vlans"]["100"]["upload"], 1.0)
        self.assertEqual(result["coverage"], "ok")
        self.assertEqual(result["max_export_lag_seconds"], 55.0)

    def test_late_bytes_make_coverage_incomplete(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        # Lag 70 s is more than SETTLE. The bytes still count.
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=7_500_000, src_port=1), NOW + 40)
        result = a.snapshot(QUERY)
        self.assertEqual(result["vlans"]["100"]["upload"], 2.0)
        self.assertEqual(result["coverage"], "incomplete")
        self.assertEqual(result["max_export_lag_seconds"], 70.0)
        # A small share of late bytes is accepted.
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=150_000_000), NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=7_500_000, src_port=1), NOW + 40)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "ok")
        self.assertIsNone(agg().snapshot(QUERY)["max_export_lag_seconds"])

    def test_renumbered_vlan_interface_is_incomplete(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        a.ingest(flow(0, 2, "203.0.113.5", "9.9.9.9", sequence=2), NOW)
        a.ingest(flow(777, 2, "192.168.100.61", "8.8.8.8", sequence=3), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["unmapped_interfaces"], [777])
        self.assertEqual(result["coverage"], "incomplete")
        # A small share of unmapped bytes is listed but accepted. The router ID is not listed.
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=75_000_000), NOW)
        a.ingest(flow(777, 2, "192.168.100.61", "8.8.8.8", sequence=3), NOW)
        a.ingest(flow(0, 2, "203.0.113.5", "9.9.9.9", sequence=2), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["unmapped_interfaces"], [777])
        self.assertEqual(result["coverage"], "ok")

    def test_window_overlap(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=15_000_000), NOW)
        # The window is [NOW - 75, NOW - 15]. Half of the flow lies inside.
        self.assertEqual(a.snapshot(NOW + 45)["vlans"]["100"]["upload"], 1.0)
        self.assertEqual(a.snapshot(NOW + 45)["window_end"], "2027-01-15T07:59:45Z")

    def test_other_clients_and_top_limit(self):
        a = agg()
        for i in range(12):
            a.ingest(flow(2, 100, "8.8.8.8", f"192.168.100.{i + 10}", count=7_500_000 + i, sequence=i), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(len(result["top_clients"]), 10)
        self.assertEqual(result["top_clients"][0]["ip"], "192.168.100.21")
        self.assertAlmostEqual(result["other_clients"]["download"], 2.0, places=2)
        self.assertEqual(result["other_clients"]["upload"], 0.0)

    def test_overflow_of_records(self):
        a = agg()
        for i in range(MAX_RECORDS):
            a.rows.append((NOW, NOW - 30, NOW, 1, "download", None, None, i.to_bytes(8, "big"), None))
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        self.assertEqual(len(a.rows), MAX_RECORDS)
        self.assertEqual(a.snapshot(NOW + 1)["coverage"], "incomplete")

    def test_overflow_of_clients(self):
        a = agg()
        for i in range(MAX_CLIENTS):
            a.clients[f"2001:db8::{i:x}"] = 1
        a.ingest(flow(400, 2, "2001:db8:400::12", "2606:4700::1111"), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["coverage"], "incomplete")
        self.assertEqual(result["vlans"]["400"]["upload"], 1.0)
        self.assertNotIn("2001:db8:400::12", a.clients)

    def test_prune_updates_client_counter_and_keys(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
        self.assertEqual(a.clients["192.168.100.60"], 1)
        a.snapshot(NOW + 400)
        self.assertEqual(len(a.clients), 0)
        self.assertEqual(len(a.keys), 0)

    def test_errors_and_oversize(self):
        a = agg()
        a.ingest("{bad", NOW)
        a.ingest("x" * 20000, NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", sampling_rate=100), NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", type="NetFlow"), NOW)
        self.assertEqual(a.errors, 4)

    def test_gap_rules_need_more_than_the_floor(self):
        small = 375_000  # 0.05 Mbit/s
        # Late data in an idle window.
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=small), NOW + 40)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "ok")
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=7_500_000, src_port=1), NOW + 40)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "incomplete")
        # Unmapped interface in an idle window.
        a = agg()
        a.ingest(flow(777, 2, "192.168.100.61", "8.8.8.8", count=small), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["coverage"], "ok")
        self.assertEqual(result["unmapped_interfaces"], [777])
        a.ingest(flow(777, 2, "192.168.100.61", "8.8.8.8", count=7_500_000, src_port=1), NOW)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "incomplete")
        # Anonymous VLAN bytes in an idle window.
        a = agg()
        a.ingest(flow(2, 300, "8.8.8.8", "192.168.178.2", count=small), NOW)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "ok")
        a.ingest(flow(2, 300, "8.8.8.8", "192.168.178.2", count=7_500_000, src_port=1), NOW)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "vlan_only")

    def test_unmapped_interface_list_has_at_most_10_ids(self):
        a = agg()
        for i in range(12):
            a.ingest(flow(500 + i, 2, "192.168.100.61", "8.8.8.8", sequence=i), NOW)
        self.assertEqual(a.snapshot(QUERY)["unmapped_interfaces"], list(range(500, 510)))

    def test_vlan_only_with_known_client_hides_client_lists(self):
        a = agg()
        a.ingest(flow(2, 100, "8.8.8.8", "192.168.178.2", post_nat_dst_addr="192.168.100.60"), NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", sequence=2), NOW)
        self.assertEqual(a.snapshot(QUERY)["coverage"], "ok")
        # More than 10 % of the VLAN bytes have no client address.
        a.ingest(flow(2, 100, "8.8.8.8", "192.168.178.2", sequence=3, src_port=7), NOW)
        result = a.snapshot(QUERY)
        self.assertEqual(result["coverage"], "vlan_only")
        self.assertEqual(result["granularity"], "vlan")
        self.assertEqual(result["top_clients"], [])
        self.assertEqual(result["top_upload_clients"], [])
        self.assertEqual(result["vlans"]["100"]["download"], 2.0)

    def test_client_address_order_with_two_valid_addresses(self):
        a = agg()
        a.ingest(flow(2, 100, "8.8.8.8", "192.168.100.60", post_nat_dst_addr="192.168.100.61"), NOW)
        self.assertEqual([r["ip"] for r in a.snapshot(QUERY)["top_clients"]], ["192.168.100.61"])
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", post_nat_src_addr="192.168.100.61"), NOW)
        self.assertEqual([r["ip"] for r in a.snapshot(QUERY)["top_upload_clients"]], ["192.168.100.60"])

    def test_flow_limits_and_wan_link_traffic(self):
        def result(now, **extra):
            a = agg()
            a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", **extra), now)
            return a
        # End 30 s in the future is accepted. 31 s is rejected.
        self.assertEqual(result(NOW - 30).errors, 0)
        self.assertEqual(result(NOW - 31).errors, 1)
        # End RETENTION s in the past is accepted. One second more is rejected.
        self.assertEqual(result(NOW + RETENTION).errors, 0)
        self.assertEqual(result(NOW + RETENTION + 1).errors, 1)
        # A flow longer than RETENTION is rejected.
        self.assertEqual(result(NOW, flow_start_ms=(NOW - RETENTION - 1) * 1000).errors, 1)
        self.assertEqual(result(NOW, flow_start_ms=(NOW + 5) * 1000).errors, 1)
        a = agg()
        # IPv6 link traffic enters and leaves the WAN interface. It is not a fault.
        a.ingest(flow(2, 2, "fe80::1", "ff02::1", proto="IPv6-ICMP"), NOW)
        self.assertEqual(a.errors, 0)
        self.assertEqual(len(a.rows), 0)

    def test_known_container_interface_does_not_make_coverage_incomplete(self):
        for containers, coverage, unmapped in (([], "incomplete", [23]), ([23], "ok", [])):
            a = Aggregator({**MAP, "containers": containers}, validated=True, started=START_AT)
            a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8"), NOW)
            a.ingest(flow(23, 2, "172.31.255.2", "8.8.8.8", sequence=2), NOW)
            result = a.snapshot(QUERY)
            self.assertEqual(result["coverage"], coverage)
            self.assertEqual(result["unmapped_interfaces"], unmapped)
            self.assertEqual(result["unattributed"]["upload"], 1.0)

    def test_uptime_wrap_with_end_20_s_before_now(self):
        wrap = 2**32
        init = (NOW - 5_000_000) * 1000
        full = (NOW - 20) * 1000 - init
        end_up = full % wrap
        self.assertLess(end_up, full)
        row = dict(system_init_ms=init, flow_start_uptime_ms=(end_up - 30_000) % wrap, flow_end_uptime_ms=end_up,
                   flow_start_ms=None, flow_end_ms=None)
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", **row), NOW)
        self.assertEqual(a.errors, 0)
        self.assertEqual(a.snapshot(NOW + 60)["vlans"]["100"]["upload"], 1.0)

    def test_infinity_bytes_are_an_error(self):
        a = agg()
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=float("inf")), NOW)
        a.ingest(flow(100, 2, "192.168.100.60", "8.8.8.8", count=float("nan")), NOW)
        self.assertEqual(a.errors, 2)
        self.assertEqual(len(a.rows), 0)

    def test_three_metric_read_failures_are_a_fault(self):
        a = agg()

        def broken():
            raise RuntimeError("read failed")

        state = ((0.0, 0.0), 0)
        for i in range(2):
            state = poll_metrics(a, state, NOW + i, fetch=broken)
        self.assertIsNone(a.last_fault)
        state = poll_metrics(a, state, NOW + 2, fetch=broken)
        self.assertEqual(a.last_fault, NOW + 2)
        state = poll_metrics(a, state, NOW + 3, fetch=lambda: "goflow2_flow_traffic_packets_total 1\n")
        self.assertEqual(state, ((1.0, 0.0), 0))
        self.assertEqual(a.last_export, NOW + 3)

    def test_http_server(self):
        class Decoder:
            def poll(self):
                return None

        a = agg()
        token = "t" * 32
        server = make_server(a, token, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def get(path, bearer=None):
            request = urllib.request.Request(base + path)
            if bearer:
                request.add_header("Authorization", f"Bearer {bearer}")
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as error:
                return error.code, b""

        try:
            self.assertEqual(get("/healthz")[0], 503)
            a.decoder = Decoder()
            self.assertEqual(get("/healthz")[0], 200)
            self.assertEqual(get("/v1/current")[0], 401)
            self.assertEqual(get("/v1/current", "x" * 32)[0], 401)
            self.assertEqual(get("/nothing", token)[0], 404)
            status, body = get("/v1/current", token)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["schema_version"], 1)
        finally:
            server.shutdown()
            server.server_close()

    def test_metric_sums_and_apply(self):
        text = (
            "# HELP goflow2_flow_traffic_packets_total x\n"
            'goflow2_flow_traffic_packets_total{remote_ip="1.2.3.4",type="netflow"} 3\n'
            'goflow2_flow_traffic_packets_total{remote_ip="1.2.3.5",type="netflow"} 4\n'
            "goflow2_flow_process_nf_errors_total 2\n"
            "bad line\n"
            "goflow2_x NaN\n"
        )
        sums = metric_sums(text)
        self.assertEqual(sums["goflow2_flow_traffic_packets_total"], 7.0)
        self.assertEqual(sums["goflow2_flow_process_nf_errors_total"], 2.0)
        self.assertNotIn("goflow2_x", sums)
        a = agg()
        previous = apply_metrics(a, (0.0, 0.0), sums, NOW)
        self.assertEqual(previous, (7.0, 2.0))
        self.assertEqual(a.last_export, NOW)
        self.assertEqual(a.last_fault, NOW)
        again = apply_metrics(a, previous, sums, NOW + 10)
        self.assertEqual((a.last_export, a.last_fault), (NOW, NOW))
        self.assertEqual(again, previous)


if __name__ == "__main__":
    unittest.main()
