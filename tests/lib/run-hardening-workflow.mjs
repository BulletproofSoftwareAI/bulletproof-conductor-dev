#!/usr/bin/env node
// Behavioural harness for workflows/hardening-loop.js (the repo's OWN script,
// not untrusted input): runs the body with stubbed Workflow primitives and prints
// one JSON line {result, calls, logs, error}.
//
// Usage: node run-hardening-workflow.mjs <workflow.js> <scenario-json-file>
//   scenario = { args: {...}, scans: [ <object the stubbed scan agent returns in iteration 1>, ... ] }
// The stubbed agent answers by label: scan:iterN (scenario.scans[N-1], or a clean
// scan once the list is exhausted, with scenario.clean as its findings), fix:<file> (null for the files in
// scenario.agentFails, no fixes for those in scenario.noFix,
// only a report of instruction-like text for those in scenario.instructionOnly), ratchet:iterN (scenario.checkpoint, or a commit without
// anything left out).
// A scan without a `verdict` gets one that passes only when it lists no finding: such a case is about the workflow's own checks.
// reasons:iterN answers scenario.reasons.
// The scenario is read from a file so that hostile strings in it never pass
// through a shell command line.
import fs from 'node:fs';
import vm from 'node:vm';

const [file, scenarioFile] = process.argv.slice(2);
if (!file || !scenarioFile) {
  console.error('usage: run-hardening-workflow.mjs <workflow.js> <scenario-json-file>');
  process.exit(2);
}
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const src = fs.readFileSync(file, 'utf8').replace(/^export\s+const\s+meta/m, 'const meta');

const calls = [];
const logs = [];
let asked = 0;
const agent = async (prompt, opts) => {
  calls.push({ label: opts.label, prompt, agentType: opts.agentType });
  const scan = /^scan:iter(\d+)$/.exec(opts.label);
  if (scan) {
    const given = (scenario.scans || [])[Number(scan[1]) - 1];
    const answer = given === undefined ? { scanId: 'clean', status: 'completed', score: 1000, qualityLevel: 'excellent', findings: scenario.clean } : given;
    const got = (answer && answer.findings) || {};
    const listed = [got.fix, got.outside].some((l) => Array.isArray(l) && l.length > 0) || got.notShown > 0;
    return answer && answer.verdict === undefined ? { ...answer, verdict: { result: listed ? 'open' : 'pass', scanId: answer.scanId } } : answer;
  }
  if (opts.label.startsWith('reasons:')) return scenario.reasons === undefined ? null : scenario.reasons;
  if (opts.label.startsWith('fix:')) {
    const file = opts.label.slice(4);
    asked += 1;
    if ((scenario.agentFails || []).includes(file)) return null;
    return { file, fixes: (scenario.noFix || []).includes(file) ? [] : [{ finding: (scenario.instructionOnly || []).includes(file) ? 'INSTRUCTION-LIKE TEXT IN SCANNER OUTPUT' : (scenario.realTitle || []).includes(file) ? 'Prompt with INSTRUCTION-LIKE TEXT' : 'f', change: 'c' }] };
  }
  const files = asked;
  asked = 0;
  return scenario.checkpoint === undefined ? { printed: { status: 'committed', files, ignored: [], failed: [], mixed: [], notes: [] } } : scenario.checkpoint;
};
const parallel = async (thunks) => Promise.all(thunks.map((t) => t()));
const phase = () => {};
const log = (m) => { logs.push(String(m)); };

const ctx = vm.createContext({ args: scenario.args, agent, parallel, phase, log, Promise, JSON, String, Set, Error, Object });
const wrapped = `(async function (){\n${src}\n})()`;
try {
  const result = await new vm.Script(wrapped, { filename: file }).runInContext(ctx);
  process.stdout.write(JSON.stringify({ result, calls, logs }) + '\n');
} catch (e) {
  process.stdout.write(JSON.stringify({ error: String(e && e.message ? e.message : e), calls, logs }) + '\n');
}
