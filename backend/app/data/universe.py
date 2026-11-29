"""Stock universe for the demo. Fundamentals here are ILLUSTRATIVE PLACEHOLDERS,
not real company figures. Replace with a real source (filings, Screener export,
broker fundamentals) in Phase 2.
"""
from typing import Dict, List

# symbol, name, sector, approx base price for the simulation
DEMO_UNIVERSE: List[Dict] = [
    {"symbol": "RELIANCE", "name": "Reliance Industries", "sector": "Energy", "base": 1450},
    {"symbol": "TCS", "name": "Tata Consultancy Services", "sector": "IT", "base": 3500},
    {"symbol": "HDFCBANK", "name": "HDFC Bank", "sector": "Banking", "base": 1000},
    {"symbol": "INFY", "name": "Infosys", "sector": "IT", "base": 1550},
    {"symbol": "ICICIBANK", "name": "ICICI Bank", "sector": "Banking", "base": 1400},
    {"symbol": "SBIN", "name": "State Bank of India", "sector": "Banking", "base": 900},
    {"symbol": "BHARTIARTL", "name": "Bharti Airtel", "sector": "Telecom", "base": 2000},
    {"symbol": "ITC", "name": "ITC", "sector": "FMCG", "base": 410},
    {"symbol": "LT", "name": "Larsen & Toubro", "sector": "Infrastructure", "base": 3900},
    {"symbol": "KOTAKBANK", "name": "Kotak Mahindra Bank", "sector": "Banking", "base": 2100},
    {"symbol": "AXISBANK", "name": "Axis Bank", "sector": "Banking", "base": 1200},
    {"symbol": "HINDUNILVR", "name": "Hindustan Unilever", "sector": "FMCG", "base": 2450},
    {"symbol": "MARUTI", "name": "Maruti Suzuki", "sector": "Auto", "base": 15500},
    {"symbol": "SUNPHARMA", "name": "Sun Pharmaceutical", "sector": "Pharma", "base": 1700},
    {"symbol": "TATASTEEL", "name": "Tata Steel", "sector": "Metals", "base": 165},
    {"symbol": "SMALLCAPX", "name": "Demo Smallcap Ltd (illiquid example)", "sector": "Misc", "base": 42},
]


def demo_fundamentals(symbol: str, seed: int) -> Dict:
    """Deterministic placeholder fundamentals so the scoring pipeline can be exercised."""
    import random
    r = random.Random(f"fund-{symbol}-{seed}")
    weak = symbol == "SMALLCAPX"
    quarters = []
    rev = r.uniform(5_000, 200_000)  # Rs crore
    margin = r.uniform(0.02, 0.06) if weak else r.uniform(0.08, 0.22)
    for q in range(8):
        g = r.gauss(-0.01 if weak else 0.025, 0.03)
        rev *= 1 + g
        quarters.append({
            "quarter": f"Q{(q % 4) + 1} FY{24 + q // 4}",
            "revenue_cr": round(rev, 1),
            "net_profit_cr": round(rev * (margin + r.gauss(0, 0.01)), 1),
        })
    eps = round(r.uniform(5, 150), 2)
    return {
        "is_demo": True,
        "quarters": quarters,
        "revenue_growth_yoy_pct": round((quarters[-1]["revenue_cr"] / quarters[-5]["revenue_cr"] - 1) * 100, 1),
        "profit_growth_yoy_pct": round((quarters[-1]["net_profit_cr"] / quarters[-5]["net_profit_cr"] - 1) * 100, 1),
        "debt_to_equity": round(r.uniform(1.8, 3.5) if weak else r.uniform(0.0, 1.2), 2),
        "eps": eps,
        "pe_ratio": round(r.uniform(60, 120) if weak else r.uniform(12, 55), 1),
        "operating_cash_flow_positive": (not weak) or r.random() > 0.7,
    }


# Real NSE large caps used for historical replay (Phase 2). Not an official index list;
# NIFTY constituents change -- edit freely. Sectors are broad groupings.
REAL_UNIVERSE: List[Dict] = [
    {"symbol": s, "name": n, "sector": sec} for s, n, sec in [
        ("RELIANCE", "Reliance Industries", "Energy"), ("ONGC", "Oil & Natural Gas Corp", "Energy"),
        ("NTPC", "NTPC", "Power"), ("POWERGRID", "Power Grid Corp", "Power"), ("COALINDIA", "Coal India", "Energy"),
        ("TCS", "Tata Consultancy Services", "IT"), ("INFY", "Infosys", "IT"), ("WIPRO", "Wipro", "IT"),
        ("HCLTECH", "HCL Technologies", "IT"), ("TECHM", "Tech Mahindra", "IT"),
        ("HDFCBANK", "HDFC Bank", "Banking"), ("ICICIBANK", "ICICI Bank", "Banking"), ("SBIN", "State Bank of India", "Banking"),
        ("KOTAKBANK", "Kotak Mahindra Bank", "Banking"), ("AXISBANK", "Axis Bank", "Banking"),
        ("BAJFINANCE", "Bajaj Finance", "Financials"),
        ("BHARTIARTL", "Bharti Airtel", "Telecom"),
        ("ITC", "ITC", "FMCG"), ("HINDUNILVR", "Hindustan Unilever", "FMCG"), ("NESTLEIND", "Nestle India", "FMCG"),
        ("ASIANPAINT", "Asian Paints", "Consumer"), ("TITAN", "Titan Company", "Consumer"),
        ("LT", "Larsen & Toubro", "Infrastructure"), ("ADANIPORTS", "Adani Ports & SEZ", "Infrastructure"),
        ("ULTRACEMCO", "UltraTech Cement", "Materials"), ("GRASIM", "Grasim Industries", "Materials"),
        ("TATASTEEL", "Tata Steel", "Metals"), ("JSWSTEEL", "JSW Steel", "Metals"), ("HINDALCO", "Hindalco Industries", "Metals"),
        ("MARUTI", "Maruti Suzuki", "Auto"), ("M&M", "Mahindra & Mahindra", "Auto"), ("BAJAJ-AUTO", "Bajaj Auto", "Auto"),
        ("SUNPHARMA", "Sun Pharmaceutical", "Pharma"), ("DRREDDY", "Dr. Reddy's Laboratories", "Pharma"), ("CIPLA", "Cipla", "Pharma"),
    ]
]

# Debt/equity is not a meaningful health measure for lenders (deposits/borrowings are their raw material).
DE_NOT_MEANINGFUL_SECTORS = {"Banking", "Financials"}
