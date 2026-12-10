"""Example custom strategy; run with --strategy-file strategies/example_external_signal.py."""

from app.engine import Order, Strategy, StrategyContext


class CustomStrategy(Strategy):
    name = "example_external_signal"

    def on_bar(self, context: StrategyContext) -> list[Order]:
        # Only released observations appear in context.histories["signal"].
        released = context.histories["signal"]
        if released.empty:
            return []
        latest = float(released.iloc[-1]["value"])
        target = 1.0 if latest >= 100 else 0.0
        symbol = next(key for key in context.histories if key != "signal")
        current = context.portfolio.positions.get(symbol, 0.0)
        if current == target:
            return []
        return [Order(symbol=symbol, target_quantity=target, reason=f"latest released value = {latest:g}")]
