import math
import time


class RunBudget:
    def __init__(self, config):
        self.maximum_cost = config.get("max_inference_cost_usd", 15.0)
        self.maximum_seconds = config.get("max_run_seconds", 10800)
        for name, value in (
            ("max_inference_cost_usd", self.maximum_cost),
            ("max_run_seconds", self.maximum_seconds),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(name + " must be a positive finite number")
        self.started = time.monotonic()
        self.cost = None

    def record(self, value):
        try:
            cost = float(value)
        except (TypeError, ValueError):
            return
        if math.isfinite(cost) and cost >= 0:
            self.cost = cost

    def timeout(self, maximum):
        return min(maximum, self.maximum_seconds - (time.monotonic() - self.started))

    def snapshot(self):
        return {
            "max_inference_cost_usd": self.maximum_cost,
            "reported_inference_cost_usd": self.cost,
            "max_run_seconds": self.maximum_seconds,
            "elapsed_seconds": round(time.monotonic() - self.started, 3),
        }
