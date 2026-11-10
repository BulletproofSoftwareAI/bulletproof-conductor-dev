#!/usr/bin/env node
// Behavioural harness for workflows/adversarial-review.js (the repo's OWN script,
// not untrusted input): runs the body with stubbed Workflow primitives and prints
// one JSON line {result, calls, error}.
//
// Usage: node run-adversarial-workflow.mjs <workflow.js> <scenario-json>
//   scenario = { args: {...}, gemini: <object the stubbed Gemini agent returns | null>,
//                claudeFindings: [...] }
// The stubbed agent answers by label: review:claude, review:gemini, debate:*.
import fs from 'node:fs';
import vm from 'node:vm';

const [file, scenarioJson] = process.argv.slice(2);
if (!file || !scenarioJson) {
  console.error('usage: run-adversarial-workflow.mjs <workflow.js> <scenario-json>');
  process.exit(2);
}
const scenario = JSON.parse(scenarioJson);
const src = fs.readFileSync(file, 'utf8').replace(/^export\s+const\s+meta/m, 'const meta');

const calls = [];
const agent = async (prompt, opts) => {
  calls.push({ label: opts.label, prompt, agentType: opts.agentType });
  if (opts.label === 'review:claude') {
    return { findings: scenario.claudeFindings || [], risk: 'NEEDS_CHANGES' };
  }
  if (opts.label === 'review:gemini') {
    return scenario.gemini === undefined ? null : scenario.gemini;
  }
  return { verdict: 'AGREE', evidence: 'stub' };
};
const parallel = async (thunks) => Promise.all(thunks.map((t) => t()));
const phase = () => {};
const log = () => {};

const ctx = vm.createContext({ args: scenario.args, agent, parallel, phase, log, Promise, JSON, String, Set, Error });
const wrapped = `(async function (){\n${src}\n})()`;
try {
  const result = await new vm.Script(wrapped, { filename: file }).runInContext(ctx);
  process.stdout.write(JSON.stringify({ result, calls }) + '\n');
} catch (e) {
  process.stdout.write(JSON.stringify({ error: String(e && e.message ? e.message : e), calls }) + '\n');
}
