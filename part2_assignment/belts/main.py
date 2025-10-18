import json
import sys
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Dict, List, Tuple

from scipy.optimize import linprog


TOL = 1e-9
TIE_EPS = 1e-6


@dataclass
class Edge:
    src: str
    dst: str
    lower: float
    upper: float


class BeltsSolver:
    def __init__(self, payload: Dict):
        self.payload = payload
        self.sources: Dict[str, float] = {
            name: float(value) for name, value in payload.get("sources", {}).items()
        }
        if not self.sources:
            raise ValueError("at least one source required")
        self.source_names = sorted(self.sources.keys())
        self.sink = payload["sink"]
        self.node_caps = {
            name: {
                key: float(val)
                for key, val in spec.items()
            }
            for name, spec in payload.get("node_caps", {}).items()
        }
        edges_raw = payload.get("edges", [])
        if not edges_raw:
            raise ValueError("at least one edge required")

        self.edges: List[Edge] = []
        self.nodes = set(self.sources.keys()) | {self.sink}
        for spec in edges_raw:
            src = spec["from"]
            dst = spec["to"]
            lower = float(spec.get("lower", 0.0))
            upper = float(spec["upper"])
            if upper < lower - 1e-9:
                raise ValueError(f"edge {src}->{dst} has upper < lower")
            self.edges.append(Edge(src, dst, lower, upper))
            self.nodes.add(src)
            self.nodes.add(dst)

        self.nodes = sorted(self.nodes)
        self.total_supply = sum(self.sources.values())
        if self.total_supply < 0:
            raise ValueError("total supply must be non-negative")

        self.edge_count = len(self.edges)
        self.source_idx = {name: idx for idx, name in enumerate(self.source_names)}
        self.z_index = self.edge_count + len(self.source_names)
        self.n_vars = self.z_index + 1

    def solve(self) -> Dict:
        c = [TIE_EPS * (idx + 1) for idx in range(self.edge_count)]
        for idx in range(len(self.source_names)):
            c.append(TIE_EPS * (self.edge_count + idx + 1))
        c.append(-1.0)

        bounds = []
        for edge in self.edges:
            bounds.append((edge.lower, edge.upper))
        for name in self.source_names:
            supply = self.sources[name]
            bounds.append((0.0, supply))
        bounds.append((0.0, self.total_supply))

        A_eq, b_eq = self._build_balance_constraints()
        A_ub, b_ub = self._build_cap_constraints()

        result = linprog(
            c,
            A_ub=A_ub if A_ub else None,
            b_ub=b_ub if b_ub else None,
            A_eq=A_eq if A_eq else None,
            b_eq=b_eq if b_eq else None,
            bounds=bounds,
            method="highs",
        )

        if not result.success:
            return {
                "status": "infeasible",
                "cut_reachable": [],
                "deficit": {
                    "demand_balance": self.total_supply,
                    "tight_nodes": [],
                    "tight_edges": [],
                },
            }

        flows = result.x[: self.edge_count]
        unused = result.x[self.edge_count : self.z_index]
        delivered = float(result.x[self.z_index])
        deficit = max(0.0, self.total_supply - delivered)

        cleaned_flows = [0.0 if abs(val) < 1e-9 else float(val) for val in flows]
        cleaned_unused = [max(0.0, float(u)) for u in unused]

        if deficit <= 1e-6:
            return self._build_success(cleaned_flows, delivered)
        return self._build_infeasible(cleaned_flows, cleaned_unused, delivered, deficit)

    def _build_balance_constraints(self) -> Tuple[List[List[float]], List[float]]:
        rows: List[List[float]] = []
        rhs: List[float] = []
        for node in self.nodes:
            row = [0.0] * self.n_vars
            for idx, edge in enumerate(self.edges):
                if edge.src == node:
                    row[idx] += 1.0
                if edge.dst == node:
                    row[idx] -= 1.0

            if node in self.sources:
                idx_unused = self.edge_count + self.source_idx[node]
                row[idx_unused] += 1.0
                rhs.append(self.sources[node])
            elif node == self.sink:
                row[self.z_index] += 1.0
                rhs.append(0.0)
            else:
                rhs.append(0.0)

            rows.append(row)

        return rows, rhs

    def _build_cap_constraints(self) -> Tuple[List[List[float]], List[float]]:
        rows: List[List[float]] = []
        rhs: List[float] = []

        for node, caps in self.node_caps.items():
            if "throughput" in caps:
                cap_val = caps["throughput"]
                rows.append(self._incoming_row(node))
                rhs.append(cap_val)
                rows.append(self._outgoing_row(node))
                rhs.append(cap_val)
            if "in" in caps:
                rows.append(self._incoming_row(node))
                rhs.append(caps["in"])
            if "out" in caps:
                rows.append(self._outgoing_row(node))
                rhs.append(caps["out"])

        return rows, rhs

    def _incoming_row(self, node: str) -> List[float]:
        row = [0.0] * self.n_vars
        for idx, edge in enumerate(self.edges):
            if edge.dst == node:
                row[idx] += 1.0
        return row

    def _outgoing_row(self, node: str) -> List[float]:
        row = [0.0] * self.n_vars
        for idx, edge in enumerate(self.edges):
            if edge.src == node:
                row[idx] += 1.0
        return row

    def _build_success(self, flows: List[float], delivered: float) -> Dict:
        flows_out = []
        for edge, value in zip(self.edges, flows):
            if abs(value) < 1e-9:
                continue
            flows_out.append(
                {"from": edge.src, "to": edge.dst, "flow": float(value)}
            )
        flows_out.sort(key=lambda item: (item["from"], item["to"]))
        return {
            "status": "ok",
            "max_flow_per_min": float(delivered),
            "flows": flows_out,
        }

    def _build_infeasible(
        self,
        flows: List[float],
        unused: List[float],
        delivered: float,
        deficit: float,
    ) -> Dict:
        node_in, node_out = self._node_flow_totals(flows)
        reachable = self._residual_reachable(flows, unused, node_in, node_out)
        cut_nodes = sorted(node for node in reachable if node in self.nodes)

        tight_nodes = self._tight_nodes(node_in, node_out, reachable)
        tight_edges = self._tight_edges(flows, reachable, deficit)

        return {
            "status": "infeasible",
            "max_flow_per_min": float(delivered),
            "cut_reachable": cut_nodes,
            "deficit": {
                "demand_balance": float(deficit),
                "tight_nodes": tight_nodes,
                "tight_edges": tight_edges,
            },
        }

    def _node_flow_totals(self, flows: List[float]) -> Tuple[Dict[str, float], Dict[str, float]]:
        node_in = defaultdict(float)
        node_out = defaultdict(float)
        for edge, value in zip(self.edges, flows):
            node_out[edge.src] += value
            node_in[edge.dst] += value
        return node_in, node_out

    def _residual_reachable(
        self,
        flows: List[float],
        unused: List[float],
        node_in: Dict[str, float],
        node_out: Dict[str, float],
    ) -> set:
        residual = defaultdict(list)
        for edge, value in zip(self.edges, flows):
            forward = edge.upper - value
            backward = value - edge.lower
            if forward > TOL:
                residual[edge.src].append((edge.dst, forward))
            if backward > TOL:
                residual[edge.dst].append((edge.src, backward))

        super_source = "__super_source__"
        residual[super_source] = []
        for name in self.source_names:
            idx = self.source_idx[name]
            remaining = self.sources[name] - (node_out[name] - node_in[name])
            remaining = max(0.0, remaining)
            if remaining > TOL:
                residual[super_source].append((name, remaining))
            used = node_out[name] - node_in[name]
            if used > TOL:
                residual[name].append((super_source, used))

        visited = {super_source}
        queue = deque([super_source])
        while queue:
            node = queue.popleft()
            for nxt, cap in residual.get(node, []):
                if cap <= TOL or nxt in visited:
                    continue
                visited.add(nxt)
                queue.append(nxt)
        return visited

    def _tight_nodes(
        self,
        node_in: Dict[str, float],
        node_out: Dict[str, float],
        reachable: set,
    ) -> List[str]:
        tight = []
        for node, caps in self.node_caps.items():
            if node not in reachable:
                continue
            total_in = node_in.get(node, 0.0)
            total_out = node_out.get(node, 0.0)
            if "throughput" in caps:
                cap_val = caps["throughput"]
                if cap_val - max(total_in, total_out) <= 1e-6:
                    tight.append(node)
                    continue
            if "in" in caps and caps["in"] - total_in <= 1e-6:
                tight.append(node)
                continue
            if "out" in caps and caps["out"] - total_out <= 1e-6:
                tight.append(node)
        return sorted(set(tight))

    def _tight_edges(
        self,
        flows: List[float],
        reachable: set,
        deficit: float,
    ) -> List[Dict[str, float]]:
        tight = []
        for edge, value in zip(self.edges, flows):
            if edge.src in reachable and edge.dst not in reachable:
                spare = edge.upper - value
                if spare <= 1e-6:
                    tight.append(
                        {
                            "from": edge.src,
                            "to": edge.dst,
                            "flow_needed": float(deficit),
                        }
                    )
        tight.sort(key=lambda item: (item["from"], item["to"]))
        return tight


def main() -> None:
    try:
        payload = json.load(sys.stdin)
        solver = BeltsSolver(payload)
        result = solver.solve()
    except Exception as exc:  # noqa: BLE001
        result = {"status": "error", "message": str(exc)}
    json.dump(result, sys.stdout, separators=(",", ":"))


if __name__ == "__main__":
    main()
