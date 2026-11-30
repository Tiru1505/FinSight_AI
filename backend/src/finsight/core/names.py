"""Friendly names for the starter universe (shown instead of ticker codes)."""

NAMES = {
    "RELIANCE.NS": "Reliance Industries", "TCS.NS": "Tata Consultancy Services", "INFY.NS": "Infosys",
    "^NSEI": "Nifty 50", "AAPL": "Apple", "MSFT": "Microsoft", "NVDA": "NVIDIA", "^GSPC": "S&P 500",
}


def display_name(symbol: str) -> str:
    return NAMES.get(symbol, symbol)
