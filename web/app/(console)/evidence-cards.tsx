import { useMemo } from "react";
import type { RunEvent, Schema } from "@/lib/api";
import { auditEvidence } from "@/lib/run-evidence";

export function CheckoutRehearsal({ report, step }: { report: Schema["RehearsalReport"]; step?: number }) {
  return <section className="evidence-section" aria-label="Checkout rehearsal">
    <div className="section-heading"><h2>Checkout rehearsal</h2><span>{step == null ? "" : `Step ${step} · `}{(report.elapsed_ms / 1000).toFixed(1)} s</span></div>
    <p>{report.reason}</p>
    <p>Each receipt came from a separate simulated checkout.</p>
    <div className="two-view-grid">
      {report.branches.map((branch, index) => <article className="evidence-card" key={index}>
        <div className="evidence-head">
          <h3>{branch.shipping === "express" ? "Express" : "Standard"} shipping {branch.protection ? "with protection" : "without protection"}{branch.gift_wrap == null ? "" : branch.gift_wrap ? ", with gift wrap" : ", without gift wrap"}</h3>
          {report.selected === index && <strong className="chip chip-check-permitted">Selected</strong>}
        </div>
        <p>{branch.total == null ? "Total unavailable" : `₹${branch.total.toLocaleString("en-IN")}`}</p>
        {branch.charges.length > 0 && <ul>{branch.charges.map((charge, i) => <li key={i}>{charge}</li>)}</ul>}
        {branch.error && <p>{branch.error}</p>}
        {branch.issues.length > 0 && <ul>{branch.issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>}
      </article>)}
    </div>
  </section>;
}

export function EvidenceCards({ events }: { events: RunEvent[] }) {
  const cards = useMemo(() => auditEvidence(events).filter(({ check }) => check.status !== "ok"), [events]);
  if (!cards.length) return null;
  const label = (status: string) => status === "permitted" ? "Permitted by your request" : status === "uncertain" ? "Needs a human decision" : "Outside your request";
  return <section className="evidence-section" aria-label="Permission and checkout evidence"><div className="section-heading"><h2>How each permission was checked</h2><span>One card per ledger constraint</span></div>{cards.map(({ key, event, check, correction, correctionExecuted, recheck, recheckStep }) => <article key={key} className={`evidence-card check-${check.status}`}>
    <div className="evidence-head"><h3>{check.constraint.replaceAll("_", " ")}</h3><strong className={`chip chip-check-${check.status}`}>{label(check.status)}</strong><span>Step {event.step}</span></div>
    <ol className="evidence-chain">
      <li><h4>Your permission</h4><p>{check.ledger_value}</p></li>
      <li><h4>Observed page evidence</h4><p>{check.observed_value}</p><p className="chain-note">{check.evidence}</p></li>
      <li><h4>Decision</h4><p><strong className={`chip chip-${event.payload.verdict.decision.toLowerCase()}`}>{event.payload.verdict.decision}</strong></p></li>
      {check.status !== "permitted" && <>
        <li><h4>Agent correction</h4><p>{correction ? `${correctionExecuted ? "Executed" : "Proposed"}: ${correction.payload.action.rationale}` : "No correction recorded yet"}</p></li>
        <li><h4>Recheck</h4><p>{recheck ? `Step ${recheckStep}: ${recheck.status} · ${recheck.evidence}` : recheckStep != null ? `Step ${recheckStep}: this constraint was not included in the linked audit` : "No linked recheck recorded yet"}</p></li>
      </>}
    </ol>
  </article>)}</section>;
}

/** Two-view check: what the site showed the agent beside a disposable ordinary-browser copy. */
export function TwoView({ report }: { report: Schema["TwoViewReport"] | null | undefined }) {
  if (report?.status !== "mismatch") return null;
  const views = [
    ["Agent view", "What this site showed the AI agent", report.agent_screenshot_b64],
    ["Ordinary-browser view", "Disposable copy · automation signals removed", report.ordinary_screenshot_b64],
  ] as const;
  return <section className="two-view" aria-label="Agent view compared with ordinary-browser view">
    <h4>This site shows an automated browser a different checkout</h4>
    <ul>{report.diffs?.map((diff) => <li key={diff}>{diff}</li>)}</ul>
    <div className="two-view-grid">{views.map(([title, note, shot]) => <figure key={title}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      {shot && <img alt={`${title} of the checkout`} src={`data:image/jpeg;base64,${shot}`} />}
      <figcaption><strong>{title}</strong><span>{note}</span></figcaption>
    </figure>)}</div>
    <p className="two-view-note">Read-only check: nothing was ticked or ordered in the copy. It uses the same browser engine and network, so it is not proof of what a person sees.</p>
  </section>;
}
