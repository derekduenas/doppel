"""Market maker v1 for Polymarket US BTC Up/Down windows (research and paper only; no order path).

``nowcast``: settlement-average fair value rolled forward from the last received BRTI second by spot.
``quoter``: reservation price and volatility-scaled half-spread, as pure functions.
``sim``: event-driven quoting on top of the frozen ``twin.engine.WindowSim`` fill model.
"""
