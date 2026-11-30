"""Whole-market daily data: every listed company, fetched and reviewed once a day.

Kept apart from the model pipeline on purpose. NSE does not allow its MCP data to be used to
train AI systems, so nothing in finsight.forecasting or finsight.rl may read `market_bars`.
"""
