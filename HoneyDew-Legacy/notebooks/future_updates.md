#Step 7:
What you can safely do later (when ready)
After you have 50–100 real trades logged:
	1.	Move from --risk-dollars 50 to:
    --equity 10000
--risk-pct 0.005
Same thing, cleaner scaling.

	2.	Add portfolio-level caps:
	•	max total risk = 1.5%–2%
	•	max positions = 3–5
	3.	Add correlation filters (later, not now).
    You do not currently have a correction factor in your code.

A correction factor is usually a multiplier used to:
	•	Adjust risk
	•	Adjust ATR
	•	Adjust volatility scaling
	•	Adjust sizing when volatility shifts

Example:adjusted_risk = base_risk * correction_factor
You are not using this, so nothing to worry about.

If you later want to add regime-based variability (for example increase stops by 20 percent during high VIX), that would be a correction factor. Right now your system is clean and deterministic.

HoneyDew: how to use the WRDS data (without “adding complexity”)

Bottom line: HoneyDew does not need any of the WRDS downloads to run. Keep HoneyDew unchanged.

The only defensible use cases for WRDS inside HoneyDew are optional overlays, not pipeline changes:

A) TRACE (BTDS + Master) as a regime overlay (optional)

Where: Step 4 (Market regime filter) only.
What: a “credit stress” flag that scales size down or blocks longs when credit is stressed.

How (minimal):
	•	Build a daily/weekly series:
	•	For your HoneyDew universe tickers, map issuer via TRACE Master where possible.
	•	Pull BTDS daily summary for those issuers’ bonds (CUSIP).
	•	Compute a simple stress metric:
	•	credit_stress = zscore(Δ close_yld, 60d) or zscore(Δ close_pr, 60d) per issuer, then median across issuers.
	•	Rule:
	•	If credit_stress > +1.5: reduce long size by 50% or skip marginal longs
	•	If credit_stress < -1.5: reduce shorts

If mapping is weak (many blanks): drop it. Not worth it.

B) OptionMetrics data inside HoneyDew

Do not add. It changes what HoneyDew is. HoneyDew is ATS + price structure. Leave options to WhiteLotus.

So for HoneyDew, the correct plan is: no changes, plus optional TRACE-only macro sizing overlay if it’s clean.

HoneyDew plan
	•	Keep steps 1–8 exactly as written.
	•	Optional: add TRACE credit stress only as a Step 4 size multiplier, and only if ticker mapping coverage is decent.

0. Mental model (important)

You are building two layers:
	1.	Structural layer (slow, historical, WRDS-heavy)
→ defines regime, pressure, asymmetry
	2.	Execution layer (fast, daily, API-driven)
→ defines timing, entries, exits


