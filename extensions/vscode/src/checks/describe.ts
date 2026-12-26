// A check's result in words. Everything that shows a result uses these, so that nothing which was not checked can
// look like a success in one view and not in another. Plain Node.

import { CheckReport, Outcome, Unchecked } from "../engine/protocol";
import { count } from "../shared/util";

export type Tone = "good" | "problem" | "warning" | "neutral";
export interface Said {
  label: string; // a few words
  icon: string; // a codicon
  tone: Tone; // only "good" may look like a success
}

const SAID: Record<Outcome, Said> = {
  findings: { label: "Findings to fix", icon: "error", tone: "problem" },
  trial: { label: "Trial findings, nothing blocked", icon: "warning", tone: "warning" },
  passed: { label: "Passed", icon: "pass", tone: "good" },
  partial: { label: "Partly checked", icon: "circle-large-outline", tone: "warning" },
  no_rules: { label: "Not checked: no rule has a check", icon: "circle-slash", tone: "neutral" },
  no_changes: { label: "No new lines to check", icon: "dash", tone: "neutral" },
  not_applicable: { label: "No applicable rules", icon: "circle-slash", tone: "neutral" },
  approval_needed: { label: "Commands need your approval", icon: "lock", tone: "warning" },
  not_checked: { label: "Not checked", icon: "circle-slash", tone: "warning" },
};

export function sayOutcome(outcome: Outcome): Said {
  return SAID[outcome];
}

/** What was checked and what came of it, in whole sentences. */
export function summary(report: CheckReport): string {
  const blocking = report.violations.filter((v) => !v.trial).length, trial = report.violations.length - blocking;
  const said: string[] = [];
  const against = report.base ? ` compared with ${report.base.name}` : "";
  if (report.rules.length) said.push(`Checked ${count(report.files.length, "changed file")}${against} with ${count(report.rules.length, "applicable rule")}.`);
  else if (report.outcome === "no_changes") said.push(`Nothing is new${against}, so there was nothing to check.`);
  else if (report.outcome === "not_applicable") said.push(`No rule is about ${report.files.length === 1 ? "this file" : report.files.length ? `these ${count(report.files.length, "file")}` : "these files"}, so nothing was checked.`);
  else if (report.outcome === "no_rules") said.push("No rule of this project has a check, so nothing was checked.");
  else if (report.outcome === "approval_needed") said.push("Nothing was checked: every rule about these files runs a command that you have not allowed.");
  else said.push(`Nothing was checked${report.reason ? `: ${report.reason.replace(/\.$/, "")}` : ""}.`);
  if (blocking) said.push(`${count(blocking, "blocking finding")}.`);
  if (trial) said.push(`${count(trial, "trial warning")}.`);
  if (report.rules.length && !report.violations.length) said.push(report.complete ? "No findings." : "No findings from the rules that ran.");
  const by = (reason: Unchecked["reason"]) => report.unchecked.filter((u) => u.reason === reason).length;
  if (by("approval") && report.outcome !== "approval_needed") said.push(`${count(by("approval"), "command-based rule was", "command-based rules were")} not run.`);
  if (by("whole_change")) said.push(`${count(by("whole_change"), "rule")} about the whole change ${by("whole_change") === 1 ? "was" : "were"} not checked here.`);
  if (by("did_not_finish")) said.push(`${count(by("did_not_finish"), "rule")} did not run to the end here.`);
  if (by("invalid") + by("unreadable")) said.push(`${count(by("invalid") + by("unreadable"), "broken rule")} could not be checked.`);
  if (report.onUnchangedLines.length) said.push(`${count(report.onUnchangedLines.length, "problem")} on lines you did not change.`);
  return said.join(" ");
}

export function sayUnchecked(u: Unchecked): string {
  switch (u.reason) {
    case "approval": return `Runs a command you have not allowed: ${u.detail}`;
    case "whole_change": return "Is about the whole change: Check Changes checks it";
    case "did_not_finish": return u.detail || "Its command did not run to the end";
    default: return u.detail || "The rule is broken";
  }
}
