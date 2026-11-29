const SECTIONS: { h: string; items: [string, string][] }[] = [
  {
    h: "How the market works",
    items: [
      ["Stock / share", "A small piece of ownership in a company. Its price moves as buyers and sellers agree on new prices."],
      ["NSE and BSE", "India's two stock exchanges. Most liquid trading happens on NSE. Exchanges are regulated by SEBI."],
      ["Broker", "A SEBI-registered company (Zerodha, Upstox, Angel One…) that places your orders on the exchange."],
      ["Demat account", "Holds the shares you own. Intraday trades don't reach it because you sell the same day."],
      ["NIFTY 50 / BANK NIFTY", "Indexes that track the 50 largest NSE companies and the main banking stocks. Used here as a market mood gauge."],
    ],
  },
  {
    h: "Intraday trading",
    items: [
      ["Intraday (MIS)", "Buy and sell within the same day. Open positions are force-closed (squared off) before the market closes at 15:30."],
      ["Short selling", "Selling first and buying back later the same day, profiting if the price falls. Losses are unlimited in theory."],
      ["Stop-loss", "A price at which you exit to cap the loss. It is not a guarantee: prices can jump past it (a gap), so real losses can be bigger."],
      ["Target", "A price at which you take profit."],
      ["Risk : reward", "If you risk ₹100 to make ₹200, that's 1:2. With 1:2 you can be wrong more often than right and still break even."],
      ["Position sizing", "Choosing quantity so that hitting the stop loses a fixed, small amount. This matters more than picking the right stock."],
      ["Charges", "Every trade pays brokerage, STT, exchange fees, SEBI fee, stamp duty and GST. On small intraday trades these can wipe out profits."],
    ],
  },
  {
    h: "Indicators used here",
    items: [
      ["SMA / EMA", "Moving averages of price. EMA reacts faster. Price above a rising average suggests an uptrend."],
      ["VWAP", "Volume-weighted average price for the day. Many intraday traders treat 'above VWAP' as buyers being in control."],
      ["RSI", "0-100 momentum gauge. Above 70 is often called overbought, below 30 oversold."],
      ["MACD", "Difference between two EMAs; signals momentum shifts."],
      ["ATR", "Average True Range: how much a stock typically moves. Used to place stops outside normal noise."],
      ["Support / resistance", "Price zones where the stock previously stopped falling or rising."],
    ],
  },
  {
    h: "Fundamentals",
    items: [
      ["Revenue & profit growth", "Is the business growing? Compare to the same quarter last year (YoY)."],
      ["EPS", "Earnings per share: profit divided by number of shares."],
      ["P/E ratio", "Price divided by EPS. High P/E means the market expects a lot of growth, or the stock is expensive."],
      ["Debt / equity", "How much the company borrows relative to its own capital. Lower is generally safer."],
      ["Operating cash flow", "Actual cash the business generates. Profits without cash flow are a warning sign."],
    ],
  },
];

export default function Learn() {
  return (
    <div className="space-y-4 max-w-4xl">
      <h1 className="text-xl font-semibold">Learn the basics</h1>
      <div className="card border-l-4 border-l-warn text-sm space-y-2">
        <p><b>Read this first.</b> SEBI's own study found that roughly 7 in 10 individual intraday traders in India lost money. Most professional strategies have small edges that disappear after costs.</p>
        <p>Use this app to learn and paper trade for months. If you later invest real money, many beginners do better starting with long-term (delivery) investing in strong companies than with intraday trading.</p>
      </div>
      {SECTIONS.map((s) => (
        <section key={s.h} className="card">
          <h2 className="font-semibold mb-2">{s.h}</h2>
          <dl className="divide-y divide-line">
            {s.items.map(([t, d]) => (
              <div key={t} className="py-2 sm:grid sm:grid-cols-[200px_1fr] gap-3">
                <dt className="font-medium text-sm">{t}</dt><dd className="text-sm text-muted">{d}</dd>
              </div>
            ))}
          </dl>
        </section>
      ))}
    </div>
  );
}
