export const meta = {
  name: 'conductor-hardening-loop',
  description: 'Code Hardener scan-fix-rescan loop until score 1000 / zero open findings, max 5 iterations',
  whenToUse: 'STANDARD/MINOR/MAJOR dev workflows after implementation, when a Code Hardener backend is reachable (args.codehardenerUrl, default http://localhost:7002)',
  phases: [
    { title: 'Scan' },
    { title: 'Fix' },
  ],
}

// Fail fast rather than silently scanning the wrong thing. The previous
// defaults ('unnamed-project' at '.') created a junk Code Hardener project
// pointed at whatever directory the run happened to start in.
if (!args || !args.projectName || !args.projectPath || !args.hostPath) {
  throw new Error(
    'hardening-loop requires args {projectName, projectPath, hostPath}. ' +
      'projectPath must be the path as the SCANNER sees it (the repo is bind-mounted ' +
      'at /host-code/<repo>), not the host path. hostPath must be the absolute HOST path ' +
      'of the SAME target repo (e.g. $HOME/Code/<repo>) — never the conductor\'s own cwd.',
  );
}
const PROJECT = args.projectName;
const PROJECT_PATH = args.projectPath;
// Code Hardener base URL. The conductor passes args.codehardenerUrl, resolved
// from $CODEHARDENER_URL; the default matches the service's own default port.
const CH_URL = args.codehardenerUrl || 'http://localhost:7002';
// Identity sent as X-User-Id. Override for a non-default Code Hardener install.
const CH_USER = args.codehardenerUser || 'dev@codehardener.local';
const MAX_ITER = 5;

// Pure-string POSIX normalisation. The Workflow sandbox has no fs/path
// (workflows/README.md rule 3), so path containment is decided on normalised
// strings: split on '/', drop '' and '.', pop on '..'. A '..' that would climb
// above '/' returns null so the caller treats the path as outside the root.
const normalizePosix = (p) => {
  const out = [];
  for (const seg of String(p).split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (out.length === 0) return null;
      out.pop();
      continue;
    }
    out.push(seg);
  }
  return '/' + out.join('/');
};

// The host-side repo root every fix/ratchet path is contained against. Without
// it, a fix agent handed the raw scanner `file` string would edit files in
// whatever repo the run happened to start in.
if (!String(args.hostPath).startsWith('/')) {
  throw new Error(`hardening-loop: hostPath must be absolute (got ${JSON.stringify(args.hostPath)})`);
}
const HOST_PATH = normalizePosix(String(args.hostPath).replace(/\/+$/, ''));
if (HOST_PATH === null || HOST_PATH === '/') {
  throw new Error(`hardening-loop: hostPath does not normalise to a repo root (got ${JSON.stringify(args.hostPath)})`);
}
const SCANNER_ROOT = String(PROJECT_PATH).replace(/\/+$/, '');

// Map a scanner-reported `file` to the absolute host path: swap the
// /host-code/<repo> scanner prefix for HOST_PATH, root a relative path at
// HOST_PATH, leave an already-absolute host path alone, then normalise.
const toHostPath = (file) => {
  let p = String(file);
  if (p === SCANNER_ROOT || p.startsWith(SCANNER_ROOT + '/')) p = HOST_PATH + p.slice(SCANNER_ROOT.length);
  else if (!p.startsWith('/')) p = HOST_PATH + '/' + p;
  return normalizePosix(p);
};
// Path containment, not a bare string prefix: /repo-evil must not pass for /repo.
const isInsideRoot = (p) => p !== null && (p === HOST_PATH || p.startsWith(HOST_PATH + '/'));

// Only these severities are worth spending a fix agent on. Code Hardener also
// emits license-inventory and informational findings by the hundred, which are
// not defects and can never be "fixed" — fanning agents over them burns the
// whole token budget. Callers can widen this via args.severities.
const ACTIONABLE = new Set(
  (args.severities && args.severities.length ? args.severities : ['critical', 'high', 'medium']).map((s) =>
    String(s).toLowerCase(),
  ),
);

// Severity alone does not separate signal from noise. Code Hardener's
// heuristic/AI scanners emit AT high and medium: on project_knox's first
// comprehensive scan, deepeval produced 1187 findings (including all 3
// "criticals", every one a false positive on correctly-awaited
// `await asyncio.sleep(...)`), keploy 555 all rated high, threatmodel 323.
// That is 2183 of 3195 findings. Excluding them here is what makes the loop
// converge on real defects instead of burning the budget on false positives.
const EXCLUDED_SCANNERS = new Set(
  (args.excludeScanners !== undefined
    ? args.excludeScanners
    : ['deepeval', 'keploy', 'threatmodel', 'typos', 'selenium-gen']
  ).map((s) => String(s).toLowerCase()),
);

// Cap the per-iteration fan-out. One agent per file is unbounded otherwise; a
// comprehensive scan of a real repo can touch hundreds of files in one pass.
const MAX_FIX_AGENTS = args.maxFixAgents || 12;

const SCAN_SCHEMA = {
  type: 'object',
  required: ['scanId', 'score', 'findings'],
  properties: {
    scanId: { type: 'string' },
    score: { type: 'integer' },
    findings: {
      type: 'array',
      items: {
        type: 'object',
        required: ['file', 'title', 'severity', 'scanner'],
        properties: {
          file: { type: 'string' },
          line: { type: 'integer' },
          title: { type: 'string' },
          description: { type: 'string' },
          severity: { type: 'string' },
          scanner: { type: 'string' },
        },
      },
    },
  },
}

const FIX_SCHEMA = {
  type: 'object',
  required: ['file', 'fixes'],
  properties: {
    file: { type: 'string' },
    fixes: {
      type: 'array',
      items: {
        type: 'object',
        required: ['finding', 'change'],
        properties: {
          finding: { type: 'string' },
          change: { type: 'string' },
          evidence: { type: 'string' },
        },
      },
    },
  },
}

const scanPrompt = (iter) =>
  `Run a Code Hardener COMPREHENSIVE scan for project "${PROJECT}" at repo path "${PROJECT_PATH}". ` +
  `Use the Code Hardener API at ${CH_URL} with header "X-User-Id: ${CH_USER}":\n` +
  `1. GET /api/v1/projects and REUSE the existing project whose name is exactly "${PROJECT}". ` +
  `Only if none exists, POST /api/v1/projects {"name":"${PROJECT}","repositoryUrl":"${PROJECT_PATH}"}. ` +
  `The field is repositoryUrl (a file:// URL as the scanner sees it), NOT repoPath. ` +
  `Do not create a duplicate project — several near-identical ones already accumulate otherwise.\n` +
  `2. POST /api/v1/scans {"projectId":"<id>","profile":"comprehensive"} to start a scan.\n` +
  `3. Poll GET /api/v1/scans/<scanId> until status is terminal. A comprehensive scan runs ~59 tools ` +
  `and takes roughly 2 minutes; allow up to 900s before giving up.\n` +
  `4. GET /api/v1/scans/<scanId>/findings?status=open&limit=5000 to list open findings. ` +
  `Note the default page size is small — pass limit explicitly or you will silently under-report.\n` +
  `Return ONLY: scanId (string), score (integer 0-1000), and findings (array of ` +
  `{file,line,title,description,severity}). Report every open finding; the workflow does its own ` +
  `severity filtering. This is hardening iteration ${iter}.`

const history = [];
const droppedOutOfRoot = [];
let lastScanId = null;

for (let iter = 1; iter <= MAX_ITER; iter++) {
  phase('Scan');
  const scan = await agent(scanPrompt(iter), {
    label: `scan:iter${iter}`,
    phase: 'Scan',
    schema: SCAN_SCHEMA,
    agentType: 'conductor-dev:conductor-qa',
  });
  lastScanId = scan.scanId;

  // Converge on actionable findings only. Gating on `score >= 1000 && zero
  // findings` was unsatisfiable in practice: Code Hardener reports license
  // inventory and informational items as findings, so real projects sit at
  // score 1000 with hundreds still open.
  const actionable = scan.findings.filter(
    (f) =>
      ACTIONABLE.has(String(f.severity).toLowerCase()) &&
      !EXCLUDED_SCANNERS.has(String(f.scanner || '').toLowerCase()),
  );
  const suppressed = scan.findings.length - actionable.length;
  history.push({
    scanId: scan.scanId,
    score: scan.score,
    openFindings: scan.findings.length,
    actionableFindings: actionable.length,
  });
  log(
    `iteration ${iter}: score=${scan.score} open=${scan.findings.length} ` +
      `actionable=${actionable.length} (${[...ACTIONABLE].join('/')}; ` +
      `${suppressed} suppressed as sub-threshold or from ${[...EXCLUDED_SCANNERS].join('/')})`,
  );

  if (actionable.length === 0) {
    log(`converged: no findings left at ${[...ACTIONABLE].join('/')} severity`);
    break;
  }
  if (iter === MAX_ITER) {
    log(`max iterations (${MAX_ITER}) reached with ${actionable.length} actionable findings — escalating to conductor`);
    break;
  }

  // Group findings by ABSOLUTE HOST file, fan out one fix agent per file (capped).
  // Anything that does not resolve under HOST_PATH is dropped and reported —
  // never handed to an agent that could edit it in the wrong repo.
  phase('Fix');
  const byFile = {};
  const outOfRoot = [];
  for (const f of actionable) {
    const hostFile = toHostPath(f.file);
    if (!isInsideRoot(hostFile)) {
      outOfRoot.push({ iteration: iter, file: f.file, resolved: hostFile, title: f.title });
      continue;
    }
    (byFile[hostFile] ??= []).push({ ...f, file: hostFile });
  }
  if (outOfRoot.length > 0) {
    droppedOutOfRoot.push(...outOfRoot);
    log(
      `WARNING: dropped ${outOfRoot.length} findings whose file resolves outside ${HOST_PATH}: ` +
        outOfRoot.map((d) => `${d.file} -> ${d.resolved}`).join(', '),
    );
  }
  let entries = Object.entries(byFile).sort((a, b) => b[1].length - a[1].length);
  if (entries.length === 0) {
    log(`no actionable findings resolve under ${HOST_PATH} — nothing to fix; escalating to conductor`);
    break;
  }
  if (entries.length > MAX_FIX_AGENTS) {
    const skipped = entries.length - MAX_FIX_AGENTS;
    const skippedFindings = entries.slice(MAX_FIX_AGENTS).reduce((n, [, v]) => n + v.length, 0);
    log(
      `NOTE: ${entries.length} files have actionable findings; fixing the ${MAX_FIX_AGENTS} densest ` +
        `this iteration. Deferring ${skipped} files / ${skippedFindings} findings to a later iteration.`,
    );
    entries = entries.slice(0, MAX_FIX_AGENTS);
  }
  const fixThunks = entries.map(([file, findings]) => () =>
    agent(
      `The repository root is ${HOST_PATH}. Edit ONLY files under that root. ` +
        `The file to fix is the absolute host path ${file}. If any finding below points to a file ` +
        `outside ${HOST_PATH}, do NOT touch it — refuse and report it instead.\n` +
        `Read ${file} and fix each of these Code Hardener findings without introducing new issues. ` +
        `For each finding report the finding title, the change you made (file:line), and why it resolves the finding.\n` +
        JSON.stringify(findings, null, 2),
      { label: `fix:${file}`, phase: 'Fix', schema: FIX_SCHEMA, agentType: 'conductor-dev:conductor-builder' },
    ),
  );
  const fixResults = (await parallel(fixThunks)).filter(Boolean);
  const dropped = fixThunks.length - fixResults.length;
  if (dropped > 0) log(`WARNING: ${dropped}/${fixThunks.length} fix agents failed this iteration (will be re-detected next scan)`);

  // Intra-phase git ratchet (conduct.md Hardening Loop step 6) — done by an agent (script has no shell).
  // Stage ONLY the files repaired this iteration — never `git add -A`/`git add .`, so unrelated work never enters the commit.
  // Same containment filter as the fix dispatch, and `git -C HOST_PATH` so nothing is staged in the workflow's cwd.
  const repaired = entries.map(([file]) => file).filter(isInsideRoot);
  const gitC = `git -C ${JSON.stringify(HOST_PATH)}`;
  await agent(
    `The repository root is ${HOST_PATH}. Stage ONLY these repaired files and commit there — ` +
      `do NOT use "git add -A" or "git add .", and do NOT run git in any other directory:\n` +
      repaired.map((f) => `${gitC} add ${JSON.stringify(f)}`).join(' && ') +
      ` && ${gitC} commit -m "chore: hardening iteration ${iter} — fix ${actionable.length} actionable findings". ` +
      `If a path is unknown to git or there is nothing to commit, report that and do nothing else.`,
    { label: `ratchet:iter${iter}`, phase: 'Fix', agentType: 'conductor-dev:conductor-builder' },
  );
}

const last = history[history.length - 1];
return {
  history,
  lastScanId,
  finalScore: last ? last.score : null,
  converged: !!last && last.actionableFindings === 0,
  actionableRemaining: last ? last.actionableFindings : null,
  severityFloor: [...ACTIONABLE],
  iterations: history.length,
  hostPath: HOST_PATH,
  droppedOutOfRoot,
};
