import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Tuple

import numpy as np
from scipy.optimize import linprog


TOL = 1e-9
TIE_EPS = 1e-6


@dataclass(frozen=True)
class RecipeData:
    name: str
    machine: str
    inputs: Dict[str, float]
    outputs: Dict[str, float]
    eff_rate: float


class FactorySolver:
    def __init__(self, payload: Dict):
        self.payload = payload
        self.machines = payload["machines"]
        self.recipes_raw = payload["recipes"]
        self.modules = payload.get("modules", {})
        limits = payload.get("limits", {})
        self.raw_caps = limits.get("raw_supply_per_min", {})
        self.max_machines = limits.get("max_machines", {})
        target = payload["target"]
        self.target_item = target["item"]
        self.target_rate = float(target["rate_per_min"])

        self.recipe_names = sorted(self.recipes_raw.keys())
        self.recipe_index = {name: idx for idx, name in enumerate(self.recipe_names)}

        self.recipes: List[RecipeData] = []
        self.machine_recipes: Dict[str, List[str]] = defaultdict(list)
        self.items = set()

        for name in self.recipe_names:
            spec = self.recipes_raw[name]
            machine = spec["machine"]
            if machine not in self.machines:
                raise ValueError(f"machine '{machine}' missing for recipe '{name}'")

            inputs = {k: float(v) for k, v in spec.get("in", {}).items()}
            outputs = {k: float(v) for k, v in spec.get("out", {}).items()}
            if not outputs:
                raise ValueError(f"recipe '{name}' must produce at least one item")

            module = self.modules.get(machine, {})
            prod_factor = 1.0 + float(module.get("prod", 0.0))
            eff_outputs = {item: qty * prod_factor for item, qty in outputs.items()}

            base_speed = float(self.machines[machine]["crafts_per_min"])
            speed_factor = 1.0 + float(module.get("speed", 0.0))
            time_s = float(spec["time_s"])
            if time_s <= 0:
                raise ValueError(f"recipe '{name}' has non-positive time_s")
            eff_rate = base_speed * speed_factor * 60.0 / time_s
            if eff_rate <= 0:
                raise ValueError(f"recipe '{name}' has non-positive effective rate")

            recipe = RecipeData(
                name=name,
                machine=machine,
                inputs=inputs,
                outputs=eff_outputs,
                eff_rate=eff_rate,
            )
            self.recipes.append(recipe)
            self.machine_recipes[machine].append(name)
            self.items.update(inputs.keys())
            self.items.update(outputs.keys())

        self.bounds = [(0.0, None)] * len(self.recipes)
        self.cost = self._build_cost_vector()
        self.A_eq, self.eq_items = self._build_equalities()
        self.A_ub, self.b_ub = self._build_inequalities()

    def _build_cost_vector(self) -> List[float]:
        coeffs = []
        for idx, recipe in enumerate(self.recipes, start=1):
            usage_cost = 1.0 / recipe.eff_rate
            coeffs.append(usage_cost + TIE_EPS * idx)
        return coeffs

    def _build_equalities(self) -> Tuple[List[List[float]], List[str]]:
        eq_items: List[str] = []
        rows: List[List[float]] = []

        def balance_row(item: str) -> List[float]:
            row = []
            for recipe in self.recipes:
                prod = recipe.outputs.get(item, 0.0)
                cons = recipe.inputs.get(item, 0.0)
                row.append(prod - cons)
            return row

        if self.target_item not in eq_items:
            eq_items.append(self.target_item)
            rows.append(balance_row(self.target_item))

        intermediates = (
            self.items
            - set(self.raw_caps.keys())
            - {self.target_item}
        )
        for item in sorted(intermediates):
            eq_items.append(item)
            rows.append(balance_row(item))

        return rows, eq_items

    def _build_inequalities(self) -> Tuple[List[List[float]], List[float]]:
        rows: List[List[float]] = []
        rhs: List[float] = []

        def balance_row(item: str) -> List[float]:
            row = []
            for recipe in self.recipes:
                prod = recipe.outputs.get(item, 0.0)
                cons = recipe.inputs.get(item, 0.0)
                row.append(prod - cons)
            return row

        for item, cap in self.raw_caps.items():
            row = balance_row(item)
            rows.append(row)
            rhs.append(0.0)
            rows.append([-coeff for coeff in row])
            rhs.append(float(cap))

        for machine, cap in self.max_machines.items():
            cap_val = float(cap)
            if cap_val < 0:
                raise ValueError(f"negative machine cap for '{machine}'")
            row = []
            recipes = {name for name in self.machine_recipes.get(machine, [])}
            for recipe in self.recipes:
                if recipe.name in recipes:
                    row.append(1.0 / recipe.eff_rate)
                else:
                    row.append(0.0)
            rows.append(row)
            rhs.append(cap_val)

        return rows, rhs

    def _solve_for_rate(self, rate: float):
        b_eq = []
        for item in self.eq_items:
            if item == self.target_item:
                b_eq.append(rate)
            else:
                b_eq.append(0.0)

        return linprog(
            self.cost,
            A_ub=self.A_ub if self.A_ub else None,
            b_ub=self.b_ub if self.b_ub else None,
            A_eq=self.A_eq if self.A_eq else None,
            b_eq=b_eq if b_eq else None,
            bounds=self.bounds,
            method="highs",
        )

    def solve(self) -> Dict:
        direct = self._solve_for_rate(self.target_rate)
        if direct.success and self._verify_solution(direct.x, self.target_rate):
            return self._build_success(direct.x)

        best_rate = 0.0
        best_solution = None
        low, high = 0.0, self.target_rate
        for _ in range(50):
            mid = (low + high) / 2.0
            res = self._solve_for_rate(mid)
            if res.success and self._verify_solution(res.x, mid):
                best_rate = mid
                best_solution = res.x
                low = mid
            else:
                high = mid

        if best_solution is None:
            fallback = self._solve_for_rate(0.0)
            best_solution = fallback.x if fallback.success else np.zeros(len(self.recipes))
            best_rate = 0.0

        return self._build_infeasible(best_rate, best_solution)

    def _verify_solution(self, x: np.ndarray, target_rate: float) -> bool:
        x = np.array(x)
        if np.any(x < -1e-7):
            return False

        for item, row in zip(self.eq_items, self.A_eq):
            lhs = float(np.dot(row, x))
            rhs = target_rate if item == self.target_item else 0.0
            if abs(lhs - rhs) > 5e-7:
                return False

        if self.A_ub:
            lhs_ub = np.dot(self.A_ub, x)
            for val, rhs in zip(lhs_ub, self.b_ub):
                if val - rhs > 1e-6:
                    return False

        return True

    def _build_success(self, x: np.ndarray) -> Dict:
        crafts = self._per_recipe_rates(x)
        machine_usage = self._machine_usage(x)
        raw_consumption = self._raw_consumption(x)
        return {
            "status": "ok",
            "per_recipe_crafts_per_min": crafts,
            "per_machine_counts": machine_usage,
            "raw_consumption_per_min": raw_consumption,
        }

    def _build_infeasible(self, rate: float, x: np.ndarray) -> Dict:
        crafts = self._per_recipe_rates(x)
        machine_usage = self._machine_usage(x)
        raw_consumption = self._raw_consumption(x)

        hints: List[str] = []
        for machine, usage in machine_usage.items():
            cap = self.max_machines.get(machine)
            if cap is None:
                continue
            if usage >= float(cap) - 1e-6:
                hints.append(f"{machine} cap")

        for item, cap in self.raw_caps.items():
            consumed = raw_consumption.get(item, 0.0)
            if consumed >= float(cap) - 1e-6:
                hints.append(f"{item} supply")

        hints = sorted(set(hints))

        return {
            "status": "infeasible",
            "max_feasible_target_per_min": float(rate),
            "bottleneck_hint": hints,
            "per_recipe_crafts_per_min": crafts,
            "per_machine_counts": machine_usage,
            "raw_consumption_per_min": raw_consumption,
        }

    def _per_recipe_rates(self, x: np.ndarray) -> Dict[str, float]:
        result = {}
        for recipe, value in zip(self.recipes, x):
            val = 0.0 if abs(value) < 1e-9 else float(value)
            result[recipe.name] = val
        return {k: result[k] for k in sorted(result.keys())}

    def _machine_usage(self, x: np.ndarray) -> Dict[str, float]:
        usage = defaultdict(float)
        for recipe, rate in zip(self.recipes, x):
            machines_needed = rate / recipe.eff_rate
            if machines_needed > 1e-12:
                usage[recipe.machine] += machines_needed
        return {machine: float(val) for machine, val in sorted(usage.items())}

    def _raw_consumption(self, x: np.ndarray) -> Dict[str, float]:
        consumption = {}
        for item in self.raw_caps.keys():
            net = 0.0
            for recipe, rate in zip(self.recipes, x):
                produced = recipe.outputs.get(item, 0.0) * rate
                consumed = recipe.inputs.get(item, 0.0) * rate
                net += consumed - produced
            net = 0.0 if abs(net) < 1e-9 else float(net)
            consumption[item] = net
        return {k: consumption[k] for k in sorted(consumption.keys())}


def main() -> None:
    try:
        payload = json.load(sys.stdin)
        solver = FactorySolver(payload)
        result = solver.solve()
    except Exception as exc:  # noqa: BLE001
        result = {"status": "error", "message": str(exc)}
    json.dump(result, sys.stdout, separators=(",", ":"))


if __name__ == "__main__":
    main()
